"""Durable Studio identities and worker-acknowledged execution reservations."""
import copy, json, os, shutil, threading, time, uuid
from pathlib import Path
JOB_STATUS_QUEUED='queued'
JOB_STATUS_RUNNING='running'
JOB_STATUS_CANCEL_REQUESTED='cancel_requested'
JOB_STATUS_COMPLETED='completed'
JOB_STATUS_FAILED='failed'
JOB_STATUS_CANCELLED='cancelled'
JOB_STATUS_INTERRUPTED='interrupted'
ACTIVE_STATUSES=frozenset(('queued','running','cancel_requested','recovery_required'))
TERMINAL_STATUSES=frozenset(('completed','failed','cancelled','interrupted'))

def atomic_job_json(path,value):
    """Persist receipts atomically; storage failures never imply success."""
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_name('.'+path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        with temporary.open('x',encoding='utf8') as stream:
            json.dump(value,stream,ensure_ascii=False,allow_nan=False,indent=2)
            stream.flush();os.fsync(stream.fileno())
        for attempt in range(5):
            try:os.replace(temporary,path);break
            except PermissionError:
                if attempt==4:raise
                time.sleep(.02*(attempt+1))
    finally:temporary.unlink(missing_ok=True)

class StudioJob:
    def __init__(self,job_id,job_type,project_revision=None,source_file=None,metadata=None,temp_dir=None,persist=None):
        self.job_id,self.job_type=job_id,job_type
        self.status=JOB_STATUS_QUEUED;self.created_at=time.time()
        self.started_at=self.completed_at=None
        self.project_revision,self.source_file=project_revision,source_file
        self.progress,self.message=0,'Queued';self.error=self.output_file=None
        self.metadata=metadata or {};self.temp_dir=temp_dir
        self._cancel_requested=self._worker_active=self._acknowledged=False
        self._persist=persist;self._persistence_error=None;self._lock=threading.RLock()
    def _save(self):
        if self._persist:
            try:
                data=self.to_dict();data['status']=self.status
                data.pop('recorded_status',None)
                data['message']=self.message
                self._persist(data);self._persistence_error=None
            except OSError as exc:self._persistence_error=str(exc);raise
    @property
    def reserved(self):
        with self._lock:return self._worker_active or self.status in ACTIVE_STATUSES or self._persistence_error is not None
    def begin_worker(self):
        with self._lock:
            if self._acknowledged or self.status in TERMINAL_STATUSES:return False
            if self._worker_active:raise RuntimeError('Job already has an execution owner')
            self._worker_active=True;self.started_at=self.started_at or time.time()
            if not self._cancel_requested:self.status,self.message=JOB_STATUS_RUNNING,'Processing...'
            self._save();return not self._cancel_requested
    def set_running(self,message='Processing...'):
        with self._lock:
            if self.status not in ('queued','running'):return False
            self.status='running';self.started_at=self.started_at or time.time();self.message=message
            self._save();return True
    def update_progress(self,progress,message=None):
        with self._lock:
            if self.status not in ('queued','running'):return False
            self.progress=max(0,min(100,progress))
            if message is not None:self.message=message
            return True  # No fsync for each rendered frame.
    def set_completed(self,output_file=None,message='Completed successfully'):
        with self._lock:
            if self.status in TERMINAL_STATUSES or self._cancel_requested:return False
            self.status,self.completed_at,self.progress='completed',time.time(),100
            self.output_file,self.message=output_file,message;self._save();return True
    def set_failed(self,error):
        with self._lock:
            if self.status in TERMINAL_STATUSES or self._cancel_requested:return False
            self.status,self.completed_at='failed',time.time();self.error=str(error);self.message='Failed: '+str(error)
            self._save();return True
    def complete_with(self,publish,message='Completed successfully',output_file=None):
        """Serialize a final project publication with cancellation intent."""
        with self._lock:
            if self.status in TERMINAL_STATUSES or self._cancel_requested:return False
            publish()
            return self.set_completed(output_file=output_file,message=message)
    def request_cancel(self):
        with self._lock:
            if self.status in TERMINAL_STATUSES:return False
            if self._cancel_requested:return True
            self._cancel_requested=True;self.status='cancel_requested'
            self.message='Cancellation requested; waiting for worker acknowledgement';self._save();return True
    def is_cancelled(self):
        """Compatibility signal predicate; this does not prove termination."""
        with self._lock:return self._cancel_requested
    def finish_worker(self,error=None):
        """Owner calls AFTER futures, child trees and resource cleanup finish."""
        with self._lock:
            if self._acknowledged:return
            if self.status not in TERMINAL_STATUSES:
                self.completed_at=time.time()
                if self._cancel_requested:self.status,self.message='cancelled','Cancelled; worker stopped'
                else:
                    self.status,self.error='failed',str(error or 'Worker exited without an outcome')
                    self.message='Failed: '+self.error
            self._worker_active,self._acknowledged=False,True;self._save()
    def require_recovery(self,error):
        """Failed ownership cleanup cannot acknowledge termination or release."""
        with self._lock:
            self.metadata['cleanup_error']=str(error)
            if self.status not in TERMINAL_STATUSES:self.status='recovery_required'
            self.message='Worker cleanup requires recovery: '+str(error)
            self._save()
    def register_pid(self,pid):
        raise RuntimeError('Use owned_process.popen; bare PIDs do not establish ownership')
    def to_dict(self):
        with self._lock:
            result={name:copy.deepcopy(getattr(self,name)) for name in ('job_id','job_type','status','progress','message','error','output_file','project_revision','source_file','created_at','started_at','completed_at','metadata')}
            result.update(worker_active=self._worker_active,acknowledged=self._acknowledged,cancel_requested=self._cancel_requested)
            if self._persistence_error:result.update(status='recovery_required',recorded_status=self.status,message='Job record could not be saved: '+self._persistence_error)
            elif self._worker_active and self.metadata.get('cleanup_error'):
                result.update(status='recovery_required',recorded_status=self.status,message=self.message)
            return result

class JobManager:
    def __init__(self,base_temp_root=None,record_root=None):
        self._jobs={};self._lock=threading.RLock()
        self.base_temp_root=str(Path(base_temp_root or 'data/studio_jobs/work').resolve())
        self.record_root=Path(record_root or (Path(base_temp_root)/'records' if base_temp_root else 'data/studio_jobs/records')).resolve()
        self._loaded=False;self._recovery_error=None
        self._store_lock=None
    def _claim_store(self):
        # One application owner per durable job store. A second live instance
        # must not call an active owner's records "interrupted" and admit work.
        self.record_root.mkdir(parents=True,exist_ok=True)
        stream=(self.record_root/'.owner.lock').open('a+b')
        try:
            if os.name=='nt':
                import msvcrt
                stream.seek(0,2)
                if not stream.tell():stream.write(b'0');stream.flush()
                stream.seek(0);msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            stream.close();raise RuntimeError('Job store still has a live application owner')
        self._store_lock=stream
    def close(self):
        """Release the store only after its local execution owners have exited."""
        with self._lock:
            if any(j._worker_active for j in self._jobs.values()):
                raise RuntimeError('Cannot close job store with live execution owners')
            if self._store_lock:
                if os.name=='nt':
                    import msvcrt
                    self._store_lock.seek(0);msvcrt.locking(self._store_lock.fileno(),msvcrt.LK_UNLCK,1)
                else:
                    import fcntl
                    fcntl.flock(self._store_lock,fcntl.LOCK_UN)
                self._store_lock.close();self._store_lock=None
                self._loaded=False
    def _load(self):
        if self._loaded:return
        self._claim_store()
        if self.record_root.exists():
            for path in sorted(self.record_root.glob('*.json')):
                try:
                    record=json.loads(path.read_text(encoding='utf8'))
                    if record.get('format')!='neptune-studio-job-1':raise ValueError('Unknown job record format')
                    data=record['job'];jid=data['job_id']
                    if path.stem!=jid or not jid.startswith('job_') or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789_' for c in jid):raise ValueError('Invalid job identity')
                    if data['status'] not in ACTIVE_STATUSES|TERMINAL_STATUSES:raise ValueError('Unknown job state')
                    job=StudioJob(jid,data['job_type'],persist=lambda value,p=path:atomic_job_json(p,{'format':'neptune-studio-job-1','job':value}))
                    for name in ('status','progress','message','error','output_file','project_revision','source_file','created_at','started_at','completed_at','metadata'):setattr(job,name,data[name])
                    job._cancel_requested=bool(data.get('cancel_requested'));job._acknowledged=True
                    if job.status in ACTIVE_STATUSES:
                        job.status,job.completed_at='interrupted',time.time()
                        job.error='Application restarted before worker acknowledgement; work was not resumed';job.message=job.error;job._save()
                    self._jobs[jid]=job
                except (OSError,ValueError,KeyError,TypeError) as exc:self._recovery_error='Unresolved job record '+path.name+': '+str(exc)
        self._loaded=True
    def create_job(self,job_type,project_revision=None,source_file=None,metadata=None):
        with self._lock:
            self._load()
            if self._recovery_error:raise RuntimeError(self._recovery_error)
            if not job_type or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789_' for c in job_type):raise ValueError('Invalid job type')
            for job in self._jobs.values():
                same_capacity=job.job_type==job_type or {job.job_type,job_type}<= {'export','caption_delivery'}
                if same_capacity and job.reserved:raise RuntimeError(f'A {job_type} job still owns capacity ({job.job_id}).')
            jid='job_'+job_type+'_'+uuid.uuid4().hex;work=Path(self.base_temp_root)/jid;work.mkdir(parents=True,exist_ok=False)
            path=self.record_root/(jid+'.json')
            job=StudioJob(jid,job_type,project_revision,source_file,metadata,str(work),lambda value:atomic_job_json(path,{'format':'neptune-studio-job-1','job':value}))
            job._save();self._jobs[jid]=job;return job
    def get_job(self,job_id):
        with self._lock:self._load();return self._jobs.get(job_id)
    def get_latest_job(self,job_type):
        with self._lock:
            self._load();return max((j for j in self._jobs.values() if j.job_type==job_type),key=lambda j:j.created_at,default=None)
    def cancel_job(self,job_id):
        with self._lock:
            self._load();job=self._jobs.get(job_id);return job.request_cancel() if job else False
    def cleanup_job(self,job_id):
        job=self.get_job(job_id)
        if not job or job.reserved:return False
        if job.temp_dir:
            path,root=Path(job.temp_dir).resolve(),Path(self.base_temp_root).resolve()
            if path.parent!=root or path.name!=job.job_id:raise RuntimeError('Invalid owned job cleanup path')
            if path.exists():shutil.rmtree(path)
        return True
    def list_jobs(self):
        with self._lock:
            self._load();result=[j.to_dict() for j in sorted(self._jobs.values(),key=lambda j:j.created_at,reverse=True)]
            if self._recovery_error:result.append({'job_id':None,'status':'recovery_required','message':self._recovery_error})
            return result

# Side-effect-free import. Storage initialization/reconciliation is lazy.
job_manager=JobManager()
