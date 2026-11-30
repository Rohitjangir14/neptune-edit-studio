"""Read-only delivery review and explicit same-revision package export."""
from fastapi import APIRouter,BackgroundTasks
from fastapi.responses import JSONResponse
from pydantic import BaseModel,ConfigDict,Field,StrictInt,StrictBool
from .caption_package import prepare_delivery,assert_current,DeliveryConflict


class DeliveryRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_revision: StrictInt=Field(ge=1)
    track_id: str | None=Field(default=None,max_length=240)
    profile: str=Field(default='social_review',max_length=64)


class DeliveryExport(DeliveryRequest):
    reviewed_plan_sha256: str=Field(pattern=r'^[a-f0-9]{64}$')
    accept_findings: StrictBool=False


def create_caption_package_router(manager,runtime_factory,jobs,worker):
    router=APIRouter(prefix='/api/captions/delivery')
    def prepared(request):
        state=manager.get_state()
        if state['revision']!=request.expected_revision:raise DeliveryConflict('Project changed; review caption delivery again')
        runtime=runtime_factory();result=prepare_delivery(state,runtime,track_id=request.track_id,profile=request.profile)
        assert_current(result,manager,runtime);return result

    @router.post('/plan')
    def plan(request:DeliveryRequest):
        try:return {'applied':False,'review':prepared(request)['review']}
        except (ValueError,KeyError,OSError) as exc:
            return JSONResponse(status_code=409 if isinstance(exc,DeliveryConflict) else 400,content={'error':str(exc)})

    @router.post('/export')
    def export(request:DeliveryExport,background_tasks:BackgroundTasks):
        try:
            result=prepared(request)
            if request.reviewed_plan_sha256!=result['review']['review_sha256']:
                raise DeliveryConflict('Caption/source/profile review changed; review again before export')
            if result['review']['findings'] and not request.accept_findings:
                raise ValueError('Explicitly review the listed profile findings before exporting this package')
            job=jobs.create_job('caption_delivery',project_revision=request.expected_revision,
                source_file=result['snapshot']['state'].get('video',{}).get('source_file'),
                metadata={'caption_delivery':{'version':'neptune-caption-package-v1',
                    'mode':result['review']['mode'],'reviewed_plan_sha256':request.reviewed_plan_sha256,
                    'profile':request.profile,'track_id':result['review']['track_id'],
                    'accept_findings':request.accept_findings}})
            background_tasks.add_task(worker,job.job_id,result,request.accept_findings)
            return {'status':'started','job_id':job.job_id,'job':job.to_dict()}
        except (ValueError,KeyError,OSError,RuntimeError) as exc:
            return JSONResponse(status_code=409 if isinstance(exc,(DeliveryConflict,RuntimeError)) else 400,content={'error':str(exc)})
    return router
