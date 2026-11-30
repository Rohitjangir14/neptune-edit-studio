from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ConfigDict
from typing import Literal
from editing_core.actions import EditPlan
from editing_core.audio_models import AudioRights
from editing_core.engine import EditEngine, PlanApplyError, PlanConflictError
from .director import AudioDirector


class AudioPlanRequest(BaseModel):
    model_config=ConfigDict(extra="forbid",allow_inf_nan=False)
    expected_revision:int=Field(ge=1)
    music_uri:str
    rights:AudioRights
    energy:float|None=Field(default=None,ge=0,le=1)
    usage:str="production"
    align_cuts:bool=True
    trend_context:dict|None=None
    source_audio_policy:Literal["preserve","music_only"]="preserve"


class MusicSelectionRequest(BaseModel):
    model_config=ConfigDict(extra="forbid",allow_inf_nan=False)
    expected_revision:int=Field(ge=1)
    intent:str=Field(default="",max_length=2000)
    energy:float|None=Field(default=None,ge=0,le=1)
    usage:str="production"
    platform:str="unspecified"
    region:str="unspecified"
    action:str="choose"
    count:int=Field(default=3,ge=1,le=3)


def create_audio_router(manager):
    router=APIRouter(prefix="/api/audio-intelligence")

    @router.post("/select")
    def select(request:MusicSelectionRequest):
        from .selection import MusicSelector
        state=manager.get_state()
        if request.expected_revision!=state["revision"]:
            return JSONResponse(status_code=409,content={"error":"stale_revision"})
        try:
            return MusicSelector().select(state,**request.model_dump(exclude={"expected_revision"}))
        except (ValueError,RuntimeError,FileNotFoundError) as exc:
            return JSONResponse(status_code=400,content={"error":str(exc)})

    @router.get("/discovery")
    def discovery():
        import json
        from pathlib import Path
        path=Path("data/music_selection/trends.json")
        return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {"observations":[]}

    @router.post("/plan")
    def plan(request:AudioPlanRequest):
        state=manager.get_state()
        if request.expected_revision!=state["revision"]:
            return JSONResponse(status_code=409,content={"error":"stale_revision"})
        if request.usage not in ("production","internal_development"):
            return JSONResponse(status_code=400,content={"error":"invalid_usage"})
        try:
            return AudioDirector().plan(state,request.music_uri,request.rights.model_dump(),energy=request.energy,
                usage=request.usage,align_cuts=request.align_cuts,trend_context=request.trend_context,
                source_audio_policy=request.source_audio_policy)
        except (ValueError,RuntimeError,FileNotFoundError) as exc:
            return JSONResponse(status_code=400,content={"error":str(exc)})

    @router.post("/apply")
    def apply(payload:dict):
        try:
            plan=EditPlan.model_validate(payload.get("plan",payload))
            if not plan.actions: raise ValueError("No audio decisions to apply")
            return EditEngine().apply_plan(manager,plan,"Music / Audio Intelligence V1")
        except PlanConflictError as exc:
            return JSONResponse(status_code=409,content={"error":str(exc)})
        except (ValueError,PlanApplyError) as exc:
            return JSONResponse(status_code=400,content={"error":str(exc)})

    @router.get("/assets")
    def assets():
        from pathlib import Path
        return {"music":[p.as_posix() for p in Path("background music").glob("*") if p.suffix.lower() in (".wav",".mp3",".m4a",".flac")],
                "rights_notice":"Rights must be declared for each supplied track; catalog presence does not establish clearance."}
    return router
