"""One bounded visual owner; urgent final jobs precede queued reviews."""
from concurrent.futures import Future
import itertools,queue,threading

class PriorityExecutor:
    def __init__(self,name='neptune-visual'):
        self.queue=queue.PriorityQueue();self.serial=itertools.count();self.lock=threading.Lock();self.closed=False
        self.thread=threading.Thread(target=self._run,name=name,daemon=True);self.thread.start()
    def submit(self,fn,*args,**kwargs):return self.submit_priority(10,fn,*args,**kwargs)
    def submit_priority(self,priority,fn,*args,**kwargs):
        with self.lock:
            if self.closed:raise RuntimeError('Executor is closed')
            future=Future();self.queue.put((priority,next(self.serial),future,fn,args,kwargs));return future
    def _run(self):
        while True:
            _,_,future,fn,args,kwargs=self.queue.get()
            if fn is None:return
            if not future.set_running_or_notify_cancel():continue
            try:future.set_result(fn(*args,**kwargs))
            except BaseException as exc:future.set_exception(exc)
            finally:del future,fn,args,kwargs
    def shutdown(self,wait=True,*,cancel_futures=False):
        with self.lock:
            if not self.closed:
                self.closed=True
                if cancel_futures:
                    while True:
                        try:item=self.queue.get_nowait()
                        except queue.Empty:break
                        item[2].cancel()
                self.queue.put((float('inf'),next(self.serial),None,None,(),{}))
        if wait and threading.current_thread() is not self.thread:self.thread.join()
