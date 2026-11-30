"""Complete library recipes compiled through existing canonical builders and review."""
import copy,threading
from pathlib import Path
from fractions import Fraction
from pydantic import Field,StrictBool,StrictInt
from typing import Literal
from color_vnext.contracts import Strict,Stack,Technical
from color_vnext.template_library import catalogue,entry
from color_vnext.analysis import analyze
from color_vnext.source import validate_profile
from editing_core.smart_reframe import FramingMode
from sequence_color.contracts import Grade
from editing_core.adapters import legacy_state_to_timeline,timeline_to_legacy_state
from editing_core.models import CanonicalTimeline
from editing_core.actions import EditAction,EditPlan,PlanOrigin
from editing_core.engine import EditEngine
from editing_core.media import resolve_canonical_media
from editing_core.provenance import content_sha256,object_sha256
from editing_core.composition import CompositionLayer
from editing_core.caption_quality import inspect_text,_type_hold,type_reading_requirement
from editing_core.audio_models import AudioRights
from typography_intelligence.contracts import Typography,Box
from typography_intelligence.director import Region
from typography_intelligence.template_adaptation import reviewed_layout
from typography_intelligence.template_library import TemplateReviews,styled
from performance_pipeline.native_review import frame_window
from selects_engine.session import register_media_path
from selects_engine.models import SourceMoment,OrderedSelectSequence
from selects_engine.plan_builder import SelectsPlanBuilder
from media_probe import probe_video_color_profile

class Slot(Strict):
    media_id:str=Field(min_length=1,max_length=160)
    source_start_us:StrictInt=Field(ge=0)
    approved_text:str=Field(default='',alias='copy',max_length=240)
    text_scale:float=Field(default=1,ge=.6,le=1.2)
    type_template:str|None=Field(default=None,pattern=r'^[a-z][a-z0-9_]{2,63}$')
    protected_regions:list[Region]=Field(default_factory=list,max_length=30)

class SequenceRequest(Strict):
    expected_revision:StrictInt=Field(ge=1)
    expected_library_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')
    recipe_id:str=Field(pattern=r'^edit_[a-z0-9_]+$')
    slots:list[Slot]=Field(min_length=1,max_length=8)
    language:Literal['en','hi','hinglish']='hinglish'
    width:StrictInt=Field(default=360,ge=240,le=1080)
    height:StrictInt=Field(default=640,ge=240,le=1920)
    fps:Literal[15,24,25,30]=30
    colour_amount:float=Field(default=1,ge=0,le=1)
    replace_current:StrictBool=False
    assumed_sdr:StrictBool=False
    reduced_motion:StrictBool=False
    adapt_layout:StrictBool=True
    source_audio_policy:Literal['preserve','music_only']='preserve'
    music_media_id:str|None=Field(default=None,max_length=160)
    music_rights:AudioRights|None=None
    source_review_id:str|None=Field(default=None,pattern=r'^[a-f0-9]{64}$')
    source_samples_reviewed:StrictBool=False
    subject_regions_reviewed:StrictBool=False

class SequenceChoice(Strict):
    proposal_id:str=Field(pattern=r'^[a-f0-9]{64}$')

class SequenceApply(SequenceChoice):
    movie_id:str=Field(pattern=r'^[a-f0-9]{32}$')
    full_motion_reviewed:StrictBool=False

def recipe(identity,expected=None):
    data=catalogue()
    if expected and data['fingerprint']!=expected:raise ValueError('Template library changed; refresh the complete-edit recipe')
    row=next((r for r in data.get('sequences',[]) if r['id']==identity),None)
    if not row:raise ValueError('Unknown complete-edit recipe')
    cursor=0
    for slot in row['slots']:
        if slot['start_us']!=cursor or slot['end_us']-cursor!=slot['duration_us'] or slot['duration_us']<=0:raise ValueError('Invalid recipe clock')
        cursor=slot['end_us']
        if slot['type_template'] and entry(slot['type_template'])['kind'] not in ('caption','motion'):raise ValueError('Invalid recipe typography')
    if cursor!=row['duration_us'] or not 5000000<=cursor<=12000000:raise ValueError('Unsupported complete-edit duration')
    if entry(row['colour'])['kind']!='colour':raise ValueError('Recipe needs a native colour look')
    return row

