"""Same per-pixel VNext transform on OpenCL. No segmentation or device decode claim."""
import numpy as np
from .processing import M1,M2,I1,I2

def matrix_function(name,m):
    rows=[]
    for r in m:
        rows.append('+'.join(f'({float(v):.12f}f)*v.{a}' for v,a in zip(r,'xyz')))
    return 'float3 '+name+'(float3 v){return (float3)('+','.join(rows)+');}\n'

KERNEL='\n'.join(matrix_function(n,m) for n,m in [('m1',M1),('m2',M2),('i1',I1),('i2',I2)])+r'''
#pragma OPENCL FP_CONTRACT OFF
float hi3(float3 v){return fmax(v.x,fmax(v.y,v.z));}
float lo3(float3 v){return fmin(v.x,fmin(v.y,v.z));}
float3 power3(float3 v,float e){return (float3)(pow(v.x,e),pow(v.y,e),pow(v.z,e));}
float dec709(float v){v=fmax(v,0.f);return v<.081f?v/4.5f:pow((v+.099f)/1.099f,1.f/.45f);}
float enc709(float v){v=clamp(v,0.f,1.f);return v<.018f?4.5f*v:1.099f*pow(v,.45f)-.099f;}
float3 lab(float3 v){v=m1(power3(fmax(v,0.f),2.4f));return m2((float3)(cbrt(v.x),cbrt(v.y),cbrt(v.z)));}
float3 linear_lab(float3 v){v=i2(v);return i1(v*v*v);}
float3 signal(float3 v,float room){
 v.x=clamp(v.x,0.f,1.f);float u=clamp((v.x-.97f)/.03f,0.f,1.f);u=u*u*(3.f-2.f*u);float ceiling=1.f-.02f*room*(1.f-u);float3 lin=linear_lab(v);
 if(lo3(lin)<-1e-6f||hi3(lin)>ceiling+1e-6f){
  float lo=0.f,hi=1.f;
  for(int k=0;k<20;k++){float mid=(lo+hi)*.5f;float3 probe=linear_lab((float3)(v.x,v.y*mid,v.z*mid));if(lo3(probe)>=0.f&&hi3(probe)<=ceiling)lo=mid;else hi=mid;}
  lin=linear_lab((float3)(v.x,v.y*lo,v.z*lo));
 }
 return power3(clamp(lin,0.f,1.f),1.f/2.4f);
}

float ss(float lo,float hi,float v){float t=clamp((v-lo)/(hi-lo),0.f,1.f);return t*t*(3.f-2.f*t);}
float3 development(float3 base,__global const float *p){
 if(p[0]==0.f||p[1]==0.f)return base;
 float L=base.x,C=length(base.yz);int n=(int)p[2],j=0;
 for(int t=1;t<n-1;t++)if(L>=p[3+3*t])j=t;
 int ix=3+3*j;float x=p[ix],y=p[ix+1],m=p[ix+2],xx=p[ix+3],yy=p[ix+4],mm=p[ix+5];
 float width=xx-x,t=clamp((L-x)/width,0.f,1.f),t2=t*t,t3=t2*t;
 float3 out=base;out.x=(2.f*t3-3.f*t2+1.f)*y+(t3-2.f*t2+t)*width*m+(-2.f*t3+3.f*t2)*yy+(t3-t2)*width*mm;
 float low=1.f-ss(.18f,.55f,L),high=ss(.55f,.9f,L),window=4.f*L*(1.f-L),exponent=0.f;
 for(int z=0;z<3;z++){float w=z==0?low:(z==1?1.f-low-high:high);int k=30+z*4;out.y+=p[k]*w*window;out.z+=p[k+1]*w*window;exponent+=p[k+2]*w;out.x-=p[k+3]*w*window;}
 out.yz*=exp(exponent);
 float hue=atan2(base.z,base.y)*57.295779513f;if(hue<0.f)hue+=360.f;
 float rotation=0.f,expansion=0.f,lift=0.f,total=0.f;
 for(int q=0;q<(int)p[42];q++){int k=43+q*6;float distance=fabs(hue-p[k]);distance=fmin(distance,360.f-distance);float w=(1.f-ss(0.f,p[k+1],distance))*ss(p[k+5],p[k+5]*2.f,C);rotation+=p[k+2]*w;expansion+=p[k+3]*w;lift+=p[k+4]*w*window;total+=w;}
 float den=fmax(1.f,total);rotation/=den;expansion/=den;lift/=den;
 float a=out.y,b=out.z,c=cos(rotation),s=sin(rotation),mult=exp(expansion);out.y=(a*c-b*s)*mult;out.z=(a*s+b*c)*mult;out.x+=lift;
 return base+(out-base)*p[1];
}

__kernel void color(__global const uchar *src,__global uchar *dst,__global const float *g,__global const float *masks,int n,int count){
 int i=get_global_id(0);if(i>=n)return;
 float3 original=(float3)(src[i*3+2],src[i*3+1],src[i*3])/255.f,rgb=original;
 if(g[11]!=0.f||g[12]!=1.f){rgb=fmax(0.f,(rgb-g[11])/(g[12]-g[11]));float p=hi3(rgb),ex=fmax(0.f,p-.9f),mapped=p>.9f?.9f+ex/(1.f+ex/.1f):p;rgb*=p>1e-8f?mapped/p:1.f;}
 if(g[0]!=0.f||g[1]!=1.f||g[2]!=1.f){
  float3 lin=(float3)(dec709(rgb.x),dec709(rgb.y),dec709(rgb.z))*exp2(g[0])*(float3)(g[1],1.f,g[2]);
  float p=hi3(lin),ex=fmax(0.f,p-.85f),mapped=p>.85f?.85f+ex/(1.f+ex/.15f):p;
  lin*=p>1e-8f?mapped/p:1.f;rgb=(float3)(enc709(lin.x),enc709(lin.y),enc709(lin.z));
 }
 float3 base=lab(rgb),look=base;float L=base.x,w=4.f*L*(1.f-L);
 look.x=L+g[3]*L*(1.f-L)*(L-.5f)-g[4]*w;
 float c=sqrt(look.y*look.y+look.z*look.z),boost=1.f+g[5]*pow(clamp(1.f-c/.3f,0.f,1.f),2.f);
 look.y*=boost;look.z*=boost;look.y+=g[7]*w;
 look.z+=g[6]*w-g[8]*clamp((.5f-L)/.5f,0.f,1.f)*w;
 float excess=fmax(0.f,look.x-.88f);if(look.x>.88f)look.x=.88f+excess/(1.f+g[9]*excess/.12f);
 look=development(look,g+13+5*count);
 float3 delta=(float3)(0.f);float weights=0.f;
 for(int j=0;j<count;j++){
  int offset=13+5*j;float a=masks[j*n+i];if(g[offset]>0.f)a=1.f-a;
  float preserve=g[offset+1];float3 adjusted=look;
  adjusted.yz=(look.yz*(1.f-preserve)+base.yz*preserve)*(1.f+g[offset+3]);
  float liftL=adjusted.x;adjusted.x=liftL+(exp2(g[offset+2]/3.f)-1.f)*liftL*(1.f-pow(clamp(liftL,0.f,1.f),4.f));adjusted.z+=g[offset+4]*w;
  delta+=(adjusted-look)*a;weights+=a;
 }
 look+=delta/fmax(1.f,weights);rgb=original*(1.f-g[10])+signal(look,(g[13+5*count]>0.f?g[14+5*count]:0.f))*g[10];rgb=clamp(rgb,0.f,1.f)*255.f;
 dst[i*3+2]=convert_uchar_rte(rgb.x);dst[i*3+1]=convert_uchar_rte(rgb.y);dst[i*3]=convert_uchar_rte(rgb.z);
}
'''

