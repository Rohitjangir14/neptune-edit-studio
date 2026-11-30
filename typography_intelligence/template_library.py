"""Explicit template styling of existing approved Type through canonical edits."""
import copy, threading
from fractions import Fraction
from .contracts import Typography,Box
from .director import Region
from .readability import judge
from color_vnext.template_library import catalogue,entry
from editing_core.actions import EditAction,EditPlan
from editing_core.adapters import legacy_state_to_timeline,timeline_to_legacy_state
from editing_core.models import CanonicalTimeline
from editing_core.composition import Transform2D
from editing_core.engine import EditEngine
from editing_core.caption_quality import _type_hold,type_reading_requirement,inspect_text
from editing_core.provenance import object_sha256,content_sha256
from performance_pipeline.native_review import frame_window,submit_native

POLICY='creative-template-native-review-v1'

def styled(row,original):
    if original.purpose=='lyric' or original.word_cues:
        raise ValueError('Verified lyrics retain their authoritative timing; choose editorial Type')
    raw=Typography.model_validate(row['recipe']).model_dump(mode='json');raw.update(text=original.text,purpose=original.purpose,language=original.language,evidence_id=original.evidence_id)
    paragraphs=original.text.split('\n')
    if len(paragraphs)>8 or any(not p.strip() for p in paragraphs):raise ValueError('Use 1–8 nonempty approved paragraphs')
    for field in ('paragraph_styles','choreography'):
        rows=raw[field]
        if rows:
            raw[field]=[{**copy.deepcopy(rows[min(i,len(rows)-1)]),'paragraph':i} for i in range(len(paragraphs))]
    if original.language=='hi' or any('\u0900'<=c<='\u097f' for c in original.text):
        raw['font']='noto_devanagari'
        for paragraph in raw['paragraph_styles']:paragraph['font']='noto_devanagari'
    return Typography.model_validate(raw)

def draft(state,template_id,library_sha,target_id,replace_style=False):
    row=entry(template_id,library_sha)
    if row['kind'] not in ('caption','motion'):raise ValueError('Choose a caption or motion template')
    if state.get('fx_config'):raise ValueError('Saved legacy effects require full shared export review')
    timeline=legacy_state_to_timeline(state)
    try:layer=timeline.composition.layer(target_id)
    except StopIteration as exc:raise ValueError('Selected Type layer no longer exists') from exc
    if layer.locked or not layer.enabled or 'typography_v1' not in layer.content:raise ValueError('Select enabled unlocked approved creative Type')
    if layer.transform!=Transform2D() or layer.opacity!=1 or layer.animations or layer.masks or layer.tracking_binding or layer.blend_mode.value!='NORMAL':
        raise ValueError('Transformed, masked, tracked or blended Type requires separate layout review; existing layer retained')
    if not replace_style:raise ValueError('Confirm replacing this layer’s existing style and motion')
    original=Typography.model_validate(layer.content['typography_v1']);spec=styled(row,original)
    start,end=layer.timeline_start_us,layer.timeline_end_us
    first,stop=frame_window(timeline,start,end)
    if _type_hold(spec,end-start)<type_reading_requirement(spec):raise ValueError('Insufficient complete-message hold; extend the saved layer or shorten approved copy explicitly')
    content=copy.deepcopy(layer.content)
    content['typography_v1']=spec.model_dump(mode='json')
    content['creative_template_v1']={'template_id':row['id'],'kind':row['kind'],'library_sha256':library_sha,'recipe_sha256':object_sha256(row['recipe'])}
    plan=EditPlan(expected_revision=state['revision'],origin='user',summary='Reviewed creative template '+row['name'],actions=[EditAction(action_type='UPDATE_COMPOSITION_LAYER',target_ids=[target_id],origin='user',parameters={'changes':{'content':content}},reason='Explicit template style; approved text, interval and other content preserved')])
    result=EditEngine().dry_run(state,plan)
    if not result['valid']:raise ValueError('Canonical editor rejected this template draft')
    candidate=timeline_to_legacy_state(CanonicalTimeline.model_validate(result['timeline']),state)
    reading=inspect_text(candidate)
    if any(r['target_id']==target_id and r['severity']=='error' for r in reading['issues']):raise ValueError('Template does not fit saved text; edit layout explicitly')
    background=copy.deepcopy(state)
    # Preserve every other native layer, caption, colour operation and audio item.
    native=timeline.model_copy(deep=True);native.composition.layer(target_id).enabled=False
    background=timeline_to_legacy_state(native,background)
    public={'policy':POLICY,'template_id':row['id'],'target_id':target_id,'plan_sha256':object_sha256(plan.model_dump(mode='json')),'revision':state['revision'],
        'first_frame':first,'stop_frame':stop,'frames':stop-first,'fps_num':timeline.fps_num,'fps_den':timeline.fps_den,
        'duration_seconds':float(Fraction((stop-first)*timeline.fps_den,timeline.fps_num)),
        'limits':['Existing approved creative text only; no automatic transcript, lyric or beat timing.','Protected regions require human review; no face/OCR tracker is inferred.']}
    return plan,candidate,background,spec,public,reading

