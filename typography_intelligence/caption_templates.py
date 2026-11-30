"""Reviewed caption-template styling; existing captions and writer stay intact."""
import copy,json
from pathlib import Path
import numpy as np
from pydantic import Field,StrictBool,StrictInt
from typing import Literal
from .contracts import Strict,Box
from .director import Region
from .template_library import TemplateReviews
from editing_core.caption_design import CaptionDesign,design_plan,geometry
from editing_core.caption_motion_rendering import parts
from editing_core.caption_editing import validate_bound_media
from editing_core.adapters import legacy_state_to_timeline,timeline_to_legacy_state
from editing_core.models import CanonicalTimeline
from editing_core.engine import EditEngine
from editing_core.media import resolve_canonical_media
from editing_core.provenance import object_sha256,content_sha256
from editing_core.rendering import output_dimensions
from performance_pipeline.native_review import frame_window

ROOT=Path(__file__).resolve().parents[1]
def catalogue():
    raw=json.loads((ROOT/'static/caption-motion-template-catalogue.json').read_text(encoding='utf-8'))
    if raw['version']!='neptune-caption-motion-library-1' or len(raw['templates'])!=8:raise ValueError('Unsupported caption motion catalogue')
    return {**raw,'fingerprint':object_sha256(raw)}
def entry(identity):
    row=next((row for row in catalogue()['templates'] if row['id']==identity),None)
    if row is None:raise ValueError('Unknown caption motion template')
    return row
def implementation():
    names=['editing_core/caption_motion.py','editing_core/caption_motion_rendering.py','editing_core/caption_design.py','editing_core/caption_design_rendering.py','editing_core/composition.py','typography_intelligence/rendering.py','typography_intelligence/contracts.py']
    return object_sha256({name:content_sha256(ROOT/name) for name in names})
def example(identity):
    entry(identity);folder=ROOT/'reference_library/caption_templates_20261023/examples';manifest=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
    if manifest['library_sha256']!=catalogue()['fingerprint'] or manifest['implementation_sha256']!=implementation():raise ValueError('Caption examples need native rebuilding')
    row=next(row for row in manifest['examples'] if row['template_id']==identity);path=folder/(identity+'.mp4')
    if row['file']!=path.name or content_sha256(path)!=row['sha256']:raise ValueError('Caption example bytes changed')
    return path

class CaptionTemplateRequest(Strict):
    expected_revision:StrictInt=Field(ge=1)
    expected_library_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')
    template_id:str=Field(pattern=r'^timed_[a-z_]+$')
    caption_ids:list[str]=Field(min_length=1,max_length=20)
    subject_regions_reviewed:StrictBool=False
    protected_regions:list[Region]=Field(default_factory=list,max_length=100)
    reduced_motion:StrictBool=False
    use_local_support:StrictBool=False
    support:Literal['none','outline','panel']|None=None
    ink:Literal['template','dark','light']='template'
    box:Box|None=None
    size:float|None=Field(default=None,ge=.025,le=.08)
    preserve_manual_layout:StrictBool=True

def judge_motion(item,design,frames,regions,width,height):
    from .readability import overlaps,CONTRAST_RATIO,GLYPH_FRACTION
    from types import SimpleNamespace
    _,placed,bounds,_=geometry(item,design,width,height);x0,y0,x1,y1=bounds
    if design.motion.kind in ('cumulative_pop','active_pop'):
        x0=min(x0,min(x-(mask.width*.0275) for _,mask,x,y in placed)/2);y0=min(y0,min(y-(mask.height*.0275) for _,mask,x,y in placed)/2)
        x1=max(x1,max(x+mask.width*1.0275 for _,mask,x,y in placed)/2);y1=max(y1,max(y+mask.height*1.0275 for _,mask,x,y in placed)/2)
    if design.motion.kind=='phrase_slide':y1+=design.size*height*.4
    box=SimpleNamespace(x=x0/width,y=y0/height,width=(x1-x0)/width,height=(y1-y0)/height);safe=design.safe_box
    if x0<safe.x*width or y0<safe.y*height or x1>(safe.x+safe.width)*width or y1>(safe.y+safe.height)*height:raise ValueError('Caption motion sweep leaves the reviewed safe area')
    if any(r.start_us<item.timeline_end_us and r.end_us>item.timeline_start_us and overlaps(box,r.box) for r in regions):raise ValueError('Caption motion sweep collides with a protected subject')
    def lum(rgb):
        values=rgb.astype(float)/255;return np.where(values<=.04045,values/12.92,((values+.055)/1.055)**2.4)@np.array([.2126,.7152,.0722])
    fractions=[]
    for stamp,frame in frames:
        # Evidence is bounded to640px even when the saved canvas is HD. Keep
        # full-canvas sweep checks above, and compare masks at evidence size.
        frame_height,frame_width=frame.shape[:2]
        ink,support=parts(item,design.model_dump(mode='json'),frame_width,frame_height,stamp,diagnostic=True);mask=ink[...,3]>200
        if not mask.any():raise ValueError('Caption motion has no native glyph coverage')
        alpha=support[...,3:4].astype(float)/255;back=lum(support[...,:3]*alpha+frame[...,::-1]*(1-alpha));foreground=lum(ink[...,:3]);ratio=(np.maximum(back,foreground)+.05)/(np.minimum(back,foreground)+.05)
        # Each foreground colour must meet the diagnostic independently.
        values=ink[mask,:3];groups=np.unique(values,axis=0);major=[color for color in groups if np.count_nonzero(np.all(values==color,axis=1))>=max(3,len(values)*.01)]
        scores=[float(np.mean(ratio[mask][np.all(values==color,axis=1)]>=CONTRAST_RATIO)) for color in major]
        fractions.append(min(scores,default=0))
    if not fractions or min(fractions)<GLYPH_FRACTION:raise ValueError('Caption motion loses contrast on the actual moving background; choose ink, placement or local support')
    return {'pass':True,'frames_checked':len(fractions),'worst_glyph_fraction_contrast_4_5':min(fractions),'swept_bounds':vars(box),'limits':'Native diagnostic, not accessibility certification or automatic subject tracking.'}

