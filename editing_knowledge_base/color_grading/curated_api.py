"""Revision-checked Auto Color plan/apply plus small curated-library API."""
import copy
from pathlib import Path
from collections import OrderedDict
import uuid
import base64
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from core_contracts import ColorGradeProfile, ColorFinishing
from .curated_director import PresetDirector, profile_from_config
from .preset_library import PresetLibrary, resolve_selection


class PlanRequest(BaseModel):
    expected_revision: int
    intent: str = Field(default='',max_length=200)
    replace_manual: bool = False
    genres: list[str] = Field(default_factory=list,max_length=8)
    moods: list[str] = Field(default_factory=list,max_length=8)
    subjects: list[str] = Field(default_factory=list,max_length=8)


class ApplyRequest(BaseModel):
    token: str
    expected_revision: int


class ManualRequest(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    expected_revision: int
    enabled: bool
    preset_id: str | None
    intensity: float = Field(ge=0,le=1)
    exposure_ev: float = Field(default=0,ge=-5,le=5)
    temperature: float = Field(default=0,ge=-100,le=100)
    tint: float = Field(default=0,ge=-100,le=100)
    contrast: float = Field(default=1,ge=.1,le=3)
    saturation: float = Field(default=1,ge=0,le=3)
    vibrance: float = Field(default=0,ge=-1,le=1)
    highlights: float = Field(default=0,ge=-1,le=1)
    shadows: float = Field(default=0,ge=-1,le=1)
    blacks: float = Field(default=0,ge=-1,le=1)
    three_way: dict = Field(default_factory=dict)
    finishing: ColorFinishing | None = None


def create_curated_color_router(project_manager, resolve_video_path, library=None):
    router=APIRouter(prefix='/api/curated-color',tags=['Curated Color'])
    director=PresetDirector(library or PresetLibrary())
    from editing_knowledge_base.self_edit_orchestrator import SelfEditOrchestrator
    orchestrator=SelfEditOrchestrator()
    plans=OrderedDict()

    def state_at(revision):
        state=project_manager.get_state()
        if state.get('revision')!=revision:
            raise HTTPException(409,'Stale project revision; reload and try again')
        if state.get('color_grading',{}).get('locked'):
            raise HTTPException(409,'Color grade is locked')
        return state

    def source_path(state):
        path=resolve_video_path(state.get('video',{}).get('source_file',''))
        if not path or not Path(path).is_file(): raise HTTPException(404,'Source media missing')
        return path

    def persist(state,revision,description):
        from project_manager import StaleRevisionError
        try:
            project_manager.update_state(state,description,expected_revision=revision)
        except StaleRevisionError as exc:
            raise HTTPException(409,str(exc)) from exc
        return project_manager.get_state()

    @router.get('/presets')
    def presets(include_reference:bool=False):
        try:
            return dict(version=director.library.version,presets=[m.model_dump()|{'sha256':l.sha256}
                        for m,l in director.library.discover(False,roles=None if include_reference else ('production_curated',))])
        except (ValueError,OSError) as exc: raise HTTPException(422,str(exc)) from exc

    @router.get('/presets/{preset_id}')
    def inspect(preset_id:str):
        try:
            meta,lut=director.library.inspect(preset_id)
            return meta.model_dump()|dict(sha256=lut.sha256,size=lut.size)
        except (ValueError,OSError) as exc: raise HTTPException(422,str(exc)) from exc

    @router.get('/presets/{preset_id}/preview')
    def preset_preview(preset_id:str):
        try:
            meta,_=director.library.inspect(preset_id)
            if not meta.preview_file: raise ValueError('Preset has no generated preview')
            return FileResponse(director.library._folder(preset_id)/meta.preview_file,
                                media_type='image/png',headers={'Cache-Control':'public, max-age=3600'})
        except (ValueError,OSError) as exc: raise HTTPException(422,str(exc)) from exc

    @router.get('/distinctness')
    def distinctness():
        try: return director.library.distinctness_report()
        except (ValueError,OSError) as exc: raise HTTPException(422,str(exc)) from exc

    @router.get('/quality')
    def quality():
        try: return director.library.production_quality_report()
        except (ValueError,OSError) as exc: raise HTTPException(422,str(exc)) from exc

    @router.put('/presets/{preset_id}/enabled')
    def enabled(preset_id:str,payload:dict):
        if type(payload.get('enabled')) is not bool: raise HTTPException(422,'enabled must be boolean')
        try:
            director.library.set_enabled(preset_id,payload['enabled'])
            return inspect(preset_id)
        except (ValueError,OSError) as exc: raise HTTPException(422,str(exc)) from exc

    @router.post('/import')
    def import_preset(payload:dict):
        # Upload bytes, not arbitrary server filesystem paths. No network downloads.
        try:
            encoded=payload['cube_base64']
            if len(encoded)>90_000_000: raise ValueError('LUT upload too large')
            data=base64.b64decode(encoded,validate=True)
            return director.library.import_preset(data,payload['metadata']).model_dump()
        except (KeyError,ValueError,OSError) as exc: raise HTTPException(422,str(exc)) from exc

    @router.post('/plan')
    def plan(payload:PlanRequest):
        state=state_at(payload.expected_revision)
        input_state=copy.deepcopy(state)
        if payload.replace_manual:
            input_state['color_grading']={}
        try:
            structured=' '.join([payload.intent,*payload.genres,*payload.moods,*payload.subjects]).strip()
            result=orchestrator.plan_color(source_path=source_path(state),project_state=input_state,
                                           intent=structured,director=director)
        except (ValueError,OSError) as exc: raise HTTPException(422,str(exc)) from exc
        if result['status']=='planned':
            token=uuid.uuid4().hex
            plans[token]=copy.deepcopy(result)
            if len(plans)>16: plans.popitem(last=False)
            result['token']=token
        return result

    @router.post('/calibrate-v2')
    def calibrate_v2(payload:PlanRequest):
        """Read-only visual strength search; returns no apply token by design."""
        state=state_at(payload.expected_revision)
        try: return director.calibrate_v2(source_path(state),state,payload.intent)
        except (ValueError,OSError) as exc: raise HTTPException(422,str(exc)) from exc

    @router.post('/apply')
    def apply(payload:ApplyRequest):
        state=state_at(payload.expected_revision)
        result=plans.get(payload.token)
        if not result or result['project_revision']!=payload.expected_revision:
            raise HTTPException(409,'Plan expired or belongs to another revision')
        identity=result['media_identity']
        path=Path(source_path(state)).resolve(); stat=path.stat()
        if identity!=dict(path=str(path),size=stat.st_size,mtime_ns=stat.st_mtime_ns) or result['library_version']!=director.library.version:
            raise HTTPException(409,'Media or preset library changed; analyze again')
        state['color_grading']=copy.deepcopy(result['color_grading'])
        saved=persist(state,payload.expected_revision,'Auto Color: curated preset decision')
        plans.pop(payload.token,None)
        return saved

    @router.put('/manual')
    def manual(payload:ManualRequest):
        state=state_at(payload.expected_revision)
        config=copy.deepcopy(state.get('color_grading',{}))
        if 'curated' not in config:
            raise HTTPException(409,'Analyze and apply Auto Color once before adjusting its controls')
        profile=profile_from_config(config)
        choice=dict(preset_id=payload.preset_id,sha256=None,intensity=payload.intensity if payload.preset_id else 0.)
        try:
            if payload.preset_id:
                meta,lut=director.library.inspect(payload.preset_id)
                if not meta.enabled: raise ValueError('Preset is disabled for new selections')
                choice['sha256']=lut.sha256
            resolve_selection(choice,profile.output_profile,director.library)
            tech=profile.technical_correction.model_dump()
            tech.update(exposure_ev=payload.exposure_ev,temperature=payload.temperature,tint=payload.tint,
                        contrast=payload.contrast,saturation=payload.saturation,vibrance=payload.vibrance,
                        highlights=payload.highlights,shadows=payload.shadows,blacks=payload.blacks)
            wheel_defaults={'shadows':{},'midtones':{},'highlights':{}}
            wheel_defaults.update(payload.three_way)
            profile=ColorGradeProfile.model_validate(profile.model_dump()|{
                'technical_correction':tech,'curated_lut':choice,'three_way':wheel_defaults,
                'finishing':payload.finishing or profile.finishing})
        except (ValueError,OSError) as exc: raise HTTPException(422,str(exc)) from exc
        config.update(enabled=payload.enabled,manual_overrides=['preset','intensity','technical_correction','three_way','finishing','enabled'])
        config['curated'].update(owner='manual',selection=choice,grade_profile=profile.model_dump(mode='json'))
        state['color_grading']=config
        return persist(state,payload.expected_revision,'Manual curated color adjustment')

    return router
