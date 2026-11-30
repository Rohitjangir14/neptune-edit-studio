"""Caption review/delivery endpoints; all project mutation stays in EditEngine."""
from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from typing import Literal

from .caption_quality import inspect_text, PROFILES
from .caption_delivery import caption_sidecar
from .media import resolve_canonical_media
from .actions import EditAction, EditPlan
from .engine import EditEngine
from .models import CanonicalTimeline
from .caption_editing import validate_bound_media
from .caption_operations import AlignedWord
from .caption_design import CaptionDesign, design_plan, MODES


class CaptionDesignRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: StrictInt = Field(ge=1)
    design: CaptionDesign
    emphasis: dict[str, StrictInt] = Field(default_factory=dict)
    preserve_manual_layout: bool = True
    save_brand: bool = True
    save_defaults: bool = True
    caption_ids: list[str] | None = None
    time_us: StrictInt = Field(default=0, ge=0)


class CaptionEditRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: StrictInt = Field(ge=1)
    operation: Literal['split', 'merge', 'revise', 'remove']
    target_ids: list[str] = Field(min_length=1, max_length=2)
    after_word: StrictInt | None = None
    words: list[AlignedWord] | None = Field(default=None, max_length=200)
    start_us: StrictInt | None = None
    end_us: StrictInt | None = None
    time_domain: Literal['source_media_time', 'output_timeline_time'] | None = None
    confirmed_against_audio: bool = False


class CaptionReadingRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: StrictInt = Field(ge=1)
    target_id: str = Field(min_length=1, max_length=1024)
    profile: str = Field(default='social_review', max_length=64)


class CaptionAnnotationRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: StrictInt = Field(ge=1)
    operation: Literal['annotate_speech','add_sound','edit_sound','clear_speech']
    profile: str = Field(default='social_review',max_length=64)
    target_id: str | None = None
    speaker: str | None = Field(default=None,max_length=80)
    language: str = Field(default='und',max_length=63)
    text: str | None = Field(default=None,min_length=1,max_length=160)
    start_us: StrictInt | None = Field(default=None,ge=0)
    end_us: StrictInt | None = Field(default=None,ge=0)
    confirmed_against_audio: bool = False


