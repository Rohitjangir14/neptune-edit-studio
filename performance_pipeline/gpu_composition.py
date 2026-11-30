"""Optional exact straight-alpha execution inside the canonical renderer.

The CPU still evaluates saved layers, clocks, transforms, masks and typography.
A bounded double buffer lets preparation of the next layer overlap queued GPU
work. No alternate timeline, implicit effect, resampling or audio graph exists.
"""
import copy
import os
from pathlib import Path
import sys
import threading
import time
from contextlib import nullcontext

import cv2
import numpy as np


KERNEL = r'''
#pragma OPENCL FP_CONTRACT OFF
__kernel void over(__global uchar4 *canvas, __global const uchar4 *layer,
                   int count, int under) {
    int i=get_global_id(0); if(i>=count)return;
    float4 bg=convert_float4(under ? layer[i] : canvas[i])/255.0f;
    float4 fg=convert_float4(under ? canvas[i] : layer[i])/255.0f;
    float a=fg.w+bg.w*(1.0f-fg.w);
    float3 p=fg.xyz*fg.w+bg.xyz*bg.w*(1.0f-fg.w);
    float3 rgb=a>1.e-8f?p/a:(float3)(0.0f);
    canvas[i]=convert_uchar4_sat_rtz(clamp((float4)(rgb,a)*255.0f+0.5f,0.0f,255.0f));
}
__kernel void over_roi(__global uchar4 *canvas,__global const uchar4 *layer,
                       int width,int x,int y,int w,int h){
 int j=get_global_id(0);if(j>=w*h)return;int i=(y+j/w)*width+x+j%w;
 float4 bg=convert_float4(canvas[i])/255.0f,fg=convert_float4(layer[j])/255.0f;
 float a=fg.w+bg.w*(1.0f-fg.w);
 float3 p=fg.xyz*fg.w+bg.xyz*bg.w*(1.0f-fg.w);
 float3 rgb=a>1.e-8f?p/a:(float3)(0.0f);
 canvas[i]=convert_uchar4_sat_rtz(clamp((float4)(rgb,a)*255.0f+0.5f,0.0f,255.0f));
}
__kernel void under_bgr(__global uchar4 *canvas,__global const uchar *source,int count){
 int i=get_global_id(0);if(i>=count)return;
 float4 fg=convert_float4(canvas[i])/255.0f;
 float3 bg=(float3)(source[i*3+2],source[i*3+1],source[i*3])/255.0f;
 float a=fg.w+1.0f*(1.0f-fg.w);
 float3 p=fg.xyz*fg.w+bg*1.0f*(1.0f-fg.w);
 float3 rgb=a>1.e-8f?p/a:(float3)(0.0f);
 canvas[i]=convert_uchar4_sat_rtz(clamp((float4)(rgb,a)*255.0f+0.5f,0.0f,255.0f));
}
'''


