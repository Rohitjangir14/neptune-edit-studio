"""Optional fused execution of Sequence Color's Rec.709 pixel math.

Unsupported profiles and unavailable/failed devices use the reference function.
Neither profile selection nor calibration is changed. Transfers are measured.
"""
import sys, threading, time, os, copy, hashlib
from contextlib import contextmanager
from pathlib import Path
import numpy as np
from concurrent.futures import ThreadPoolExecutor

KERNEL=r'''
#pragma OPENCL FP_CONTRACT OFF
float peak(float3 x){return fmax(x.x,fmax(x.y,x.z));}
float floor3(float3 x){return fmin(x.x,fmin(x.y,x.z));}
float luma(float3 x){return x.x*.2126f+x.y*.7152f+x.z*.0722f;}
float dec(float v){v=fmax(v,0.f);return v<.081f?v/4.5f:pow((v+.099f)/1.099f,1.f/.45f);}
float enc(float v){v=clamp(v,0.f,1.f);return v<.018f?4.5f*v:1.099f*pow(v,.45f)-.099f;}
__kernel void grade(__global const uchar *a,__global uchar *o,__global const float *g,int n,__global uchar *boundary){
 int i=get_global_id(0);if(i>=n)return;
 float3 original=(float3)(a[i*3+2],a[i*3+1],a[i*3])/255.f, rgb=original;
 if(g[0]!=0.f||g[1]!=1.f||g[2]!=1.f){
  float3 lin=(float3)(dec(rgb.x),dec(rgb.y),dec(rgb.z))*exp2(g[0])*(float3)(g[1],1.f,g[2]);
  float p=peak(lin),roll=p>.75f?.75f+.25f*(1.f-exp(-fmax(0.f,p-.75f)/.25f)):p;
  lin*=p>1e-7f?roll/p:1.f;rgb=(float3)(enc(lin.x),enc(lin.y),enc(lin.z));
 }
 if(g[3]!=0.f||g[4]!=1.f){
  rgb=fmax((float3)(0.f),(rgb-g[3])/(g[4]-g[3]));float p=peak(rgb);
  float m=p>.8f?.8f+.2f*(1.f-exp(-fmax(0.f,p-.8f)/.2f)):p;rgb*=p>1e-7f?m/p:1.f;
 }
 float y=luma(rgb),target=fmax(0.f,y-g[5]*pow(1.f-y,3.f));
 target+=g[6]*target*(1.f-target)*(target-.42f);
 target+=g[7]*4.f*target*(1.f-target)*(1.f-pow(peak(rgb),4.f));
 rgb*=y>1e-6f?target/y:1.f;
 float p=peak(rgb),sat=(p-floor3(rgb))/fmax(p,.001f);
 float3 chroma=rgb-luma(rgb);
 float skin=(rgb.x>rgb.y&&rgb.y>rgb.z&&sat>.12f&&sat<.65f)?1.f:0.f;
 // The reference qualifier is discontinuous. A few ulps at its boundaries
 // can change the creative branch, not merely final rounding. Re-evaluate
 // only ambiguous pixels with the unchanged reference math on the host.
 boundary[i]=(g[8]!=0.f&&(fabs(sat-.12f)<1.e-5f||fabs(sat-.65f)<1.e-5f||
  (sat>.11999f&&sat<.65001f&&(fabs(rgb.x-rgb.y)<1.e-5f||fabs(rgb.y-rgb.z)<1.e-5f))))?1:0;
 rgb+=chroma*(g[8]*pow(1.f-sat,2.f)*(1.f-.65f*skin));
 float shade=g[9]*clamp((.25f-y)/.25f,0.f,1.f)*pow(1.f-sat,2.f)*clamp(y/.04f,0.f,1.f);
 rgb+=shade*(float3)(-.25f,0.f,.5f);
 p=peak(rgb);float e=fmax(0.f,p-.82f),mapped=p>.82f?.82f+e/(1.f+g[10]*e/.18f):p;
 rgb*=p>1e-7f?mapped/p:1.f;
 float lum=clamp(luma(rgb),0.f,1.f);float3 delta=rgb-lum;
 float3 upper=select((float3)(1.f),(1.f-lum)/fmax(delta,(float3)(1e-7f)),delta>(float3)(1e-7f));
 float3 lower=select((float3)(1.f),lum/fmax(-delta,(float3)(1e-7f)),delta<(float3)(-1e-7f));
 rgb=lum+delta*fmin(1.f,fmin(floor3(upper),floor3(lower)));
 rgb=original*(1.f-g[11])+rgb*g[11];rgb=clamp(rgb,0.f,1.f)*255.f;
 o[i*3+2]=convert_uchar_rte(rgb.x);o[i*3+1]=convert_uchar_rte(rgb.y);o[i*3]=convert_uchar_rte(rgb.z);
}'''

