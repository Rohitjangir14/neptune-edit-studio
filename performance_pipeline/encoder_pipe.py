"""Bounded stderr draining, blocked writes and encoder finalization."""
import math,os,subprocess,threading,time
from owned_process import terminate_tree,ProcessCleanupError

class EncoderPipe:
    def __init__(self,process,timeout=None,finalize_timeout=None):
        self.process=process;self.timeout=float(timeout or os.environ.get('NEPTUNE_PIPE_STALL_SECONDS','60'))
        self.finalize_timeout=float(finalize_timeout if finalize_timeout is not None else os.environ.get('NEPTUNE_ENCODER_FINALIZE_SECONDS','60'))
        if not math.isfinite(self.finalize_timeout) or self.finalize_timeout<=0:
            raise ValueError('Encoder finalization timeout must be finite and positive')
        self.finished=False;self.finish_error=None
        self.tail=bytearray();self.deadline=None;self.stalled=False;self.closed=threading.Event();self.lock=threading.Lock()
        def read():
            try:
                while True:
                    data=process.stderr.read(4096)
                    if not data:break
                    with self.lock:self.tail.extend(data);del self.tail[:-65536]
            except (OSError,ValueError):pass
        self.reader=threading.Thread(target=read,name='neptune-encoder-stderr',daemon=True);self.reader.start()
        def watch():
            while not self.closed.wait(.25):
                deadline=self.deadline
                if deadline is not None and time.monotonic()>deadline:
                    self.stalled=True
                    try:terminate_tree(process)
                    except Exception:pass
                    return
        self.watcher=threading.Thread(target=watch,name='neptune-encoder-write-watch',daemon=True);self.watcher.start()
    def write(self,data):
        self.deadline=time.monotonic()+self.timeout
        try:
            self.process.stdin.write(data)
            if self.stalled:raise BrokenPipeError('Encoder write stalled past its deadline')
        finally:self.deadline=None
    def finish(self,cancel_check=None):
        if self.finished:
            if self.finish_error is not None:raise self.finish_error
            with self.lock:return bytes(self.tail)
        # No more writes follow finish. Join the watchdog before either thread
        # can close the owned Job Object; cleanup must have one owner.
        self.closed.set();self.watcher.join(timeout=7)
        if self.watcher.is_alive():raise ProcessCleanupError([self.process],RuntimeError('Encoder write watchdog cleanup has not acknowledged'))
        failure=None;deadline=time.monotonic()+self.finalize_timeout
        try:
            while True:
                if cancel_check and cancel_check():raise RuntimeError('Export cancelled by user during encoder finalization')
                remaining=deadline-time.monotonic()
                if remaining<=0:raise TimeoutError(f'Encoder finalization exceeded {self.finalize_timeout:g} seconds')
                try:self.process.wait(timeout=min(.1,remaining))
                except subprocess.TimeoutExpired:continue
                if cancel_check and cancel_check():raise RuntimeError('Export cancelled by user during encoder finalization')
                break
        except BaseException as exc:failure=exc
        # Reap the exact tree before inherited stderr; descendants can retain
        # that handle after the encoder itself exits. Retain cleanup failures.
        try:
            if failure is not None:terminate_tree(self.process)
            elif hasattr(self.process,'wait_tree'):self.process.close()
        except ProcessCleanupError:raise
        except BaseException as exc:raise ProcessCleanupError([self.process],exc) from exc
        self.reader.join(timeout=5)
        if self.reader.is_alive():raise ProcessCleanupError([self.process],RuntimeError('Encoder stderr cleanup has not acknowledged'))
        if self.process.stderr:self.process.stderr.close()
        self.finished=True;self.finish_error=failure
        if failure is not None:raise failure
        with self.lock:return bytes(self.tail)