class Device:
    def __init__(self,frame,grade,masks):
        import sys,os,time
        from pathlib import Path
        os.environ.setdefault('PYOPENCL_NO_CACHE','1')
        try:import pyopencl as cl
        except ImportError:
            optional=Path(__file__).resolve().parents[1]/'data/gpu_dependencies'
            if optional.is_dir():sys.path.insert(0,str(optional))
            import pyopencl as cl
        self.cl=cl;devices=[d for p in cl.get_platforms() for d in p.get_devices(device_type=cl.device_type.GPU)]
        if not devices:raise RuntimeError('No OpenCL GPU')
        self.trials=[];choices=[];self.kernel_seconds=0.;self.transfer_seconds=0.;self.bytes=0;self.allocated_bytes=0
        from .processing import process
        rng=np.random.default_rng(1886);sample=rng.integers(0,256,(1,2048,3),dtype=np.uint8)
        sample_masks=[rng.random(sample.shape[:2],dtype=np.float32) for op in grade.vnext.locals];expected=process(sample,grade,sample_masks)
        for device in devices:
            try:
                self.context=cl.Context([device]);self.queue=cl.CommandQueue(self.context,properties=cl.command_queue_properties.PROFILING_ENABLE)
                self.program=cl.Program(self.context,KERNEL).build(options=[]);self.kernel=cl.Kernel(self.program,'color');self.name=device.name.strip();self.buffers=None
                actual=self.run(sample,grade,sample_masks,probe=True)
                error=int(np.abs(expected.astype(np.int16)-actual.astype(np.int16)).max())
                if error>1:raise RuntimeError(f'Parity exceeded one code value: {error}')
                self.run(frame,grade,masks,probe=True);tick=time.perf_counter();self.run(frame,grade,masks,probe=True);seconds=time.perf_counter()-tick
                self.trials.append({'device':self.name,'seconds':seconds,'parity_max':error})
                choices.append((seconds,self.name,self.context,self.queue,self.program,self.kernel,self.buffers,self.allocated_bytes))
            except Exception as exc:self.trials.append({'device':device.name.strip(),'error':str(exc)})
        if not choices:raise RuntimeError('No parity-validated OpenCL VNext device: '+str(self.trials))
        _,self.name,self.context,self.queue,self.program,self.kernel,self.buffers,self.allocated_bytes=min(choices,key=lambda r:r[0])
    def run(self,frame,g,masks,probe=False):
        cl=self.cl;src=np.ascontiguousarray(frame);out=np.empty_like(src);n=src.shape[0]*src.shape[1];count=len(masks)
        alpha=np.ascontiguousarray(np.stack(masks),dtype=np.float32) if masks else np.zeros(1,np.float32)
        if self.buffers is None or self.buffers[0]!=(src.nbytes,alpha.nbytes):
            self.buffers=((src.nbytes,alpha.nbytes),cl.Buffer(self.context,cl.mem_flags.READ_ONLY,src.nbytes),cl.Buffer(self.context,cl.mem_flags.WRITE_ONLY,src.nbytes),cl.Buffer(self.context,cl.mem_flags.READ_ONLY,alpha.nbytes));self.allocated_bytes=2*src.nbytes+alpha.nbytes
        _,a,b,m=self.buffers;t=g.vnext.technical;c=g.vnext.creative
        values=[t.exposure_ev,t.red_gain,t.blue_gain,c.contrast,c.density,c.chroma,c.warmth,c.tint,c.shadow_cool,c.highlight_softness,g.strength,t.black_point,t.white_point]
        for op in g.vnext.locals:values.extend([1 if op.side=='outside' else 0,op.preserve_chroma,op.exposure_ev,op.chroma,op.warmth])
        from .look_development import pack
        values.extend(pack(g.vnext.development))
        params=np.array(values,np.float32);p=cl.Buffer(self.context,cl.mem_flags.READ_ONLY|cl.mem_flags.COPY_HOST_PTR,hostbuf=params)
        e1=cl.enqueue_copy(self.queue,a,src);e2=cl.enqueue_copy(self.queue,m,alpha)
        event=self.kernel(self.queue,(n,),None,a,b,p,m,np.int32(n),np.int32(count));e3=cl.enqueue_copy(self.queue,out,b);e3.wait()
        if not probe:
            self.kernel_seconds+=(event.profile.end-event.profile.start)*1e-9
            self.transfer_seconds+=sum((e.profile.end-e.profile.start)*1e-9 for e in (e1,e2,e3));self.bytes+=2*src.nbytes+alpha.nbytes
        from .processing import finish
        return finish(out,g)