class TemplateReviews:
    """Bounded ephemeral proposals; ProjectManager remains the only durable writer."""
    def __init__(self,manager,store,runtime):
        self.manager,self.store,self.runtime=manager,store,runtime;self.pending={};self.lock=threading.RLock()
    def propose(self,request):
        state=self.manager.get_state()
        if state['revision']!=request.expected_revision:raise ValueError('Stale project revision')
        if not request.subject_regions_reviewed:raise ValueError('Review faces, products and source text; declare their protected regions')
        plan,candidate,background,spec,public,reading=draft(state,request.template_id,request.expected_library_sha256,request.target_id,request.replace_style)
        start,end=next((l.timeline_start_us,l.timeline_end_us) for l in legacy_state_to_timeline(state).composition.layers if l.layer_id==request.target_id)
        job=self.store.prepare(background,[(start,end)],'Review explicit creative template on saved approved words',spec.language,[spec.text],native_text=True,protected_regions=request.protected_regions)
        regions=[Region.model_validate(r['region']) for r in job.get('region_evidence',[])]
        safe=Box(x=.06,y=.07,width=.88,height=.80)
        from .template_adaptation import reviewed_layout
        samples=(lambda:self.store.sample_frames(job,start,end)) if hasattr(self.store,'sample_frames') else None
        spec,report,adaptation=reviewed_layout(spec,start,end,lambda:self.store.frames(job,start,end),regions,adapt=getattr(request,'adapt_layout',True),sample_frames=samples)
        if not report['pass']:raise ValueError('Template retained as proposal only: '+report['reason'])
        if adaptation.get('changed'):
            for action in plan.actions:
                content=action.parameters['changes']['content'];content['typography_v1']=spec.model_dump(mode='json');content['creative_template_v1']['layout_adaptation']=adaptation
            adapted=EditEngine().dry_run(state,plan)
            if not adapted['valid']:raise ValueError('Canonical editor rejected the adapted template')
            candidate=timeline_to_legacy_state(CanonicalTimeline.model_validate(adapted['timeline']),state);reading=inspect_text(candidate)
            if any(row['target_id']==request.target_id and row['severity']=='error' for row in reading['issues']):raise ValueError('Adapted template does not fit the approved words')
        public['plan_sha256']=object_sha256(plan.model_dump(mode='json'))
        public.update(job_id=job['job_id'],library_sha256=request.expected_library_sha256)
        key=object_sha256({'state':state,'review':public,'regions':[r.model_dump(mode='json') for r in request.protected_regions]})
        record=dict(state=state,candidate=candidate,background=background,plan=plan,public=public,job=job['job_id'],key=key)
        self.current(record)
        with self.lock:
            if len(self.pending)>=16:raise ValueError('Template review limit reached; discard an unused proposal')
            self.pending[key]=record
        return {'proposal_id':key,'revision':state['revision'],'plan_sha256':public['plan_sha256'],'design':spec.model_dump(mode='json'),'readability':report,'adaptation':adaptation,'reading':reading,'applied':False}
    def current(self,record):
        if object_sha256(self.manager.get_state())!=object_sha256(record['state']):raise ValueError('Project changed; prepare a fresh template review')
        if catalogue()['fingerprint']!=record['public']['library_sha256']:raise ValueError('Template library changed; prepare a fresh review')
        self.store.current(record['background'],record['job'])
    def get(self,key):
        with self.lock:record=self.pending[key]
        self.current(record);return record
    def preview(self,key):
        record=self.get(key);runtime=self.runtime()
        return submit_native(runtime,record['candidate'],lambda:self.manager.get_state()['revision'],dict(record['public'],proposal_id=key),lambda:self.current(record))
    def apply(self,key,movie_id,reviewed):
        if not reviewed:raise ValueError('Watch the complete native motion draft before applying')
        record=self.get(key);runtime=self.runtime();status=runtime.status(movie_id)
        review=status.get('review',{})
        if status.get('phase')!='completed' or review.get('proposal_id')!=key or review.get('plan_sha256')!=record['public']['plan_sha256']:raise ValueError('A completed matching native movie is required')
        snapshot=runtime.artifact_snapshot(movie_id)
        if not runtime.valid_media(snapshot):raise ValueError('Preview sources changed')
        movie=runtime.root/'jobs'/movie_id/'review.mp4'
        if content_sha256(movie)!=status.get('metrics',{}).get('video_sha256'):raise ValueError('Native movie bytes changed')
        self.current(record)
        result=EditEngine().apply_plan(self.manager,record['plan'],description='Apply reviewed creative template '+record['public']['template_id'])
        with self.lock:self.pending.pop(key,None)
        return result
    def discard(self,key):
        with self.lock:self.pending.pop(key,None)
        return {'discarded':True}
