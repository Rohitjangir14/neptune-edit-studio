from fastapi import APIRouter
from fastapi.responses import JSONResponse,FileResponse
from pydantic import Field,StrictBool,StrictInt,model_validator
from typing import Literal
from .contracts import Strict,Typography
from .director import Review,Region,plan
from .evidence import EvidenceStore
from .art_direction import prepare_exploration,load_exploration,exploration_path
from .caption_templates import CaptionTemplateRequest
class Prepare(Strict):
    expected_revision:int=Field(ge=1)
    intervals:list[tuple[int,int]]=Field(min_length=1,max_length=8)
    brief:str=Field(min_length=1,max_length=3000)
    language:str='en'
    approved_copy:list[str]=Field(default_factory=list,max_length=30)
    native_text:StrictBool=False
    protected_regions:list[Region]=Field(default_factory=list,max_length=100)
    @model_validator(mode='after')
    def native_regions(self):
        if self.protected_regions and not self.native_text:raise ValueError('Protected context requires native text evidence')
        return self
class Submit(Strict):
    expected_revision:int=Field(ge=1)
    review:Review

class BrandRequest(Strict):
    expected_revision:StrictInt=Field(ge=1)
    brand_name:str=Field(min_length=1,max_length=120)
    expected_brand_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')
    target_ids:list[str]=Field(min_length=1,max_length=20)
    font_role:Literal['display','caption']='display'
    ink:Literal['foreground','accent']='foreground'
    paragraphs:Literal['preserve_custom','use_brand']='preserve_custom'
    supports:Literal['preserve_custom','use_brand']='preserve_custom'
    time_us:StrictInt=Field(default=0,ge=0)

class DeliveryPublish(Submit):
    intent:dict
    brief_id:str|None=Field(default=None,pattern=r'^[a-f0-9]{64}$')

from .brief import CreativeBrief,MotionPreference
class DeliveryBrief(Strict):
    expected_revision:StrictInt=Field(ge=1)
    job_id:str=Field(pattern=r'^[a-f0-9]{64}$')
    brief:CreativeBrief
    use_saved_taste:StrictBool=True
    motion_preference:MotionPreference|None=None

class MotionProposal(Strict):
    expected_revision:StrictInt=Field(ge=1)
    expected_library_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')
    rule_id:str=Field(min_length=1,max_length=50)
    duration_us:StrictInt=Field(gt=0,le=120000000)
    design:Typography
    replace_existing_motion:StrictBool=False
    reduced_motion:StrictBool=False
    preserve_static_support:StrictBool=False

class DeliveryChoice(Strict):
    expected_revision:StrictInt=Field(ge=1)
    job_id:str=Field(pattern=r'^[a-f0-9]{64}$')
    delivery_id:str=Field(pattern=r'^[a-f0-9]{64}$')
    alternative_id:str=Field(min_length=1,max_length=80)
    replacement_text:str|None=Field(default=None,max_length=400)
    copy_confirmed:StrictBool=False
    time_us:StrictInt=Field(default=0,ge=0)

class DeliveryApply(DeliveryChoice):
    expected_plan_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')

class DeliveryMotion(DeliveryChoice):
    start_us:StrictInt|None=Field(default=None,ge=0)
    end_us:StrictInt|None=Field(default=None,ge=0)

class TemplateProposal(Strict):
    expected_revision:StrictInt=Field(ge=1)
    expected_library_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')
    template_id:str=Field(pattern=r'^[a-z][a-z0-9_]{2,63}$')
    target_id:str=Field(min_length=1,max_length=160)
    replace_style:StrictBool=False
    adapt_layout:StrictBool=True
    subject_regions_reviewed:StrictBool=False
    protected_regions:list[Region]=Field(default_factory=list,max_length=100)

class TemplateChoice(Strict):
    proposal_id:str=Field(pattern=r'^[a-f0-9]{64}$')

class TemplateApply(TemplateChoice):
    movie_id:str=Field(pattern=r'^[a-f0-9]{32}$')
    full_motion_reviewed:StrictBool=False