class GPUComposition:
    def __init__(self, enabled=True, *, max_device_bytes=256*1024**2, color_source=None):
        self.enabled = enabled
        self.max_device_bytes = max_device_bytes
        self.lock = threading.RLock()
        self.context = self.queue = self.program = self.kernel = None
        self.buffers = None
        self.device = None
        self.reason = None
        self.last_cpu_reason=None
        self.closed = False
        self.trials = {}
        self.device_trials = []
        self.gpu_frames = self.cpu_frames = self.gpu_layers = 0
        self.kernel_seconds = self.upload_seconds = self.download_seconds = 0.
        self.host_seconds = self.cpu_seconds = 0.
        self.transfer_bytes = self.probe_operations = self.queued_preparations = 0
        self.color_source=color_source
        if color_source is not None:color_source.resident_enabled=True
        self.resident_backgrounds=0;self.saved_upload_bytes=0;self.sparse_upload_bytes_saved=0

    @staticmethod
    def _reference(factory, shape, background, cancel):
        from editing_core.composition import alpha_over
        canvas = np.zeros(shape, np.uint8)
        for layer in factory():
            if cancel and cancel():
                raise RuntimeError('Obsolete/cancelled composition')
            canvas = alpha_over(canvas, layer)
        if cancel and cancel():
            raise RuntimeError('Obsolete/cancelled composition')
        return alpha_over(background, canvas) if background is not None else canvas

    def _start(self):
        os.environ.setdefault('PYOPENCL_NO_CACHE', '1')
        try:
            import pyopencl as cl
        except ImportError:
            optional = Path(__file__).resolve().parents[1]/'data/gpu_dependencies'
            if optional.is_dir() and str(optional) not in sys.path:
                sys.path.insert(0, str(optional))
            import pyopencl as cl
        self.cl = cl
        choices = []
        for platform in cl.get_platforms():
            for device in platform.get_devices(device_type=cl.device_type.GPU):
                entry = {'device': device.name.strip()}
                self.device_trials.append(entry)
                if not device.single_fp_config & cl.device_fp_config.CORRECTLY_ROUNDED_DIVIDE_SQRT:
                    entry['reason'] = 'Correctly rounded float32 division unavailable'
                    continue
                try:
                    shared=getattr(self.color_source,'context',None)
                    self.context = shared if shared is not None and shared.devices[0].int_ptr==device.int_ptr else cl.Context([device])
                    self.queue = cl.CommandQueue(self.context, properties=cl.command_queue_properties.PROFILING_ENABLE)
                    self.program = cl.Program(self.context, KERNEL).build(options=['-cl-fp32-correctly-rounded-divide-sqrt'])
                    self.kernel = cl.Kernel(self.program, 'over')
                    self.roi_kernel=cl.Kernel(self.program,'over_roi')
                    self.under_kernel=cl.Kernel(self.program,'under_bgr')
                    self.buffers = None
                    # Independent colours and alpha, including hidden RGB and
                    # every 8-bit alpha value. Exact, not one-code tolerance.
                    rng = np.random.default_rng(257)
                    a = rng.integers(0, 256, (128, 256, 4), dtype=np.uint8)
                    b = rng.integers(0, 256, a.shape, dtype=np.uint8)
                    b[..., 3] = np.arange(256, dtype=np.uint8)
                    for opaque in (False, True):
                        if opaque:
                            a[..., 3] = 255
                        expected = self._reference(lambda: iter((a, b)), a.shape, None, None)
                        out, metric = self._run(lambda: iter((a, b)), a.shape, None, None)
                        self.probe_operations += metric['layers']
                        if not np.array_equal(out, expected):
                            raise RuntimeError('GPU straight-alpha reference parity is not exact')
                    entry['host_seconds'] = metric['host_seconds']
                    entry['exact_parity'] = True
                    choices.append((metric['host_seconds'], device.name.strip(), self.context,
                                    self.queue, self.program, self.kernel, self.buffers,self.roi_kernel,self.under_kernel))
                except Exception as exc:
                    entry['reason'] = f'{type(exc).__name__}: {exc}'
        if not choices:
            self.context = self.queue = self.program = self.kernel = None
            self.buffers = None
            raise RuntimeError('No exact OpenCL composition device admitted')
        _, self.device, self.context, self.queue, self.program, self.kernel, self.buffers,self.roi_kernel,self.under_kernel = min(choices, key=lambda row: row[0])

    def _run(self, factory, shape, background, cancel):
        started=time.perf_counter()
        borrow=self.color_source.borrow_resident(background,self.context) if self.color_source is not None and background is not None else nullcontext(None)
        with borrow as resident:
            out,metric=self._run_impl(factory,shape,background,cancel,resident)
            metric['host_seconds']=time.perf_counter()-started
            return out,metric

    def _run_impl(self, factory, shape, background, cancel, resident=None):
        start = time.perf_counter()
        cl = self.cl
        size = int(np.prod(shape))
        if size*3 > self.max_device_bytes:
            raise ValueError('Composition device buffers exceed budget')
        if self.buffers is None or self.buffers[0] != size:
            self.buffers = (size, cl.Buffer(self.context, cl.mem_flags.READ_WRITE, size),
                            cl.Buffer(self.context, cl.mem_flags.READ_ONLY, size),
                            cl.Buffer(self.context, cl.mem_flags.READ_ONLY, size))
        _, canvas, *slots = self.buffers
        cl.enqueue_fill_buffer(self.queue, canvas, np.uint32(0), 0, size)
        pending = [None, None]
        uploads, kernels = [], []
        metric = {'layers': 0, 'queued_preparations': 0, 'transfer_bytes': size,
                  'resident_backgrounds':0,'saved_upload_bytes':0,'sparse_upload_bytes_saved':0}

        def submit(layer, index, under=False):
            if cancel and cancel():
                raise RuntimeError('Obsolete/cancelled composition')
            if not isinstance(layer, np.ndarray) or layer.shape != shape or layer.dtype != np.uint8:
                raise ValueError('Composition requires equal uint8 RGBA rasters')
            slot = index % 2
            if pending[slot] is not None:
                pending[slot][0].wait()
            if under:
                host=np.ascontiguousarray(layer);bounds=None
            else:
                x,y,w,h=cv2.boundingRect(layer[...,3]);bounds=(x,y,w,h)
                if w==0 or h==0:
                    metric['sparse_upload_bytes_saved']+=size
                    return
                host=np.ascontiguousarray(layer[y:y+h,x:x+w])
                metric['sparse_upload_bytes_saved']+=size-host.nbytes
            upload = cl.enqueue_copy(self.queue, slots[slot], host, is_blocking=False)
            if bounds is None:
                event = self.kernel(self.queue, (shape[0]*shape[1],), None,
                                    canvas, slots[slot], np.int32(shape[0]*shape[1]), np.int32(under))
            else:
                x,y,w,h=bounds
                event=self.roi_kernel(self.queue,(w*h,),None,canvas,slots[slot],
                     np.int32(shape[1]),np.int32(x),np.int32(y),np.int32(w),np.int32(h))
            # Retain host memory until its asynchronous copy and use finish.
            pending[slot] = (event, host)
            uploads.append(upload)
            kernels.append(event)
            metric['transfer_bytes'] += host.nbytes
            self.queue.flush()

        try:
            iterator = iter(factory())
            while True:
                if cancel and cancel():
                    raise RuntimeError('Obsolete/cancelled composition')
                queued = bool(kernels and kernels[-1].command_execution_status != cl.command_execution_status.COMPLETE)
                try:
                    layer = next(iterator)
                except StopIteration:
                    break
                if queued:
                    metric['queued_preparations'] += 1
                submit(layer, metric['layers'])
                metric['layers'] += 1
            if background is not None:
                if resident is not None:
                    kernels.append(self.under_kernel(self.queue,(shape[0]*shape[1],),None,canvas,resident,np.int32(shape[0]*shape[1])))
                    metric['resident_backgrounds']=1;metric['saved_upload_bytes']=size
                else:submit(background, metric['layers'], under=True)
            out = np.empty(shape, np.uint8)
            download = cl.enqueue_copy(self.queue, out, canvas, is_blocking=False)
            download.wait()
            if cancel and cancel():
                raise RuntimeError('Obsolete/cancelled composition')
            metric.update(host_seconds=time.perf_counter()-start,
                          kernel_seconds=sum((e.profile.end-e.profile.start)*1e-9 for e in kernels),
                          upload_seconds=sum((e.profile.end-e.profile.start)*1e-9 for e in uploads),
                          download_seconds=(download.profile.end-download.profile.start)*1e-9)
            return out, metric
        finally:
            # A failed/cancelled request cannot reuse an in-flight host buffer.
            self.queue.finish()

    def compose(self, factory, shape, *, layer_count, background=None, cancel=None):
        with self.lock:
            if self.closed:
                raise RuntimeError('Composition executor is closed')
            def reference():
                start = time.perf_counter()
                out = self._reference(factory, shape, background, cancel)
                self.cpu_seconds += time.perf_counter()-start
                self.cpu_frames += 1
                return out
            if cancel and cancel():
                raise RuntimeError('Obsolete/cancelled composition')
            # No optional setup/allocation for explicit CPU or oversize work.
            if not self.enabled or self.reason or int(np.prod(shape))*3 > self.max_device_bytes:
                self.last_cpu_reason=('GPU disabled by caller' if not self.enabled else self.reason or 'Device memory budget would be exceeded')
                return reference()
            trial_key = str((tuple(shape), layer_count, background is not None))
            if self.trials.get(trial_key, {}).get('selected') == 'cpu':
                self.last_cpu_reason='Measured CPU layer composition was faster for this workload'
                return reference()
            try:
                if self.context is None:
                    self._start()
                expected = None
                if trial_key not in self.trials:
                    tick = time.perf_counter()
                    expected = self._reference(factory, shape, background, cancel)
                    cpu_seconds = time.perf_counter()-tick
                out, metric = self._run(factory, shape, background, cancel)
                if expected is not None:
                    if not np.array_equal(expected, out):
                        raise RuntimeError('GPU full composition reference parity is not exact')
                    # Bounded shape/layer admission inventory, not frame history.
                    if len(self.trials) >= 64:
                        self.trials.pop(next(iter(self.trials)))
                    selected = 'gpu' if metric['host_seconds'] < cpu_seconds else 'cpu'
                    self.trials[trial_key] = {'cpu_seconds': cpu_seconds,
                                             'gpu_host_seconds': metric['host_seconds'],
                                             'exact_parity': True, 'selected': selected}
                    if selected == 'cpu':
                        self.last_cpu_reason='Measured CPU layer composition was faster for this workload'
                        self.cpu_seconds += cpu_seconds
                        self.cpu_frames += 1
                        return expected
                self.gpu_frames += 1
                self.gpu_layers += metric['layers']
                self.host_seconds += metric['host_seconds']
                self.transfer_bytes += metric['transfer_bytes']
                self.queued_preparations += metric['queued_preparations']
                for name in ('resident_backgrounds','saved_upload_bytes','sparse_upload_bytes_saved'):
                    setattr(self,name,getattr(self,name)+metric[name])
                for name in ('kernel_seconds', 'upload_seconds', 'download_seconds'):
                    setattr(self, name, getattr(self, name)+metric[name])
                return out
            except Exception as exc:
                if cancel and cancel():
                    raise RuntimeError('Obsolete/cancelled composition') from exc
                self.reason = f'{type(exc).__name__}: {exc}'
                # Re-evaluate the complete canonical factory after any partial
                # device work. Never publish half a layer stack.
                return reference()

    def status(self):
        with self.lock:
            return copy.deepcopy({'enabled': self.enabled, 'device': self.device,
                'gpu_frames': self.gpu_frames, 'gpu_layers': self.gpu_layers,
                'cpu_frames': self.cpu_frames, 'cpu_seconds': self.cpu_seconds,
                'host_seconds': self.host_seconds, 'kernel_seconds': self.kernel_seconds,
                'upload_seconds': self.upload_seconds, 'download_seconds': self.download_seconds,
                'transfer_bytes': self.transfer_bytes, 'probe_operations': self.probe_operations,
                'resident_backgrounds':self.resident_backgrounds,'saved_upload_bytes':self.saved_upload_bytes,
                'sparse_upload_bytes_saved':self.sparse_upload_bytes_saved,
                'preparations_with_gpu_work_queued': self.queued_preparations,
                'allocated_device_bytes': self.buffers[0]*3 if self.buffers else 0,
                'max_device_bytes': self.max_device_bytes, 'performance_trials': self.trials,
                'device_trials': self.device_trials, 'fallback_reason': self.reason,
                'last_cpu_reason':self.last_cpu_reason,
                'support': 'Exact straight-alpha composition of canonical CPU-prepared RGBA layers; CPU timing/transforms/masks/text and audio remain authoritative'})

    def close(self):
        with self.lock:
            if self.queue is not None:
                self.queue.finish()
            self.buffers = self.kernel = self.program = self.queue = self.context = None
            self.closed = True
