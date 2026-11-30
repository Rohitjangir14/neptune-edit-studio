"""Bounded native executor with a process boundary around VNext math.

The worker retains the existing CPU/OpenCL implementation and measured parity
admission. A native library failure aborts this request, rather than terminating
the Studio or substituting an ungraded frame. This contains the known fault; it
does not claim to repair the undiagnosed NumPy/Windows access violation.
"""
import os,time,threading,copy
from concurrent.futures import ThreadPoolExecutor
import numpy as np
from .processing import process

class _InProcessExecutor:
    def __init__(self,enabled=True):
        self.enabled=enabled;self.lock=threading.Lock();self.pool=None
        self.workers=min(4,max(1,(os.cpu_count() or 2)//2))
        self.frames=0;self.seconds=0.;self.local_seconds=0.
        self.device=None;self.failure=None;self.validated=set();self.trials={};self.gpu_frames=0;self.gpu_seconds=0.;self.probe_seconds=0.
        self.startup_seconds=0.
    def process(self,frame,grade,local_masks=None):
        start=time.perf_counter();masks=local_masks or []
        if not grade.enabled or grade.strength==0:return frame
        if grade.vnext.locals and len(masks)!=len(grade.vnext.locals):raise ValueError('Missing verified local color masks')
        if any(m.shape!=frame.shape[:2] or not np.isfinite(m).all() or m.min()<0 or m.max()>1 for m in masks):raise ValueError('Invalid local color alpha')
        supported=grade.profile.transfer.value in ('bt709','unspecified') and grade.profile.primaries.value in ('bt709','unspecified')
        with self.lock:
            if self.enabled and supported and not self.failure and grade.enabled and grade.strength:
                try:
                    from .opencl import Device
                    if self.device is None:
                        init=time.perf_counter()
                        try:self.device=Device(frame,grade,masks)
                        finally:self.startup_seconds+=time.perf_counter()-init
                    key=grade.model_dump_json()
                    if key not in self.validated:
                        rng=np.random.default_rng(1886);real=frame.reshape(-1,3)[::max(1,frame.shape[0]*frame.shape[1]//512)][:512]
                        sample=np.concatenate([real,rng.integers(0,256,(512,3),dtype=np.uint8)]).reshape(1,-1,3)
                        sample_masks=[rng.random(sample.shape[:2],dtype=np.float32) for op in grade.vnext.locals]
                        expected=process(sample,grade,sample_masks);actual=self.device.run(sample,grade,sample_masks,probe=True)
                        if np.abs(expected.astype(np.int16)-actual.astype(np.int16)).max()>1:raise RuntimeError('VNext GPU parity exceeded one code value')
                        self.validated.add(key)
                    shape=str((frame.shape,len(masks),bool(grade.vnext.finishing.bloom)))
                    if shape not in self.trials:
                        probe=time.perf_counter();cpu_start=time.perf_counter();self._cpu(frame,grade,masks);cpu=time.perf_counter()-cpu_start
                        gpu_start=time.perf_counter();self.device.run(frame,grade,masks,probe=True);gpu=time.perf_counter()-gpu_start
                        self.trials[shape]={'cpu_seconds':cpu,'gpu_host_seconds':gpu,'selected':'gpu' if gpu<cpu else 'cpu'};self.probe_seconds+=time.perf_counter()-probe
                    if self.trials[shape]['selected']=='gpu':
                        tick=time.perf_counter();result=self.device.run(frame,grade,masks);self.gpu_seconds+=time.perf_counter()-tick;self.gpu_frames+=1;return result
                except Exception as exc:self.failure=f'{type(exc).__name__}: {exc}'
            cpu_start=time.perf_counter();result=self._cpu(frame,grade,masks)
        seconds=time.perf_counter()-cpu_start;self.frames+=1;self.seconds+=seconds
        if masks:self.local_seconds+=seconds
        return result
    def _cpu(self,frame,grade,masks):
        # Tile only the point operation; preserve one full-image spatial finish.
        original=grade
        if grade.vnext.finishing.bloom:
            grade=grade.model_copy(deep=True);grade.vnext.finishing.bloom=0
        if frame.shape[0]*frame.shape[1]<65536:result=process(frame,grade,masks)
        else:
            if self.pool is None:self.pool=ThreadPoolExecutor(max_workers=self.workers,thread_name_prefix='neptune-perceptual-color')
            result=np.empty_like(frame)
            def tile(y):result[y:y+64]=process(frame[y:y+64],grade,[m[y:y+64] for m in masks])
            list(self.pool.map(tile,range(0,frame.shape[0],64)))
        if original.vnext.finishing.bloom:
            from .processing import finish
            result=finish(result,original)
        return result
    def close(self):
        if self.pool is not None:self.pool.shutdown(wait=True,cancel_futures=True)
    def status(self):
        return {'cpu_frames':self.frames,'cpu_seconds':self.seconds,'frames_with_local_seconds':self.local_seconds,'gpu_frames':self.gpu_frames,'gpu_host_seconds':self.gpu_seconds,'workers':self.workers,'fallback_reason':self.failure,'device':self.device.name if self.device else None,'gpu_kernel_seconds':self.device.kernel_seconds if self.device else 0,'gpu_transfer_seconds':self.device.transfer_seconds if self.device else 0,'gpu_transfer_bytes':self.device.bytes if self.device else 0,'allocated_device_buffer_bytes':self.device.allocated_bytes if self.device else 0,'performance_trials':copy.deepcopy(self.trials),'device_trials':copy.deepcopy(self.device.trials) if self.device else [],'startup_seconds':self.startup_seconds,'probe_seconds':self.probe_seconds,'support':'BT.709/explicitly assumed SDR: global/local point transforms on admitted OpenCL; optional highlight bloom is a shared CPU spatial stage. Other admitted profiles use full CPU math.'}


class Executor:
    """Public API; native execution never runs in the caller's threads.

    One persistent child and one in-flight frame per executor keep model/device
    startup reusable. Arrays use private bounded files, no pickle or project
    paths. A failed child is discarded; a later explicit request may restart it.
    """
    def __init__(self,enabled=True,*,timeout=120):
        from .native_protocol import NativeColorProcess
        self.enabled=enabled
        self._native=NativeColorProcess(enabled=enabled,timeout=timeout)
        self._status={'cpu_frames':0,'gpu_frames':0,'workers':0,'device':None,
                      'fallback_reason':None,'execution_boundary':'isolated_native_process',
                      'native_fault_repaired':False,'worker_started':False}
    def process(self,frame,grade,local_masks=None):
        if not grade.enabled or grade.strength==0:return frame
        result,status=self._native.process(frame,grade,local_masks or [])
        self._status=status
        return result
    def close(self):self._native.close()
    def status(self):
        status=copy.deepcopy(self._status)
        status.update(self._native.telemetry())
        return status