def create_router(manager,store=None):
    store=store or EvidenceStore('data/typography_jobs');router=APIRouter(prefix='/api/typography')
    from .template_library import TemplateReviews
    from performance_pipeline.runtime import shared_runtime
    templates=TemplateReviews(manager,store,shared_runtime)
    from .caption_templates import CaptionTemplateReviews,catalogue as caption_catalogue,example as caption_example
    caption_templates=CaptionTemplateReviews(manager,store,shared_runtime)
    def template_result(operation):
        try:return operation()
        except (ValueError,RuntimeError,OSError,KeyError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
    @router.post('/templates/propose')
    def template_propose(request:TemplateProposal):return template_result(lambda:templates.propose(request))
    @router.post('/templates/motion-preview')
    def template_motion(request:TemplateChoice):return template_result(lambda:templates.preview(request.proposal_id))
    @router.post('/templates/apply')
    def template_apply(request:TemplateApply):return template_result(lambda:templates.apply(request.proposal_id,request.movie_id,request.full_motion_reviewed))
    @router.post('/templates/discard')
    def template_discard(request:TemplateChoice):return templates.discard(request.proposal_id)
    @router.get('/caption-templates')
    def caption_template_catalogue():return template_result(caption_catalogue)
    @router.get('/caption-templates/{template_id}/movie')
    def caption_template_movie(template_id:str):return template_result(lambda:FileResponse(caption_example(template_id),media_type='video/mp4',headers={'Cache-Control':'no-store'}))
    @router.post('/caption-templates/propose')
    def caption_template_propose(request:CaptionTemplateRequest):return template_result(lambda:caption_templates.propose(request))
    @router.post('/caption-templates/motion-preview')
    def caption_template_motion(request:TemplateChoice):return template_result(lambda:caption_templates.preview(request.proposal_id))
    @router.post('/caption-templates/apply')
    def caption_template_apply(request:TemplateApply):return template_result(lambda:caption_templates.apply(request.proposal_id,request.movie_id,request.full_motion_reviewed))
    @router.post('/caption-templates/discard')
    def caption_template_discard(request:TemplateChoice):return caption_templates.discard(request.proposal_id)
    @router.get('/motion-rules')
    def motion_catalogue():
        from .motion_rules import catalogue
        try:return catalogue()
        except (ValueError,OSError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})

    @router.get('/motion-rules/examples/{rule_id}')
    def motion_example(rule_id:str):
        from .motion_rules import example_file
        try:return FileResponse(example_file(rule_id),media_type='video/mp4',headers={'Cache-Control':'no-store'})
        except (ValueError,OSError,KeyError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})

    @router.post('/motion-rules/propose')
    def motion_proposal(request:MotionProposal):
        from .motion_rules import catalogue,propose
        state=manager.get_state()
        if request.expected_revision!=state['revision']:return JSONResponse(status_code=409,content={'error':'Stale project revision'})
        try:
            if catalogue()['fingerprint']!=request.expected_library_sha256:return JSONResponse(status_code=409,content={'error':'Motion library changed; review the current catalogue'})
            result=propose(request.design.model_dump(mode='json'),request.rule_id,request.duration_us,
                expected_fingerprint=request.expected_library_sha256,replace_existing_motion=request.replace_existing_motion,reduced_motion=request.reduced_motion,preserve_static_support=request.preserve_static_support)
            if manager.get_state()!=state:return JSONResponse(status_code=409,content={'error':'Project changed during motion proposal'})
            return result|{'revision':state['revision']}
        except (ValueError,OSError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})

    def same_graph(state):
        current=manager.get_state()
        return (current['revision']==state['revision'] and current.get('canonical_timeline')==state.get('canonical_timeline')
                and current.get('project_name')==state.get('project_name') and current.get('project_id')==state.get('project_id'))
    def proposed_brand(request):
        from .branding import brand_plan
        from editing_core.caption_editing import validate_bound_media
        from editing_core.media import resolve_canonical_media
        state=manager.get_state()
        if request.expected_revision!=state['revision']:
            raise ValueError('stale_revision')
        use={k:getattr(request,k) for k in ('font_role','ink','paragraphs','supports')}
        result,candidate=brand_plan(state,request.brand_name,request.expected_brand_sha256,request.target_ids,use)
        validate_bound_media(candidate,resolve_canonical_media)
        return state,result,candidate
    def delivery_choice(request):
        from .delivery import choose
        state=manager.get_state()
        if state['revision']!=request.expected_revision:raise ValueError('stale_revision')
        result=choose(state,store,request.job_id,request.delivery_id,request.alternative_id,
                      replacement_text=request.replacement_text,copy_confirmed=request.copy_confirmed)
        return state,result
    @router.post('/delivery/brief')
    def delivery_brief(request:DeliveryBrief):
        from .brief import prepare
        state=manager.get_state()
        if request.expected_revision!=state['revision']:return JSONResponse(status_code=409,content={'error':'stale_revision'})
        try:
            result=prepare(state,store,request.job_id,request.brief.model_dump(mode='json'),use_saved_taste=request.use_saved_taste,
                motion_preference=request.motion_preference.model_dump(mode='json') if request.motion_preference else None)
            if not same_graph(state):return JSONResponse(status_code=409,content={'error':'stale_revision'})
            return result
        except (ValueError,RuntimeError,OSError,KeyError) as exc:return JSONResponse(status_code=409 if str(exc).startswith('Motion library changed') else 400,content={'error':str(exc)})
    @router.get('/jobs/{job_id}/briefs/{brief_id}')
    def delivery_brief_current(job_id:str,brief_id:str):
        from .brief import current
        state=manager.get_state()
        try:
            result=current(state,store,job_id,brief_id)
            if not same_graph(state):return JSONResponse(status_code=409,content={'error':'stale_revision'})
            return result
        except (ValueError,RuntimeError,OSError,KeyError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
    @router.post('/delivery/publish')
    def delivery_publish(request:DeliveryPublish):
        from .delivery import publish
        state=manager.get_state()
        if request.expected_revision!=state['revision']:return JSONResponse(status_code=409,content={'error':'stale_revision'})
        try:
            result=publish(state,store,request.review.model_dump(mode='json'),request.intent,brief_id=request.brief_id)
            if not same_graph(state):return JSONResponse(status_code=409,content={'error':'stale_revision'})
            return result
        except (ValueError,RuntimeError,OSError,KeyError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
    @router.get('/jobs/{job_id}/deliveries/{delivery_id}')
    def delivery_current(job_id:str,delivery_id:str):
        from .delivery import current
        state=manager.get_state()
        try:
            result=current(state,store,job_id,delivery_id)
            if not same_graph(state):return JSONResponse(status_code=409,content={'error':'stale_revision'})
            return result
        except (ValueError,RuntimeError,OSError,KeyError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
    @router.post('/delivery/plan')
    def delivery_plan(request:DeliveryChoice):
        try:
            state,result=delivery_choice(request)
            if not same_graph(state):return JSONResponse(status_code=409,content={'error':'stale_revision'})
            return result
        except (ValueError,RuntimeError,OSError,KeyError) as exc:return JSONResponse(status_code=409 if str(exc)=='stale_revision' else 400,content={'error':str(exc)})
    @router.post('/delivery/preview')
    def delivery_preview(request:DeliveryChoice):
        try:
            state,result=delivery_choice(request)
            from editing_core.actions import EditPlan
            from editing_core.engine import EditEngine
            from editing_core.models import CanonicalTimeline
            from editing_core.adapters import timeline_to_legacy_state
            from editing_core.api import render_composition_preview
            if not any(a['interval']['start_us']<=request.time_us<a['interval']['end_us'] for a in result['plan']['actions']):
                raise ValueError('Choose a preview time inside the selected text window')
            dry=EditEngine().dry_run(state,EditPlan.model_validate(result['plan']))
            if not dry['valid']:raise ValueError('Canonical editor rejected delivery draft')
            candidate=CanonicalTimeline.model_validate(dry['timeline'])
            class Snapshot:
                def get_state(self):return timeline_to_legacy_state(candidate,state)
            response=render_composition_preview(Snapshot(),request.time_us,revision=request.expected_revision,include_captions=True)
            if not same_graph(state):return JSONResponse(status_code=409,content={'error':'stale_revision'})
            response.headers['X-Neptune-Creative-Delivery']=request.delivery_id
            response.headers['X-Neptune-Delivery-Plan']=result['plan_sha256']
            return response
        except (ValueError,RuntimeError,OSError,KeyError) as exc:return JSONResponse(status_code=409 if str(exc)=='stale_revision' else 400,content={'error':str(exc)})
    @router.post('/delivery/apply')
    def delivery_apply(request:DeliveryApply):
        from editing_core.actions import EditPlan
        from editing_core.engine import EditEngine,PlanApplyError,PlanConflictError
        try:
            # Re-run source, image, art-direction and fit gates on the exact
            # current source; never trust a previously returned client plan.
            state,result=delivery_choice(request)
            if not same_graph(state):raise ValueError('stale_revision')
            if result['plan_sha256']!=request.expected_plan_sha256:
                raise ValueError('Delivery proposal changed; preview and review it again')
            store.current(state,request.job_id)
            if result['omitted']:
                return {'status':'omitted','revision':state['revision'],'applied':False}
            return EditEngine().apply_plan(manager,EditPlan.model_validate(result['plan']),description='Choose creative words and presentation')
        except PlanConflictError as exc:return JSONResponse(status_code=409,content={'error':str(exc)})
        except (ValueError,RuntimeError,OSError,KeyError,PlanApplyError) as exc:
            return JSONResponse(status_code=409 if str(exc)=='stale_revision' else 400,content={'error':str(exc)})
    @router.post('/delivery/motion-preview')
    def delivery_motion(request:DeliveryMotion):
        from .motion_review import prepare,submit
        from performance_pipeline.runtime import shared_runtime
        state=manager.get_state()
        if request.expected_revision!=state['revision']:return JSONResponse(status_code=409,content={'error':'stale_revision'})
        try:
            candidate,public=prepare(state,store,request.job_id,request.delivery_id,request.alternative_id,
                replacement_text=request.replacement_text,copy_confirmed=request.copy_confirmed,start_us=request.start_us,end_us=request.end_us)
            if not same_graph(state):raise ValueError('stale_revision')
            return submit(manager,store,shared_runtime(),state,candidate,public)
        except (ValueError,RuntimeError,OSError,KeyError) as exc:
            return JSONResponse(status_code=409 if str(exc)=='stale_revision' else 400,content={'error':str(exc)})
    @router.get('/brands')
    def brands():
        from .branding import options
        try:return options(manager.get_state())
        except (ValueError,KeyError,OSError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
    @router.post('/brand-plan')
    def shared_brand_plan(request:BrandRequest):
        try:
            state,result,_=proposed_brand(request)
            if not same_graph(state):return JSONResponse(status_code=409,content={'error':'stale_revision'})
            return result
        except (ValueError,KeyError,RuntimeError,OSError) as exc:
            return JSONResponse(status_code=409 if str(exc)=='stale_revision' else 400,content={'error':str(exc)})
    @router.post('/brand-preview')
    def shared_brand_preview(request:BrandRequest):
        try:
            state,result,candidate=proposed_brand(request)
            if not any(layer.layer_id in request.target_ids and layer.timeline_start_us<=request.time_us<layer.timeline_end_us
                       for layer in candidate.composition.layers):
                raise ValueError('Choose a preview time inside a selected Type layer')
            from editing_core.adapters import timeline_to_legacy_state
            from editing_core.api import render_composition_preview
            class Snapshot:
                def get_state(self):return timeline_to_legacy_state(candidate,state)
            response=render_composition_preview(Snapshot(),request.time_us,revision=request.expected_revision,include_captions=True)
            if not same_graph(state):return JSONResponse(status_code=409,content={'error':'stale_revision'})
            response.headers['X-Neptune-Type-Brand']=result['brand']['brand_sha256']
            return response
        except (ValueError,KeyError,RuntimeError,OSError) as exc:
            return JSONResponse(status_code=409 if str(exc)=='stale_revision' else 400,content={'error':str(exc)})
    @router.post('/prepare')
    def prepare(request:Prepare):
        state=manager.get_state()
        if request.expected_revision!=state['revision']:return JSONResponse(status_code=409,content={'error':'stale_revision'})
        try:
            options={'native_text':True,'protected_regions':[r.model_dump(mode='json') for r in request.protected_regions]} if request.native_text else {}
            return store.prepare(state,request.intervals,request.brief,request.language,request.approved_copy,**options)
        except (ValueError,RuntimeError,OSError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
    @router.post('/plan')
    def reviewed_plan(request:Submit):
        state=manager.get_state()
        if request.expected_revision!=state['revision']:return JSONResponse(status_code=409,content={'error':'stale_revision'})
        try:return plan(state,store,request.review.model_dump(mode='json'),require_art_direction=True)
        except (ValueError,RuntimeError,OSError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
    @router.post('/explore')
    def explore(request:Submit):
        state=manager.get_state()
        if request.expected_revision!=state['revision']:return JSONResponse(status_code=409,content={'error':'stale_revision'})
        try:return prepare_exploration(state,store,request.review)
        except (ValueError,RuntimeError,OSError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
    @router.get('/jobs/{job_id}/explorations/{exploration_id}/images/{filename}')
    def exploration_image(job_id:str,exploration_id:str,filename:str):
        try:
            packet=load_exploration(manager.get_state(),store,job_id,exploration_id)
            if filename not in {s['file'] for e in packet['entries'] for s in e['samples']}:
                raise ValueError('Image not in design exploration')
            return FileResponse(exploration_path(store,job_id,exploration_id)/filename,media_type='image/png')
        except (ValueError,RuntimeError,OSError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
    @router.get('/jobs/{job_id}/frames/{index}')
    def frame(job_id:str,index:int):
        try:
            job=store.current(manager.get_state(),job_id)
            row=next((f for f in job['frames'] if f['index']==index),None)
            if row is None:raise ValueError('Frame not in job')
            return FileResponse(store.path(job_id)/row['file'],media_type='image/png')
        except (ValueError,OSError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
    @router.get('/jobs/{job_id}/creative-context')
    def context(job_id:str):
        from .context import creative_context
        try:return creative_context(manager.get_state(),store,job_id)
        except (ValueError,RuntimeError,OSError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
    @router.get('/jobs/{job_id}')
    def current_job(job_id:str):
        try:return store.current(manager.get_state(),job_id)
        except (ValueError,RuntimeError,OSError) as exc:return JSONResponse(status_code=400,content={'error':str(exc)})
    return router
