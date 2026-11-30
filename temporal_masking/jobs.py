"""Mask reservations reuse StudioJob durability and acknowledged ownership."""
import threading
from pathlib import Path
from job_manager import JobManager,ACTIVE_STATUSES
from owned_process import ProcessCleanupError

_stores_lock=threading.Lock()


class QueueBusy(RuntimeError):pass


class MaskJobs:
    def __init__(self,root):
        root=Path(root)/'.jobs'
        self.manager=JobManager(base_temp_root=root/'work',record_root=root/'records')
        self.lock=threading.RLock();self.futures={};self.acks={};self.users=0;self.closed=False;self.closing=False

    def acquire(self):
        with self.lock:
            if self.closing:raise RuntimeError('Mask job store is closing')
            self.users+=1

    def release(self):
        with self.lock:
            self.users-=1
            last=not self.users
            if last:self.closing=True
        if last:self.close()

    def reserve(self,revision,source,sha,request):
        with self.lock:
            if self.closing:raise RuntimeError('Mask job store is closed')
            records=self.manager.list_jobs()
            if self.manager._recovery_error:raise RuntimeError(self.manager._recovery_error)
            occupied={j['job_type'] for j in records if j['worker_active'] or j['status'] in ACTIVE_STATUSES}
            for slot in ('masking_0','masking_1'):
                if slot not in occupied:
                    return self.manager.create_job(slot,revision,str(source),{'source_sha256':sha,'request':request})
            raise QueueBusy('Mask inference queue busy; owners have not acknowledged cleanup')

    def launch(self,job,pool,work):
        with self.lock:
            try:
                if self.closing:raise RuntimeError('Mask job store is closed')
                future=pool.submit(work)
            except BaseException as exc:
                job.set_failed(exc);job.finish_worker(exc)
                raise
            self.futures[job.job_id]=future
            ack=self.acks[job.job_id]=threading.Event()
            future.add_done_callback(lambda completed:self._acknowledge(job,completed,ack))

    def _acknowledge(self,job,future,ack):
        try:self._finish(job,future)
        finally:ack.set()

    def _finish(self,job,future):
        error=None if future.cancelled() else future.exception()
        if isinstance(error,ProcessCleanupError):
            try:job.require_recovery(error)
            except OSError:pass
            return  # Future retains the unresolved exact owned handles.
        try:job.finish_worker(error)
        except OSError:pass  # StudioJob exposes recovery_required/reserves capacity.
        with self.lock:
            self.futures.pop(job.job_id,None);self.acks.pop(job.job_id,None)
        # Only the verified empty bookkeeping workspace is disposable. Evidence
        # lives outside this directory and is never removed by job cancellation.
        if not job.reserved:
            try:
                work=Path(job.temp_dir).resolve();root=Path(self.manager.base_temp_root).resolve()
                if work.parent==root and work.name==job.job_id:work.rmdir()
            except OSError:pass

    def get(self,identity):
        job=self.manager.get_job(identity)
        if self.manager._recovery_error:raise RuntimeError(self.manager._recovery_error)
        return job

    def public(self,job):
        data=job.to_dict();metadata=data['metadata']
        return {'id':job.job_id,'revision':data['project_revision'],'phase':data['status'],
                'result':metadata.get('result'),'error':data['error'] or metadata.get('cleanup_error'),
                'wall_seconds':metadata.get('wall_seconds'),'cancel_requested':data['cancel_requested'],
                'worker_active':data['worker_active'],'acknowledged':data['acknowledged'],'message':data['message']}

    def close(self):
        with self.lock:
            if self.closed:return
            self.closing=True
            futures=[(identity,future,self.acks[identity]) for identity,future in self.futures.items()]
        for identity,future,_ in futures:
            job=self.get(identity)
            if job is not None:job.request_cancel()
            future.cancel()
        for _,future,ack in futures:
            try:future.result()
            except BaseException:pass
            ack.wait()
        self.manager.close()  # Refuses release when cleanup remains unresolved.
        self.closed=True


def for_store(store):
    with _stores_lock:
        service=getattr(store,'_mask_jobs',None)
        if service is None or service.closed:
            service=store._mask_jobs=MaskJobs(store.root)
        return service