def create_caption_router(manager):
    router = APIRouter(prefix='/api/captions')

    def stale(state, revision):
        return state.get('revision', 1) != revision

    def conflict():
        return JSONResponse(status_code=409, content={'error': 'stale_revision'})

    @router.get('/design/options')
    def design_options():
        return {'version': 'caption-design-v1', 'modes': MODES,
                'fonts': ['inter', 'playfair', 'noto_devanagari'],
                'note': 'Hindi uses bundled Noto Devanagari. Safe areas are customer-reviewed, not platform certification.'}

    def proposed_design(request):
        from .adapters import timeline_to_legacy_state
        state = manager.get_state()
        if stale(state, request.expected_revision):
            raise ValueError('stale_revision')
        plan, skipped = design_plan(state, request.design.model_dump(mode='json'), emphasis=request.emphasis,
            preserve_manual_layout=request.preserve_manual_layout, save_brand=request.save_brand,
            save_defaults=request.save_defaults, caption_ids=request.caption_ids)
        report = EditEngine().dry_run(state, plan)
        if not report['valid']:
            raise ValueError(str(report['rejected_actions']))
        timeline = CanonicalTimeline.model_validate(report['timeline'])
        validate_bound_media(timeline, resolve_canonical_media)
        candidate = timeline_to_legacy_state(timeline, state)
        if stale(manager.get_state(), request.expected_revision):
            raise ValueError('stale_revision')
        return plan, skipped, candidate

    @router.post('/design/plan')
    def plan_design(request: CaptionDesignRequest):
        try:
            plan, skipped, candidate = proposed_design(request)
            return {'plan': plan.model_dump(mode='json'), 'skipped_ids': skipped, 'applied': False,
                    'text_review': inspect_text(candidate)}
        except (ValueError, KeyError, OSError) as exc:
            return JSONResponse(status_code=409 if str(exc) == 'stale_revision' else 400, content={'error': str(exc)})

    @router.post('/design/preview')
    def preview_design(request: CaptionDesignRequest):
        try:
            _, _, candidate = proposed_design(request)
            class CandidateManager:
                def get_state(self):
                    current = manager.get_state()
                    if stale(current, request.expected_revision):
                        return current
                    import copy
                    return copy.deepcopy(candidate)
            from .api import render_composition_preview
            return render_composition_preview(CandidateManager(), request.time_us, revision=request.expected_revision, include_captions=True)
        except (ValueError, KeyError, OSError) as exc:
            return JSONResponse(status_code=409 if str(exc) == 'stale_revision' else 400, content={'error': str(exc)})

    @router.post('/edit-plan')
    def edit_plan(request: CaptionEditRequest):
        state = manager.get_state()
        if stale(state, request.expected_revision):
            return conflict()
        if request.operation == 'remove':
            from .adapters import legacy_state_to_timeline
            try:
                timeline = legacy_state_to_timeline(state)
                if len(request.target_ids) != 1 or timeline.item(request.target_ids[0])[0].track_id != timeline.track('caption').track_id:
                    raise ValueError('Select one actual primary caption to remove.')
            except (ValueError, KeyError) as exc:
                return JSONResponse(status_code=400, content={'error': str(exc)})
            action_type, parameters = 'REMOVE_ITEM', {}
        elif request.operation == 'split':
            action_type, parameters = 'SPLIT_CAPTION', {'after_word': request.after_word}
        elif request.operation == 'merge':
            action_type, parameters = 'MERGE_CAPTIONS', {}
        else:
            action_type, parameters = 'REVISE_CAPTION_ALIGNMENT', {
                'words': [w.model_dump() for w in request.words] if request.words is not None else None,
                'start_us': request.start_us, 'end_us': request.end_us, 'time_domain': request.time_domain,
                'confirmed_against_audio': request.confirmed_against_audio}
        plan = EditPlan(expected_revision=request.expected_revision, origin='user',
                        summary=f'Reviewed manual caption {request.operation}', actions=[EditAction(
                            action_type=action_type, target_ids=request.target_ids, parameters=parameters,
                            origin='user', reason='Explicit customer caption structure/alignment edit')])
        try:
            result = EditEngine().dry_run(state, plan)
            if not result['valid']:
                return JSONResponse(status_code=400, content={'error': 'caption_edit_rejected', 'details': result})
            timeline = CanonicalTimeline.model_validate(result['timeline'])
            validate_bound_media(timeline, resolve_canonical_media)
            affected = set(request.target_ids)
            if request.operation == 'split':
                affected.add(f'{request.target_ids[0]}_split_{plan.actions[0].action_id}')
            changes = [i.model_dump(mode='json') for t in timeline.tracks if t.kind == 'caption'
                       for i in t.items if i.item_id in affected]
            from .adapters import timeline_to_legacy_state
            quality = inspect_text(timeline_to_legacy_state(timeline, state))
        except (ValueError, KeyError, OSError) as exc:
            return JSONResponse(status_code=400, content={'error': str(exc)})
        if stale(manager.get_state(), request.expected_revision):
            return conflict()
        return {'plan': plan.model_dump(mode='json'), 'captions_after': changes,
                'removed_ids': sorted(set(request.target_ids) - {i['item_id'] for i in changes}),
                'text_review': quality, 'applied': False}

    @router.post('/reading-plan')
    def reading_repair(request: CaptionReadingRequest):
        state = manager.get_state()
        if stale(state, request.expected_revision):
            return conflict()
        try:
            from .caption_reading import reading_plan
            result, candidate = reading_plan(state, request.target_id, request.profile)
            targets = {request.target_id} | {i['item_id'] for i in result['captions_before'] + result['captions_after']}
            validate_bound_media(candidate, resolve_canonical_media, targets)
        except (ValueError, KeyError, OSError) as exc:
            return JSONResponse(status_code=400, content={'error': str(exc)})
        current = manager.get_state()
        if (stale(current, request.expected_revision) or current.get('canonical_timeline') != state.get('canonical_timeline')
            or current.get('project_name') != state.get('project_name') or current.get('project_id') != state.get('project_id')):
            return conflict()
        return result

    @router.post('/annotation-plan')
    def annotation_plan(request: CaptionAnnotationRequest):
        from .adapters import legacy_state_to_timeline,timeline_to_legacy_state
        from .caption_annotations import capture_audio_proof,validate_media
        from .caption_presentation import presentation_cues,quantized_cues
        from .caption_design import CaptionDesign,geometry
        from .rendering import output_dimensions
        import uuid
        state=manager.get_state()
        if stale(state,request.expected_revision):return conflict()
        try:
            timeline=legacy_state_to_timeline(state)
            if request.operation=='add_sound':
                if request.target_id is not None or request.speaker is not None:raise ValueError('New sound events do not replace speech or assign a speaker.')
                identity='sound_'+uuid.uuid4().hex[:16]
                action_type='ADD_SOUND_EVENT';targets=[]
                parameters={'item_id':identity}
            else:
                if not request.target_id:raise ValueError('Select an actual caption identity.')
                identity=request.target_id;targets=[identity];parameters={}
                action_type='UPDATE_SOUND_EVENT' if request.operation=='edit_sound' else 'UPDATE_CAPTION_ACCESSIBILITY'
            if request.operation=='clear_speech':
                if any(v is not None for v in (request.speaker,request.text,request.start_us,request.end_us)):
                    raise ValueError('Clearing an annotation does not edit speech or timing.')
                parameters={'clear':True}
            else:
                if not request.confirmed_against_audio:raise ValueError('Confirm this label and interval against the current mix.')
                parameters.update(language=request.language,confirmed_against_audio=True,
                                  audio_proof=capture_audio_proof(timeline,resolve_canonical_media).model_dump(mode='json'))
                if request.operation=='annotate_speech':
                    if any(v is not None for v in (request.text,request.start_us,request.end_us)):
                        raise ValueError('A speaker/language annotation does not change spoken words or timing.')
                    parameters['speaker']=request.speaker
                else:
                    if request.speaker is not None or request.text is None or request.start_us is None or request.end_us is None:
                        raise ValueError('Supply the sound label and both explicit output times.')
                    parameters.update(text=request.text,start_us=request.start_us,end_us=request.end_us)
            plan=EditPlan(expected_revision=request.expected_revision,origin='user',summary='Review manual speaker/language/sound annotation',
                actions=[EditAction(action_type=action_type,target_ids=targets,parameters=parameters,origin='user',reason='Customer-reviewed current audio; no automatic identification')])
            report=EditEngine().dry_run(state,plan)
            if not report['valid']:raise ValueError(str(report['rejected_actions']))
            after=CanonicalTimeline.model_validate(report['timeline'])
            validate_bound_media(after,resolve_canonical_media,[identity])
            validate_media(after,resolve_canonical_media,{identity})
            width,height=output_dimensions(after,state);presentation=[];related={identity}
            for cue in presentation_cues(after,allow_stale=True):
                if cue.base.item_id==identity or any(e.item_id==identity for e in cue.events):
                    related.add(cue.base.item_id)
                    geometry(cue.display,CaptionDesign.model_validate(cue.base.style['caption_design_v1']),width,height,
                             force_devanagari=cue.force_devanagari)
            needed=set() if request.operation=='clear_speech' else {identity}
            presentation=[{'start_us':start*1000,'end_us':end*1000,'text':cue.display.text,
                'style_owner_id':cue.base.item_id,'sound_ids':[e.item_id for e in cue.events]}
                for cue,start,end in quantized_cues(after,lambda us:(us+500)//1000,clock_name='millisecond event',
                    allow_stale=True,required_ids=needed)]
            quality=inspect_text(timeline_to_legacy_state(after,state),request.profile)
            if stale(manager.get_state(),request.expected_revision):return conflict()
            return {'plan':plan.model_dump(mode='json'),'applied':False,'presentation':presentation,'target_id':identity,'related_ids':sorted(related),
                    'text_review':quality,'presentation_clock':'sidecar_milliseconds',
                    'note':'Manual assertions only. Other stale annotations must be reviewed before full native preview/export.'}
        except (ValueError,KeyError,OSError) as exc:
            return JSONResponse(status_code=400,content={'error':str(exc)})

    @router.get('/profiles')
    def profiles():
        return {'profiles': PROFILES}

    @router.get('/review')
    def review(revision: int, profile: str = 'social_review'):
        state = manager.get_state()
        if stale(state, revision):
            return conflict()
        try:
            result = inspect_text(state, profile)
        except (ValueError, KeyError, OSError) as exc:
            return JSONResponse(status_code=400, content={'error': str(exc)})
        if stale(manager.get_state(), revision):
            return conflict()
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @router.get('/delivery-manifest')
    def delivery_manifest(revision: int,track_id: str | None=None,profile: str='social_review'):
        from .caption_delivery import caption_delivery_manifest
        import json
        state=manager.get_state()
        if stale(state,revision):return conflict()
        try:result=caption_delivery_manifest(state,track_id=track_id,resolve=resolve_canonical_media,profile=profile)
        except (ValueError,KeyError,OSError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
        if stale(manager.get_state(),revision):return conflict()
        return Response(json.dumps(result,ensure_ascii=False,indent=2)+'\n',media_type='application/json',headers={
            'Cache-Control':'no-store','X-Neptune-Revision':str(revision),
            'Content-Disposition':'attachment; filename="neptune-captions-manifest.json"'})

    @router.get('/download/{fmt}')
    def download(fmt: str, revision: int, track_id: str | None = None):
        state = manager.get_state()
        if stale(state, revision):
            return conflict()
        try:
            text = caption_sidecar(state, fmt, track_id=track_id, resolve=resolve_canonical_media)
        except (ValueError, KeyError, OSError) as exc:
            return JSONResponse(status_code=400, content={'error': str(exc)})
        if stale(manager.get_state(), revision):
            return conflict()
        return Response(text, media_type='text/vtt' if fmt == 'vtt' else 'application/x-subrip',
                        headers={'Cache-Control': 'no-store', 'X-Neptune-Revision': str(revision),
                                 'Content-Disposition': f'attachment; filename="neptune-captions.{fmt}"'})

    from .caption_sequence_review_api import create_sequence_review_router
    router.include_router(create_sequence_review_router(manager))
    return router
