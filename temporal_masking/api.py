"""Bounded read-only perception jobs and explicit canonical plan proposals."""
import time,threading
from fastapi import APIRouter,HTTPException
from fastapi.responses import FileResponse
from pydantic import Field
from .contracts import Contract,Request
from .store import Store,EvidenceReader
from .planning import Review,plan
from editing_core.adapters import legacy_state_to_timeline
from editing_core.provenance import content_sha256
from performance_pipeline.runtime import shared_runtime
from owned_process import process_scope,ProcessCleanupError
from .jobs import for_store,QueueBusy

class Submit(Contract):
    expected_revision:int=Field(ge=1)
    request:Request

def create_router(manager,*,store=None,runtime=None):
    router=APIRouter(prefix='/api/masking');holder=[store];run=[runtime];started=[False];attached=[None];attachment_lock=threading.Lock()
    def storage():
        with attachment_lock:
            if holder[0] is None:holder[0]=Store()
            return holder[0]
    def services():
        st=storage()
        with attachment_lock:
            if run[0] is None:run[0]=shared_runtime()
            return st,run[0]
    def lifecycle():
        try:
            service=for_store(storage())
            with attachment_lock:
                if started[0] and attached[0] is None:service.acquire();attached[0]=service
            return service
        except (RuntimeError,OSError) as exc:raise HTTPException(503,'Mask job store requires recovery: '+str(exc))
    @router.on_event('startup')
    def start():
        with attachment_lock:started[0]=True
    @router.on_event('shutdown')
    def stop():
        with attachment_lock:
            started[0]=False;service=attached[0];attached[0]=None
        if service is not None:service.release()
    def current(job_id):
        try:job=lifecycle().get(job_id)
        except (RuntimeError,OSError) as exc:raise HTTPException(503,'Mask job store requires recovery: '+str(exc))
        if job is None:raise HTTPException(404,'Unknown mask job')
        stale=job.project_revision!=manager.get_state()['revision']
        if stale:
            try:job.request_cancel()
            except OSError:pass  # Status exposes the retained recovery reservation.
        return job,stale
    @router.get('/capabilities')
    def capabilities():
        return {'evidence':'source-bound PTS, prompts, occupancy, alpha, identity and quality components','providers':['sam2.1-tiny','efficienttam-tiny-512'],'refinement':['none','vitmatte-small'],'automatic_semantic_detection':False,'commercial_default':'SAM2/EfficientTAM Apache-2.0; optional ViTMatte Apache-2.0 weights','device_policy':'Explicit CPU/CUDA; no silently downgraded mask. CUDA requires optional runtime.','max_objects':4,'max_frames':1200,'creative_policy':'No effect chosen by detection. Reviewed proposals apply through existing EditEngine.'}
    @router.post('/analyze')
    def analyze(payload:Submit):
        state=manager.get_state()
        if payload.expected_revision!=state['revision']:raise HTTPException(409,'Stale mask request revision')
        st,rt=services();tl=legacy_state_to_timeline(state);asset=tl.media.get(payload.request.source_media_id)
        if asset is None:raise HTTPException(400,'Unregistered mask source')
        try:source=rt.resolve(asset.resolver_uri)
        except (ValueError,OSError) as exc:raise HTTPException(400,str(exc))
        if content_sha256(source)!=payload.request.source_sha256:raise HTTPException(409,'Mask source content changed')
        service=lifecycle()
        try:job=service.reserve(payload.expected_revision,source,payload.request.source_sha256,payload.request.model_dump(mode='json'))
        except QueueBusy as exc:raise HTTPException(429,str(exc))
        except (RuntimeError,OSError) as exc:raise HTTPException(503,'Mask job store requires recovery: '+str(exc))
        def guarded_publish(publish):
            # PM uses a non-reentrant lock; read its state under that same lock
            # instead of calling get_state recursively. No state mutation here.
            with manager.lock:
                with job._lock:
                    if job.is_cancelled() or manager.current_state['revision']!=job.project_revision:raise RuntimeError('Stale/cancelled mask publication')
                    publish()
        def work():
            if not job.begin_worker():return
            start=time.perf_counter()
            try:
                with process_scope(job.is_cancelled):
                    result=st.generate(source,payload.request,cancel=job.is_cancelled,current_revision=lambda:manager.get_state()['revision'],expected_revision=job.project_revision,publication_guard=guarded_publish)
                with manager.lock:
                    if manager.current_state['revision']!=job.project_revision:raise RuntimeError('Stale mask result')
                    job.complete_with(lambda:job.metadata.update(result=result))
            except ProcessCleanupError:raise
            except BaseException as exc:
                job.set_failed(exc);raise
            finally:
                with job._lock:job.metadata['wall_seconds']=time.perf_counter()-start
        # Reuse the accepted analysis pool; one Store model process at a time.
        try:service.launch(job,rt.background,work)
        except (RuntimeError,OSError) as exc:raise HTTPException(503,{'job_id':job.job_id,'message':str(exc)})
        return {'job_id':job.job_id,'phase':service.public(job)['phase'],'revision':job.project_revision}
    @router.get('/jobs/{job_id}')
    def status(job_id:str):
        job,stale=current(job_id)
        return {**lifecycle().public(job),'stale':stale}
    @router.post('/jobs/{job_id}/cancel')
    def cancel(job_id:str):
        try:job=lifecycle().get(job_id)
        except (RuntimeError,OSError) as exc:raise HTTPException(503,str(exc))
        if job is None:raise HTTPException(404,'Unknown mask job')
        try:job.request_cancel()
        except OSError as exc:raise HTTPException(503,lifecycle().public(job)) from exc
        state=lifecycle().public(job)
        return {'cancelled':state['phase']=='cancelled','cancel_requested':state['cancel_requested'],'phase':state['phase']}
    def evidence(job_id):
        job,stale=current(job_id);state=lifecycle().public(job)
        if stale or state['phase']!='completed':raise HTTPException(409,'Mask evidence is stale or not ready')
        if content_sha256(job.source_file)!=job.metadata['source_sha256']:raise HTTPException(409,'Source changed')
        try:return EvidenceReader(state['result']['path']).validate()
        except (ValueError,OSError) as exc:raise HTTPException(409,str(exc))
    @router.get('/jobs/{job_id}/evidence')
    def get_evidence(job_id:str):return evidence(job_id).evidence.model_dump(mode='json')
    @router.get('/jobs/{job_id}/files/{filename}')
    def file(job_id:str,filename:str):
        reader=evidence(job_id);names={p.name for p,d in reader.files()}
        if filename not in names:raise HTTPException(404,'File is not part of mask evidence')
        return FileResponse(reader.path.parent/filename,headers={'Cache-Control':'no-store'})
    @router.post('/jobs/{job_id}/plan')
    def proposal(job_id:str,review:Review):
        reader=evidence(job_id);st,rt=services();state=manager.get_state()
        try:
            relative=reader.path.relative_to(st.repo).as_posix()
            return plan(state,relative,review,rt.resolve)
        except (ValueError,RuntimeError,OSError,StopIteration) as exc:raise HTTPException(400,str(exc))
    return router