def project(state,actions):
    plan=EditPlan(expected_revision=state['revision'],origin='user',actions=actions)
    dry=EditEngine().dry_run(state,plan)
    if not dry['valid']:raise ValueError('Canonical template plan rejected: '+str(dry['rejected_actions'])[:1200])
    return timeline_to_legacy_state(CanonicalTimeline.model_validate(dry['timeline']),state)


def assemble(state,request):
    row=recipe(request.recipe_id,request.expected_library_sha256);timeline=legacy_state_to_timeline(state)
    if state['revision']!=request.expected_revision:raise ValueError('Stale project revision')
    if len(request.slots)!=len(row['slots']):raise ValueError('Fill every source slot exactly once')
    if request.width%2 or request.height%2:raise ValueError('Choose even output dimensions')
    if timeline.duration_us and not request.replace_current:raise ValueError('Explicit replacement consent is required')
    if any(t.locked or any(i.locked for i in t.items) for t in timeline.tracks) or any(l.locked for l in timeline.composition.layers):raise ValueError('Locked project content is protected')
    protected=[i.item_id for t in timeline.tracks for i in t.items if i.provenance.origin=='user' or i.properties.get('sequence_color',{}).get('manual')]
    protected += [l.layer_id for l in timeline.composition.layers if l.provenance.get('origin')=='user']
    if protected:raise ValueError('Manual or accepted edits are protected; use a fresh project for complete templates')
    if state.get('fx_config') or state.get('color_grading',{}).get('enabled'):raise ValueError('Legacy effects/global grading require separate full-export review')
    if request.source_audio_policy=='music_only' and not request.music_media_id:raise ValueError('Music-only requires an explicitly authorized soundtrack')
    assets={};profiles={}
    for selected in request.slots:
        if selected.type_template and entry(selected.type_template)['kind'] not in ('caption','motion'):raise ValueError('Choose a native editorial text or graphic style')
        asset=timeline.media.get(selected.media_id)
        if not asset:raise ValueError('Select registered project source media')
        path=resolve_canonical_media(asset.resolver_uri)
        if content_sha256(path)!=asset.fingerprint:raise ValueError('Registered source bytes changed; re-register explicitly')
        if asset.media_id not in assets:
            if Path(path).suffix.lower() in ('.png','.jpg','.jpeg','.webp','.bmp'):
                import cv2
                pixels=cv2.imread(str(path))
                if pixels is None:raise ValueError('Registered still image cannot be decoded')
                fresh=asset.model_copy(deep=True);fresh.width=pixels.shape[1];fresh.height=pixels.shape[0];fresh.duration_us=max(asset.duration_us,row['duration_us']);fresh.has_audio=False
            else:fresh=register_media_path(path)
            fresh.media_id=asset.media_id;fresh.resolver_uri=asset.resolver_uri
            assets[asset.media_id]=fresh;profiles[asset.media_id]=probe_video_color_profile(path)
            validate_profile(profiles[asset.media_id],'reviewed_sdr_assumption' if request.assumed_sdr else 'metadata_sdr')
    actions=[]
    if timeline.duration_us:actions.append(EditAction(action_type='REMOVE_RANGE',interval={'start_us':0,'end_us':timeline.duration_us},parameters={'ripple':True},origin='user',reason='Explicit complete-template replacement; original history and source files remain'))
    actions += [EditAction(action_type='CLEAR_UNUSED_MEDIA',origin='user',reason='Clear only unused old media metadata; never delete source files'),EditAction(action_type='SET_OUTPUT_FORMAT',parameters={'width':request.width,'height':request.height,'fps_num':request.fps,'fps_den':1},origin='user',reason='Explicit complete-template output clock'),EditAction(action_type='UPDATE_PROJECT_SETTINGS',parameters={'heading':{'enabled':False}},origin='user',reason='Do not inherit an unrelated legacy heading')]
    empty=project(state,actions);empty_timeline=legacy_state_to_timeline(empty);moments=[]
    for selected,slot in zip(request.slots,row['slots']):
        stop=selected.source_start_us+slot['duration_us']
        if stop>assets[selected.media_id].duration_us:raise ValueError('Source slot exceeds actual media duration')
        if selected.approved_text and not slot['copy_allowed']:raise ValueError('This short picture-only slot does not admit text')
        moments.append(SourceMoment(moment_id='template_slot_'+str(slot['index']),media_id=selected.media_id,source_start_us=selected.source_start_us,source_end_us=stop,duration_us=slot['duration_us'],evidence=[{'recipe':row['id'],'role':slot['role'],'source_sha256':assets[selected.media_id].fingerprint}]))
    sequence=OrderedSelectSequence(items=moments,total_duration_us=row['duration_us'],ordering_strategy='explicit_template_source_slots')
    assembly=SelectsPlanBuilder().build_plan(sequence,assets,state['revision'],empty_timeline,clear_existing=False,default_framing_mode=FramingMode.CONTAIN,include_audio=request.source_audio_policy=='preserve')
    for i,action in enumerate(assembly.actions):action.parameters['item_id']='template_shot_'+str(i);action.origin=PlanOrigin.USER;action.reason='Explicit '+row['slots'][i]['role']+' source window; no automatic semantic selection'
    actions.extend(assembly.actions)
    colour=copy.deepcopy(entry(row['colour'])['recipe']);colour['amount']*=request.colour_amount
    for i,selected in enumerate(request.slots):
        asset=assets[selected.media_id];stack=Stack(technical=Technical(interpretation='reviewed_sdr_assumption' if request.assumed_sdr else 'metadata_sdr'),development=colour,provenance={'workflow':'complete-library-template-1','recipe_id':row['id'],'source_sha256':asset.fingerprint,'acceptance':'unapplied_draft_not_human_qualified'})
        grade=Grade(source_sha256=asset.fingerprint,profile=profiles[selected.media_id],vnext=stack,look=row['name'],group_id=row['id'])
        actions.append(EditAction(action_type='SET_SEQUENCE_COLOR',target_ids=['template_shot_'+str(i)],parameters={'grade':grade.model_dump(mode='json')},origin='user',reason='Shared creative identity; preserve uncertain technical balance'))
    background=project(state,actions)
    if request.music_media_id:
        asset=timeline.media.get(request.music_media_id)
        if not asset or not request.music_rights:raise ValueError('Select registered music and explicitly declare its rights')
        path=resolve_canonical_media(asset.resolver_uri)
        if content_sha256(path)!=asset.fingerprint:raise ValueError('Soundtrack source changed')
        if request.music_rights.status not in ('owned','licensed','user_supplied'):raise ValueError('Soundtrack rights are not cleared')
        from audio_intelligence.director import AudioDirector
        audio=AudioDirector().plan(background,asset.resolver_uri,request.music_rights.model_dump(mode='json'),align_cuts=False,source_audio_policy=request.source_audio_policy)
        if audio['plan']:actions.extend(EditPlan.model_validate(audio['plan']).actions);background=project(state,actions)
    return row,actions,background

