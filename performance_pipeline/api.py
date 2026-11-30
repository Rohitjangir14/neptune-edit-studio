"""Revision-bound execution API; plans still apply only through EditEngine."""
from pathlib import Path
from fastapi import APIRouter,HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel,Field
from .runtime import Runtime,shared_runtime

class Request(BaseModel):
    expected_revision:int
    max_side:int=Field(default=640,ge=240,le=1080)
    final:bool=False

def create_performance_router(manager,runtime=None):
    router=APIRouter();holder=[runtime]
    def service():
        if holder[0] is None:holder[0]=shared_runtime()
        return holder[0]
    @router.post('/api/performance/preview')
    def preview(payload:Request):
        state=manager.get_state()
        if payload.expected_revision!=state['revision']:raise HTTPException(409,'Stale project revision')
        try:return service().submit(state,lambda:manager.get_state()['revision'],max_side=payload.max_side,final=payload.final)
        except (ValueError,RuntimeError,FileNotFoundError) as exc:raise HTTPException(400,str(exc))
    from .native_playback import PlaybackRequest
    @router.post('/api/performance/playback')
    def playback(payload:PlaybackRequest):
        from .native_playback import submit
        state=manager.get_state()
        if payload.expected_revision!=state['revision']:raise HTTPException(409,'Stale project revision')
        try:return submit(manager,service(),state,payload)
        except (ValueError,RuntimeError,FileNotFoundError) as exc:raise HTTPException(400,str(exc))
    @router.get('/api/performance/jobs/{job_id}')
    def status(job_id:str):
        try:
            result=service().status(job_id)
            if result['revision']!=manager.get_state()['revision']:
                service().cancel(job_id);result=service().status(job_id);result['stale']=True
            return result
        except KeyError:raise HTTPException(404,'Unknown performance job')
    @router.post('/api/performance/jobs/{job_id}/cancel')
    def cancel(job_id:str):
        try:return {'cancelled':service().cancel(job_id)}
        except KeyError:raise HTTPException(404,'Unknown performance job')
    @router.get('/api/performance/jobs/{job_id}/files/{kind}')
    def file(job_id:str,kind:str):
        result=status(job_id)
        if result.get('stale'):raise HTTPException(409,'Stale project revision')
        if kind not in result['files']:raise HTTPException(404,'Artifact not ready')
        try:
            s=service().artifact_snapshot(job_id)
            valid=service().valid_media(s)
        except (OSError,ValueError,KeyError):raise HTTPException(409,'Review source receipt or media is unavailable')
        if not valid:raise HTTPException(409,'Source bytes changed')
        path=service().root/'jobs'/job_id/result['files'][kind]
        expected=result.get('metrics',{}).get('video_sha256') if kind=='video' else None
        if expected:
            from editing_core.provenance import content_sha256
            try:
                if content_sha256(path)!=expected:raise HTTPException(409,'Review video bytes changed')
            except OSError:raise HTTPException(409,'Review video is unavailable')
        return FileResponse(path,headers={'Cache-Control':'no-store'})
    return router
