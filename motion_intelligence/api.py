from fastapi import APIRouter
from fastapi.responses import JSONResponse, FileResponse
from .semantic_inspection import InspectionStore
from .semantic_schema import SemanticResponse
from .semantic_decisions import semantic_plan
from pydantic import BaseModel,ConfigDict,Field
from .director import MotionDirector
from .action_director import action_packet, plan_actions, ObservationBundle

class ActionRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    expected_revision:int=Field(ge=1)
    observations:ObservationBundle

class MotionRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_revision:int=Field(ge=1)
    intent:str=Field(default='',max_length=2000)
    trend_context:dict|None=None

class InspectionRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_revision:int=Field(ge=1)
    max_jobs:int=Field(default=3,ge=1,le=8)
    provider_id:str=Field(default='attached_agent',pattern=r'^[A-Za-z0-9_-]{1,100}$')
    dense:bool=False
    exclude_packet_ids:list[str]=Field(default_factory=list,max_length=1000)

class InspectionSubmission(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_revision:int=Field(ge=1)
    response:SemanticResponse

class InspectionPlanRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_revision:int=Field(ge=1)
    packet_ids:list[str]=Field(min_length=1,max_length=8)

def create_motion_router(manager,inspection_store=None):
    router=APIRouter(prefix='/api/motion-intelligence')
    @router.post('/plan')
    def plan(request:MotionRequest):
        state=manager.get_state()
        if state['revision']!=request.expected_revision:
            return JSONResponse(status_code=409,content={'error':'stale_revision'})
        try:return MotionDirector().plan(state,intent=request.intent,trend_context=request.trend_context)
        except (ValueError,RuntimeError,FileNotFoundError) as exc:
            return JSONResponse(status_code=400,content={'error':str(exc)})
    @router.post('/action-packet')
    def packet(request:MotionRequest):
        state=manager.get_state()
        if state['revision']!=request.expected_revision:return JSONResponse(status_code=409,content={'error':'stale_revision'})
        return action_packet(state)
    @router.post('/action-plan')
    def action_plan(request:ActionRequest):
        state=manager.get_state()
        if state['revision']!=request.expected_revision:return JSONResponse(status_code=409,content={'error':'stale_revision'})
        try:return plan_actions(state,request.observations.model_dump())
        except (ValueError,RuntimeError,FileNotFoundError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
    store=inspection_store or InspectionStore()
    def revision(request):
        state=manager.get_state()
        if state['revision']!=request.expected_revision:raise ValueError('stale_revision')
        return state
    def failure(exc):
        return JSONResponse(status_code=409 if str(exc)=='stale_revision' else 400,content={'error':str(exc)})
    @router.post('/deep-inspection/prepare')
    def prepare(request:InspectionRequest):
        try:return store.prepare(revision(request),**request.model_dump(exclude={'expected_revision'}))
        except (ValueError,RuntimeError,OSError) as exc:return failure(exc)
    @router.get('/deep-inspection/packets/{packet_id}')
    def get_packet(packet_id:str):
        try:
            packet=store.packet(packet_id);store.require_current(manager.get_state(),packet)
            return {'packet':packet,'receipt':store.response(packet_id)}
        except (ValueError,RuntimeError,OSError) as exc:return failure(exc)
    @router.get('/deep-inspection/packets/{packet_id}/frames/{frame_id}')
    def get_frame(packet_id:str,frame_id:str):
        try:
            store.require_current(manager.get_state(),store.packet(packet_id))
            return FileResponse(store.image(packet_id,frame_id),media_type='image/jpeg')
        except (ValueError,RuntimeError,OSError) as exc:return failure(exc)
    @router.post('/deep-inspection/observations')
    def observations(request:InspectionSubmission):
        try:
            store.require_current(revision(request),store.packet(request.response.packet_id))
            return store.submit(request.response)
        except (ValueError,RuntimeError,OSError) as exc:return failure(exc)
    @router.post('/deep-inspection/plan')
    def deep_plan(request:InspectionPlanRequest):
        try:return semantic_plan(revision(request),store,request.packet_ids)
        except (ValueError,RuntimeError,OSError) as exc:return failure(exc)
    return router
