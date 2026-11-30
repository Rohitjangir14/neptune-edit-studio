"""Private line protocol for bounded, crash-contained native color execution."""
from __future__ import annotations
import atexit,json,os,queue,subprocess,sys,tempfile,threading,time,weakref
from pathlib import Path
import numpy as np
from multiprocessing.shared_memory import SharedMemory
from owned_process import popen

class NativeColorError(RuntimeError):
    """The requested grade failed; no substitute frame was published."""

_live=weakref.WeakSet()
def _cleanup():
    for worker in list(_live):worker.close()
atexit.register(_cleanup)

class NativeColorProcess:
    def __init__(self,*,enabled,timeout):
        if not 1<=timeout<=600:raise ValueError('Native color timeout must be 1..600 seconds')
        self.enabled=bool(enabled);self.timeout=float(timeout);self.lock=threading.Lock()
        self.proc=None;self.directory=None;self.stderr=None;self.responses=None;self.shared=None
        self.calls=0;self.failures=0;self.restarts=0;self.transport_seconds=0.;self.last_failure=None
        _live.add(self)
    def _start(self):
        if self.proc is not None and self.proc.poll() is None:return
        self._discard()
        self.directory=tempfile.TemporaryDirectory(prefix='neptune-vnext-native-')
        root=Path(self.directory.name)
        self.stderr=(root/'worker.log').open('w+b')
        self.responses=queue.Queue(maxsize=2)
        # Process-local mitigation, set before importing NumPy/OpenCL. Existing
        # host environment is not changed, and this is not a root-cause fix.
        env=os.environ.copy();env.update(OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',
                                        PYTHONDONTWRITEBYTECODE='1',PYTHONFAULTHANDLER='1')
        script=Path(__file__).with_name('native_worker.py')
        try:
            self.proc=popen([sys.executable,'-B',str(script),str(root),
                                        '1' if self.enabled else '0'],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=self.stderr,
                text=True,encoding='utf-8',bufsize=1,env=env,
                ownership_scope=False,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        except BaseException:
            self._discard();raise
        proc=self.proc;responses=self.responses
        def read():
            try:
                while True:
                    line=proc.stdout.readline(262145)
                    if not line:break
                    if len(line)>262144:break
                    responses.put(line)
            finally:
                responses.put(None)
        threading.Thread(target=read,name='neptune-native-color-receipt',daemon=True).start()
        self.restarts+=1
    def _discard(self):
        proc,self.proc=self.proc,None
        if proc is not None:
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=3)
                except subprocess.TimeoutExpired:proc.kill();proc.wait(timeout=3)
            proc.close()
            for stream in (proc.stdin,proc.stdout):
                if stream:stream.close()
        if self.stderr:self.stderr.close();self.stderr=None
        if self.directory:self.directory.cleanup();self.directory=None
        if self.shared is not None:
            self.shared.close();self.shared.unlink();self.shared=None
    def _failure(self,message,exception_type=NativeColorError):
        self.failures+=1
        code=self.proc.poll() if self.proc else None
        if code is None and self.proc and message=='Native worker terminated':
            try:code=self.proc.wait(timeout=1)
            except subprocess.TimeoutExpired:pass
        tail=''
        if self.stderr:
            self.stderr.flush();self.stderr.seek(0)
            tail=self.stderr.read()[-6000:].decode('utf-8',errors='replace')
        self.last_failure=f'{message}; worker exit={code}; {tail}'.strip()
        self._discard()
        raise exception_type('VNext native worker failed; no graded frame published: '+self.last_failure)
    def process(self,frame,grade,masks):
        if not isinstance(frame,np.ndarray) or frame.dtype!=np.uint8 or frame.ndim!=3 or frame.shape[2]!=3:
            raise ValueError('Native color requires a uint8 HxWx3 frame')
        if not 0<frame.shape[0]*frame.shape[1]<=20_000_000:raise ValueError('Native color frame exceeds 20 MP limit')
        if len(masks)>4:raise ValueError('Native color accepts at most four local masks')
        for mask in masks:
            if not isinstance(mask,np.ndarray) or mask.shape!=frame.shape[:2] or mask.dtype not in (np.float32,np.float64):
                raise ValueError('Native color alpha mask dimensions/type mismatch')
        if frame.nbytes+sum(mask.nbytes for mask in masks)>512*1024**2:raise ValueError('Native color payload exceeds budget')
        with self.lock:
            tick=time.perf_counter();self._start();root=Path(self.directory.name)
            required=frame.nbytes*2+sum(mask.nbytes for mask in masks)
            if self.shared is None or self.shared.size<required:
                if self.shared is not None:self.shared.close();self.shared.unlink()
                self.shared=SharedMemory(create=True,size=required)
            target=np.ndarray(frame.shape,frame.dtype,buffer=self.shared.buf,offset=0);target[:]=frame;del target
            offset=frame.nbytes*2;descriptors=[]
            for mask in masks:
                target=np.ndarray(mask.shape,mask.dtype,buffer=self.shared.buf,offset=offset);target[:]=mask;del target
                descriptors.append({'offset':offset,'dtype':mask.dtype.str});offset+=mask.nbytes
            self.calls+=1
            payload={'request_id':self.calls,'grade':grade.model_dump(mode='json'),'mask_count':len(masks),'shared':{'name':self.shared.name,'shape':list(frame.shape),'masks':descriptors}}
            try:
                self.proc.stdin.write(json.dumps(payload,allow_nan=False,separators=(',',':'))+'\n');self.proc.stdin.flush()
                line=self.responses.get(timeout=self.timeout)
            except (BrokenPipeError,OSError,queue.Empty) as exc:self._failure(f'{type(exc).__name__}: no valid worker receipt')
            if line is None:self._failure('Native worker terminated')
            try:receipt=json.loads(line)
            except (ValueError,TypeError):self._failure('Invalid native worker receipt')
            if receipt.get('request_id')!=self.calls:self._failure('Native worker receipt identity mismatch')
            if not receipt.get('ok'):
                category=ValueError if receipt.get('error_type') in ('ValueError','ValidationError') else NativeColorError
                self._failure(receipt.get('error','Native execution rejected'),category)
            try:
                result=np.ndarray(frame.shape,frame.dtype,buffer=self.shared.buf,offset=frame.nbytes).copy()
                if result.shape!=frame.shape or result.dtype!=frame.dtype:self._failure('Native output dimensions/type mismatch')
            except (OSError,ValueError) as exc:self._failure(str(exc))
            self.transport_seconds+=time.perf_counter()-tick
            return result,receipt['status']
    def telemetry(self):
        return {'execution_boundary':'isolated_native_process','native_fault_repaired':False,
                'worker_started':bool(self.proc is not None and self.proc.poll() is None),
                'native_worker_calls':self.calls,'native_worker_failures':self.failures,
                'native_worker_starts':self.restarts,'native_transport_and_compute_seconds':self.transport_seconds,
                'last_native_failure':self.last_failure,'native_timeout_seconds':self.timeout,
                'native_payload_transport':'bounded_shared_memory','native_shared_bytes':self.shared.size if self.shared is not None else 0,
                'worker_thread_mitigation':{'OPENBLAS_NUM_THREADS':'1','OMP_NUM_THREADS':'1'}}
    def close(self):
        with self.lock:self._discard()