PATCH_KERNEL=r'''
__kernel void repair(__global uchar *frame,__global const int *indices,
                     __global const uchar *pixels,int count){
 int i=get_global_id(0);if(i>=count)return;int p=indices[i]*3;
 frame[p]=pixels[i*3];frame[p+1]=pixels[i*3+1];frame[p+2]=pixels[i*3+2];
}'''

class GPUColor:
    def __init__(self,enabled=True):
        self.enabled=enabled;self.lock=threading.Lock();self.context=None;self.reason=None
        self.upload_seconds=0.;self.download_seconds=0.;self.transfer_bytes=0;self.probe_operations=0;self.probe_seconds=0.;self.cpu_probe_seconds=0.;self.performance_trials={};self.cpu_shapes=set()
        self.device=None;self.validated=set();self.calls=0;self.seconds=0.;self.kernel_seconds=0.;self.cpu_calls=0;self.device_trials=[]
        self.cpu_seconds=0.;self.cpu_pool=None;self.cpu_lock=threading.Lock()
        self.cpu_workers=min(4,max(1,(os.cpu_count() or 2)//2))
        self.boundary_pixels=0;self.boundary_seconds=0.;self.probe_boundary_pixels=0
        self.resident_enabled=False;self.resident=None;self.resident_patch_bytes=0
        self.last_cpu_reason=None
    def _cpu(self,frame,g,probe=False,local_masks=None):
        from sequence_color.processing import process
        if g.vnext is not None:
            from color_vnext.executor import Executor
            if not hasattr(self,'vnext_first_still'):self.vnext_first_still=Executor(enabled=False)
            return self.vnext_first_still.process(frame,g,local_masks)
        start=time.perf_counter()
        # Sequence Color's reference math is per-pixel. Small row tiles improve
        # locality and NumPy releases the GIL; keep all controls/math unchanged.
        # Each worker writes a disjoint region, with bounded temporary arrays.
        with self.cpu_lock:
            if frame.shape[0]<=64 or frame.shape[0]*frame.shape[1]<65536:
                result=process(frame,g)
            else:
                if self.cpu_pool is None:self.cpu_pool=ThreadPoolExecutor(max_workers=self.cpu_workers,thread_name_prefix='neptune-color')
                result=np.empty_like(frame)
                def tile(y):result[y:y+64]=process(frame[y:y+64],g)
                list(self.cpu_pool.map(tile,range(0,frame.shape[0],64)))
        if probe:self.cpu_probe_seconds+=time.perf_counter()-start
        else:self.cpu_calls+=1;self.cpu_seconds+=time.perf_counter()-start
        return result
    def close(self):
        if self.cpu_pool is not None:self.cpu_pool.shutdown(wait=True,cancel_futures=True)
        if hasattr(self,'vnext_executor'):self.vnext_executor.close()
        if hasattr(self,'vnext_first_still'):self.vnext_first_still.close()
    def _start(self,frame,g):
        # Keep optional driver compilation in process; avoid a platform-global
        # pytools SQLite cache being required for the CPU-capable application.
        os.environ.setdefault('PYOPENCL_NO_CACHE','1')
        try:
            import pyopencl as cl
        except ImportError:
            optional=Path(__file__).resolve().parents[1]/'data/gpu_dependencies'
            if optional.is_dir():sys.path.insert(0,str(optional))
            import pyopencl as cl
        devices=[d for p in cl.get_platforms() for d in p.get_devices(device_type=cl.device_type.GPU)]
        if not devices:raise RuntimeError('No OpenCL GPU')
        if self.resident_enabled:
            common=[d for d in devices if d.single_fp_config & cl.device_fp_config.CORRECTLY_ROUNDED_DIVIDE_SQRT]
            if common:devices=common
        self.cl=cl;choices=[]
        for device in devices:
            try:
                self.context=cl.Context([device]);self.queue=cl.CommandQueue(self.context,properties=cl.command_queue_properties.PROFILING_ENABLE)
                self.program=cl.Program(self.context,KERNEL+PATCH_KERNEL).build(options=[])
                self.kernel=cl.Kernel(self.program,'grade');self.buffers=None
                self.repair_kernel=cl.Kernel(self.program,'repair')
                self._run(frame,g,probe=True);start=time.perf_counter();self._run(frame,g,probe=True);seconds=time.perf_counter()-start
                self.device_trials.append({'device':device.name.strip(),'host_inclusive_seconds':seconds})
                choices.append((seconds,device.name.strip(),self.context,self.queue,self.program,self.kernel,self.buffers,self.repair_kernel))
            except Exception as exc:self.device_trials.append({'device':device.name.strip(),'error':str(exc)})
        if not choices:raise RuntimeError('No usable OpenCL color device')
        _,self.device,self.context,self.queue,self.program,self.kernel,self.buffers,self.repair_kernel=min(choices,key=lambda x:x[0])
    def _run(self,frame,g,probe=False):
        host_start=time.perf_counter()
        self.resident=None
        cl=self.cl;a=np.ascontiguousarray(frame);out=np.empty_like(a);size=a.nbytes
        if self.buffers is None or self.buffers[0]!=size:
            self.buffers=(size,cl.Buffer(self.context,cl.mem_flags.READ_ONLY,size),cl.Buffer(self.context,cl.mem_flags.READ_WRITE,size),cl.Buffer(self.context,cl.mem_flags.WRITE_ONLY,size//3))
        _,src,dst,boundary_buffer=self.buffers
        params=np.array([g.exposure,g.balance_r,g.balance_b,g.range_black,g.range_white,g.black,g.contrast,g.midtone,g.richness,g.shadow_tone,g.shoulder,g.strength],np.float32)
        pb=cl.Buffer(self.context,cl.mem_flags.READ_ONLY|cl.mem_flags.COPY_HOST_PTR,hostbuf=params)
        upload=cl.enqueue_copy(self.queue,src,a)
        event=self.kernel(self.queue,(a.shape[0]*a.shape[1],),None,src,dst,pb,np.int32(a.shape[0]*a.shape[1]),boundary_buffer)
        boundary=np.empty(a.shape[:2],np.uint8)
        download=cl.enqueue_copy(self.queue,out,dst)
        boundary_download=cl.enqueue_copy(self.queue,boundary,boundary_buffer);boundary_download.wait()
        self._repair_boundaries(a,out,boundary,g,probe=probe)
        if self.resident_enabled and not probe:
            indices=np.flatnonzero(boundary).astype(np.int32)
            if len(indices):
                pixels=np.ascontiguousarray(out.reshape(-1,3)[indices])
                ib=cl.Buffer(self.context,cl.mem_flags.READ_ONLY|cl.mem_flags.COPY_HOST_PTR,hostbuf=indices)
                cb=cl.Buffer(self.context,cl.mem_flags.READ_ONLY|cl.mem_flags.COPY_HOST_PTR,hostbuf=pixels)
                self.repair_kernel(self.queue,(len(indices),),None,dst,ib,cb,np.int32(len(indices))).wait()
                self.resident_patch_bytes+=indices.nbytes+pixels.nbytes
                self.transfer_bytes+=indices.nbytes+pixels.nbytes
            self.resident=(out.shape,hashlib.sha256(out.tobytes()).digest(),dst)
        if probe:
            self.probe_operations+=1;self.probe_seconds+=time.perf_counter()-host_start
        else:
            self.kernel_seconds+=(event.profile.end-event.profile.start)*1e-9
            self.upload_seconds+=(upload.profile.end-upload.profile.start)*1e-9
            self.download_seconds+=((download.profile.end-download.profile.start)+(boundary_download.profile.end-boundary_download.profile.start))*1e-9
            self.transfer_bytes+=size*2+boundary.nbytes
        return out
    @contextmanager
    def borrow_resident(self,rgba,context):
        """Hold ownership until composition finishes; stale/mutated frames miss."""
        with self.lock:
            if self.resident is not None and self.context is context and rgba.ndim==3 and rgba.shape[2]==4 and np.all(rgba[...,3]==255):
                shape,digest,buffer=self.resident
                bgr=np.ascontiguousarray(rgba[...,2::-1])
                if bgr.shape==shape and hashlib.sha256(bgr.tobytes()).digest()==digest:
                    yield buffer
                    return
        yield None
    def _repair_boundaries(self,frame,out,boundary,g,*,probe=False):
        from sequence_color.processing import process
        start=time.perf_counter();indices=np.flatnonzero(boundary)
        source=frame.reshape(-1,3);target=out.reshape(-1,3)
        # Bound host temporaries even if an entire frame sits at a threshold.
        for start_index in range(0,len(indices),8192):
            chosen=indices[start_index:start_index+8192]
            target[chosen]=process(source[chosen].reshape(1,-1,3),g).reshape(-1,3)
        if probe:self.probe_boundary_pixels+=len(indices)
        else:
            self.boundary_pixels+=len(indices);self.boundary_seconds+=time.perf_counter()-start
    def process(self,frame,g,local_masks=None):
        from sequence_color.processing import process
        from color_vnext.progression import active
        if active(g.progression):
            # Animated recipes would repeat fixed-recipe GPU admission per frame.
            # Use existing crash-contained CPU math until temporal GPU admission
            # is separately qualified; never grow an unbounded validation set.
            self.last_cpu_reason='Reviewed look progression uses isolated CPU colour'
            return self._cpu(frame,g,local_masks=local_masks)
        if g.vnext is not None:
            from color_vnext.executor import Executor
            if not hasattr(self,'vnext_executor'):self.vnext_executor=Executor(enabled=self.enabled)
            return self.vnext_executor.process(frame,g,local_masks)
        supported=g.profile.transfer.value in ('bt709','unspecified') and g.profile.primaries.value in ('bt709','unspecified')
        if not self.enabled or self.reason or not supported or not g.enabled or g.strength==0:
            self.last_cpu_reason=('GPU disabled by caller' if not self.enabled else self.reason or 'Source profile or grade is outside admitted GPU colour work')
            return self._cpu(frame,g)
        if frame.shape in self.cpu_shapes:
            self.last_cpu_reason='Measured CPU colour was faster for this raster'
            return self._cpu(frame,g)
        with self.lock:
            try:
                if self.context is None:self._start(frame,g)
                key=g.model_dump_json()
                if key not in self.validated:
                    # Check both real source colors and a deterministic broad
                    # gamut sample before accepting this device/control set.
                    rng=np.random.default_rng(709);sample=np.concatenate([frame.reshape(-1,3)[::max(1,frame.size//3//512)][:512],rng.integers(0,256,(512,3),dtype=np.uint8)]).reshape(1,-1,3)
                    expected=process(sample,g);got=self._run(sample,g,probe=True)
                    if np.abs(expected.astype(np.int16)-got.astype(np.int16)).max()>1:raise RuntimeError('GPU color reference parity exceeded one code value')
                    self.validated.add(key)
                shape=str(frame.shape)
                if shape not in self.performance_trials:
                    cpu=[]
                    for _ in range(2):
                        tick=time.perf_counter();self._cpu(frame,g,probe=True);cpu.append(time.perf_counter()-tick)
                    tick=time.perf_counter();self._run(frame,g,probe=True);gpu_seconds=time.perf_counter()-tick
                    self.performance_trials[shape]={'cpu_seconds':min(cpu),'gpu_host_seconds':gpu_seconds}
                    if gpu_seconds>=min(cpu):
                        self.cpu_shapes.add(frame.shape)
                        self.last_cpu_reason='Measured CPU colour was faster for this raster'
                        return self._cpu(frame,g)
                start=time.perf_counter();result=self._run(frame,g);self.seconds+=time.perf_counter()-start;self.calls+=1
                return result
            except Exception as exc:
                self.reason=f'{type(exc).__name__}: {exc}'
                return self._cpu(frame,g)
    def status(self):
        result=self._status()
        result.update(last_cpu_reason=self.last_cpu_reason,resident_patch_bytes=self.resident_patch_bytes)
        return result
    def _status(self):
        return {'vnext_first_still':self.vnext_first_still.status() if hasattr(self,'vnext_first_still') else None,'vnext':self.vnext_executor.status() if hasattr(self,'vnext_executor') else None,'device':self.device,'device_trials':copy.deepcopy(self.device_trials),'gpu_frames':self.calls,'host_transfer_and_compute_seconds':self.seconds,'kernel_seconds':self.kernel_seconds,'upload_seconds':self.upload_seconds,'download_seconds':self.download_seconds,'transfer_bytes':self.transfer_bytes,'boundary_reference_pixels':self.boundary_pixels,'boundary_reference_seconds':self.boundary_seconds,'probe_boundary_pixels':self.probe_boundary_pixels,'probe_operations':self.probe_operations,'probe_seconds':self.probe_seconds,'cpu_probe_seconds':self.cpu_probe_seconds,'performance_trials':copy.deepcopy(self.performance_trials),'cpu_preferred_shapes':[list(s) for s in self.cpu_shapes],'cpu_frames':self.cpu_calls,'cpu_seconds':self.cpu_seconds,'cpu_workers':self.cpu_workers,'fallback_reason':self.reason,'supported':'Rec.709/unspecified SDR Sequence Color only; discontinuous qualifier boundaries use unchanged reference pixels; all other profiles use unchanged CPU math'}