class CaptionTemplateReviews(TemplateReviews):
    def current(self,record):
        if self.manager.get_state()!=record['state']:raise ValueError('Project changed; review the caption template again')
        if catalogue()['fingerprint']!=record['public']['library_sha256']:raise ValueError('Caption library changed; refresh it')
        self.store.current(record['background'],record['job'])
    def propose(self,request):
        state=self.manager.get_state();data=catalogue()
        if state['revision']!=request.expected_revision:raise ValueError('Stale project revision')
        if data['fingerprint']!=request.expected_library_sha256:raise ValueError('Caption library changed; refresh it')
        if not request.subject_regions_reviewed:raise ValueError('Inspect the selected picture and declare protected subjects')
        original=legacy_state_to_timeline(state);track=original.track('caption');selected=[i for i in track.items if i.item_id in request.caption_ids]
        if len(set(request.caption_ids))!=len(request.caption_ids) or len(selected)!=len(request.caption_ids):raise ValueError('Select distinct actual captions')
        if track.locked or track.muted or any(i.locked or not i.enabled for i in selected):raise ValueError('Locked, muted or disabled captions remain protected')
        if any(i.metadata.get('caption_accessibility_v1',{}).get('kind')=='sound_event' for i in selected):raise ValueError('Choose speech captions; keep sound-event presentation separate')
        start=min(i.timeline_start_us for i in selected);end=max(i.timeline_end_us for i in selected);first,stop=frame_window(original,start,end)
        raw=copy.deepcopy(entry(request.template_id)['design']);raw['motion'].update(reduced_motion=request.reduced_motion,support=request.support or ('panel' if request.use_local_support else 'none'))
        if request.box is not None:raw['box']=request.box.model_dump()
        if request.size is not None:raw['size']=request.size
        if request.ink!='template':raw['brand']['foreground']=[24,25,23] if request.ink=='dark' else [247,246,238]
        if request.ink=='dark':raw['brand']['accent']=[34,95,72]
        if raw['motion']['support']!='none' and request.ink=='dark':raw['brand']['background']=[244,241,231]
        plan,skipped=design_plan(state,raw,caption_ids=request.caption_ids,preserve_manual_layout=request.preserve_manual_layout,save_defaults=False,save_brand=False)
        if skipped:raise ValueError('Every selected caption must remain editable')
        dry=EditEngine().dry_run(state,plan)
        if not dry['valid']:raise ValueError('Canonical caption template plan rejected: '+str(dry['rejected_actions'])[:600])
        candidate_timeline=CanonicalTimeline.model_validate(dry['timeline']);validate_bound_media(candidate_timeline,resolve_canonical_media);candidate=timeline_to_legacy_state(candidate_timeline,state)
        native=original.model_copy(deep=True);native.track('caption').items=[i for i in native.track('caption').items if i.item_id not in request.caption_ids];background=timeline_to_legacy_state(native,copy.deepcopy(state))
        if any(not start<=r.start_us<r.end_us<=end for r in request.protected_regions):raise ValueError('Protected intervals must use the selected canonical output range')
        language='hi' if any(any('\u0900'<=c<='\u097f' for c in i.text) for i in selected) else 'hinglish'
        job=self.store.prepare(background,[(start,end)],'Exact saved-clock caption motion',language,[],native_text=True,protected_regions=request.protected_regions);reports=[];width,height=output_dimensions(candidate_timeline,candidate)
        for identity in request.caption_ids:
            item=candidate_timeline.item(identity)[1];design=CaptionDesign.model_validate(item.style['caption_design_v1']);reports.append(judge_motion(item,design,self.store.frames(job,item.timeline_start_us,item.timeline_end_us),request.protected_regions,width,height))
        public={'policy':'caption-template-native-review-1','template_id':request.template_id,'library_sha256':data['fingerprint'],'plan_sha256':object_sha256(plan.model_dump(mode='json')),'revision':state['revision'],'job_id':job['job_id'],'first_frame':first,'stop_frame':stop,'frames':stop-first,'fps_num':original.fps_num,'fps_den':original.fps_den,'duration_seconds':(stop-first)*original.fps_den/original.fps_num}
        key=object_sha256({'state':state,'public':public});record=dict(state=state,candidate=candidate,background=background,plan=plan,public=public,job=job['job_id'])
        self.current(record)
        with self.lock:
            if len(self.pending)>=16:raise ValueError('Discard an unused caption draft before preparing more')
            self.pending[key]=record
        return {'proposal_id':key,'plan_sha256':public['plan_sha256'],'revision':state['revision'],'preview_frames':stop-first,'readability':reports,'applied':False,'words_and_source_clocks_unchanged':True}