class SequenceReviews(TemplateReviews):
    def __init__(self,manager,store,runtime,analysis_root):
        super().__init__(manager,store,runtime);self.analysis_root=Path(analysis_root);self.inspections={}
    def inspect(self,request):
        state=self.manager.get_state();row,actions,background=assemble(state,request)
        evidence=analyze(background,self.analysis_root,resolve_canonical_media)
        binding=object_sha256({'state':state,'request':self.selection(request),'recipe':row,'evidence':[(s['key'],[r['sha256'] for r in s['samples']]) for s in evidence['shots']]})
        from editing_core.api import render_composition_preview,CompositionPreviewResources
        directory=self.analysis_root/'sequence_layouts'/binding;directory.mkdir(parents=True,exist_ok=True);layouts=[]
        class Snapshot:
            def get_state(self):return background
        with CompositionPreviewResources() as resources:
            for slot in row['slots']:
                for phase,fraction in enumerate((.15,.5,.85)):
                    stamp=slot['start_us']+round(slot['duration_us']*fraction)
                    response=render_composition_preview(Snapshot(),stamp,revision=state['revision'],include_captions=True,_resources=resources)
                    if response.status_code!=200:raise ValueError('Native source-layout evidence is unavailable')
                    path=directory/f"{slot['index']}_{phase}.png";path.write_bytes(response.body)
                    layouts.append({'slot':slot['index'],'phase':phase,'time_us':stamp,'file':str(path),'sha256':content_sha256(path)})
        if self.manager.get_state()!=state:raise ValueError('Project changed during source inspection')
        with self.lock:
            self.inspections={k:v for k,v in self.inspections.items() if v['state']==state}
            if len(self.inspections)>=16:raise ValueError('Discard an unused source inspection before preparing more templates')
            self.inspections[binding]={'state':state,'selection':self.selection(request),'evidence':evidence,'recipe':row,'layouts':layouts}
        return {'source_review_id':binding,'revision':state['revision'],'recipe':row,'source_evidence':evidence,'layout_samples':[{'slot':s['slot'],'phase':s['phase'],'time_us':s['time_us'],'sha256':s['sha256'],'index':i} for i,s in enumerate(layouts)],'applied':False,'limits':['Source samples support review; no automatic face, fact, song or sales inference.','Complete native draft review is still required.']}
    def inspection_image(self,key,index):
        with self.lock:inspection=self.inspections[key]
        if self.manager.get_state()!=inspection['state']:raise ValueError('Stale source-layout inspection')
        if not 0<=index<len(inspection['layouts']):raise ValueError('Unknown source-layout sample')
        for shot in inspection['evidence']['shots']:
            if content_sha256(resolve_canonical_media(shot['source_uri']))!=shot['source_sha256']:raise ValueError('Source bytes changed')
        row=inspection['layouts'][index];path=Path(row['file'])
        if content_sha256(path)!=row['sha256']:raise ValueError('Source-layout pixels changed')
        return path
    def selection(self,request):
        # Copy/protected-region edits remain allowed after source inspection; source clocks do not.
        raw=request.model_dump(mode='json',by_alias=True)
        for key in ('source_review_id','source_samples_reviewed','subject_regions_reviewed','language','reduced_motion','adapt_layout'):raw.pop(key)
        for slot in raw['slots']:slot.pop('copy');slot.pop('protected_regions');slot.pop('text_scale');slot.pop('type_template')
        return raw
    def propose(self,request):
        if not request.source_samples_reviewed or not request.subject_regions_reviewed:raise ValueError('Inspect every source slot and declare its protected subjects before proposing')
        if not request.source_review_id:raise ValueError('Inspect the exact source recipe before proposing')
        with self.lock:inspection=self.inspections[request.source_review_id]
        state=self.manager.get_state()
        if state!=inspection['state'] or self.selection(request)!=inspection['selection']:raise ValueError('Source selection changed; inspect this exact recipe again')
        for i in range(len(inspection['layouts'])):self.inspection_image(request.source_review_id,i)
        row,actions,background=assemble(state,request);base=legacy_state_to_timeline(background);designs=[];regions=[]
        for selected,slot in zip(request.slots,row['slots']):
            for protected in selected.protected_regions:
                if not slot['start_us']<=protected.start_us<protected.end_us<=slot['end_us']:raise ValueError('Protected region must use this slot’s canonical output interval')
                regions.append(protected)
            if not selected.approved_text:continue
            original=Typography(text=selected.approved_text,purpose='brand' if slot['role'] in ('seller_and_action','identity') else 'story',language=request.language,font='noto_devanagari' if request.language=='hi' or any('\u0900'<=c<='\u097f' for c in selected.approved_text) else 'inter',box=Box(x=.1,y=.4,width=.8,height=.3))
            style_id=selected.type_template or slot['type_template'];spec=styled(entry(style_id),original)
            if selected.text_scale!=1:
                raw=spec.model_dump(mode='json');raw['size']*=selected.text_scale
                for paragraph in raw['paragraph_styles']:
                    if paragraph['size'] is not None:paragraph['size']*=selected.text_scale
                spec=Typography.model_validate(raw)
            if request.reduced_motion:
                raw=spec.model_dump(mode='json');raw['choreography']=[];raw['motion']={'kind':'still'}
                for graphic in raw['graphics']:graphic['phase']=None
                spec=Typography.model_validate(raw)
            if _type_hold(spec,slot['duration_us'])<type_reading_requirement(spec):raise ValueError('Approved words exceed the complete-message hold; shorten copy or choose a longer recipe')
            layer=CompositionLayer(layer_id='template_type_'+str(slot['index']),layer_type='TEXT_LAYER',timeline_start_us=slot['start_us'],timeline_end_us=slot['end_us'],z_order=100,content={'typography_v1':spec.model_dump(mode='json'),'creative_template_v1':{'template_id':style_id,'sequence_recipe':row['id'],'library_sha256':request.expected_library_sha256}},provenance={'origin':'user','reason':'Exact approved complete-template words'})
            actions.append(EditAction(action_type='ADD_COMPOSITION_LAYER',parameters={'layer':layer.model_dump(mode='json')},origin='user',reason='Approved words in the explicit '+slot['role']+' interval'))
            designs.append((slot,spec))
        candidate=project(state,actions);reading=inspect_text(candidate)
        errors=[r for r in reading['issues'] if r['severity']=='error' and r['target_id'].startswith('template_type_')]
        if errors:raise ValueError('Review text layout: '+'; '.join('slot '+str(int(r['target_id'].rsplit('_',1)[-1])+1)+': '+r['message'] for r in errors))
        if designs:
            # Picture evidence is independent of copy. The immutable canonical
            # plan below binds exact approved words; copy edits can reuse this
            # existing EvidenceStore job without a new cache or weaker proofs.
            job=self.store.prepare(background,[(0,row['duration_us'])],'Complete edit background evidence',request.language,[],native_text=True,protected_regions=regions)
            protected=[Region.model_validate(r['region']) for r in job.get('region_evidence',[])]
            reports=[];adaptations=[]
            for slot,spec in designs:
                samples=(lambda:self.store.sample_frames(job,slot['start_us'],slot['end_us'])) if hasattr(self.store,'sample_frames') else None
                spec,report,adaptation=reviewed_layout(spec,slot['start_us'],slot['end_us'],lambda:self.store.frames(job,slot['start_us'],slot['end_us']),protected,adapt=request.adapt_layout,sample_frames=samples);reports.append(report);adaptations.append({'slot':slot['index'],**adaptation})
                if not report['pass']:raise ValueError('Complete-template slot '+str(slot['index']+1)+' text refused: '+report['reason'])
                for action in actions:
                    layer=action.parameters.get('layer',{})
                    if layer.get('layer_id')=='template_type_'+str(slot['index']):layer['content']['typography_v1']=spec.model_dump(mode='json');layer['content']['creative_template_v1']['layout_adaptation']=adaptation
        else:
            job=self.store.prepare(background,[(0,row['duration_us'])],'Complete picture-only template; no text inferred',request.language,[],native_text=True,protected_regions=regions);reports=[];adaptations=[]
        candidate=project(state,actions);reading=inspect_text(candidate)
        if any(r['severity']=='error' and r['target_id'].startswith('template_type_') for r in reading['issues']):raise ValueError('Adapted template words do not fit the native layout')
        plan=EditPlan(expected_revision=state['revision'],origin='user',actions=actions,summary='Reviewed complete edit template '+row['name'],evidence=[{'recipe_id':row['id'],'recipe_sha256':object_sha256(row),'source_review_id':request.source_review_id,'approved_words':[s.approved_text for s in request.slots]}])
        first,stop=frame_window(base,0,row['duration_us']);public={'policy':'complete-library-native-review-1','template_id':row['id'],'library_sha256':request.expected_library_sha256,'plan_sha256':object_sha256(plan.model_dump(mode='json')),'revision':state['revision'],'job_id':job['job_id'],'first_frame':first,'stop_frame':stop,'frames':stop-first,'fps_num':base.fps_num,'fps_den':base.fps_den,'duration_seconds':float(Fraction((stop-first)*base.fps_den,base.fps_num))}
        key=object_sha256({'state':state,'review':public});record=dict(state=state,candidate=candidate,background=background,plan=plan,public=public,job=job['job_id'])
        self.current(record)
        with self.lock:
            if len(self.pending)>=16:raise ValueError('Discard an unused complete-template draft before preparing more')
            self.pending[key]=record
        return {'proposal_id':key,'revision':state['revision'],'plan_sha256':public['plan_sha256'],'recipe':row,'readability':reports,'adaptations':adaptations,'reading':reading,'applied':False,'preview_frames':stop-first,'source_review_id':request.source_review_id}
    def discard(self,key):
        with self.lock:self.inspections.pop(key,None)
        return super().discard(key)
