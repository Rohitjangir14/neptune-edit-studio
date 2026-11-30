"""Reviewed section-scale look participation; no pixel math or emotion inference."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)

class MusicBinding(Strict):
    item_id:str
    media_id:str
    source_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')
    audio_graph_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')

class Point(Strict):
    output_us:int=Field(ge=0,strict=True)
    participation:float=Field(ge=.75,le=1)

class LookProgression(Strict):
    version:Literal['reviewed-look-progression-1']='reviewed-look-progression-1'
    enabled:bool=False
    strength:float=Field(default=1,ge=0,le=1)
    intent:str=Field(min_length=10,max_length=3000)
    reviewer:str=Field(min_length=1,max_length=150)
    assessment:str=Field(min_length=20,max_length=3000)
    music:MusicBinding|None=None
    points:list[Point]=Field(min_length=2,max_length=128)

    @model_validator(mode='after')
    def ordered(self):
        if self.points[0].output_us!=0:raise ValueError('Progression begins at output time zero')
        for a,b in zip(self.points,self.points[1:]):
            if b.output_us-a.output_us<1_000_000:raise ValueError('Look progression points must be at least one second apart')
        return self

    def factor(self,output_us):
        if not self.enabled or self.strength==0:return 1.
        if output_us is None:raise ValueError('Look progression requires canonical output time')
        t=max(0,output_us)
        a=b=self.points[-1]
        for left,right in zip(self.points,self.points[1:]):
            if t<=right.output_us:a,b=left,right;break
        u=min(1,max(0,(t-a.output_us)/max(1,b.output_us-a.output_us)))
        u=u*u*(3-2*u)
        participation=a.participation+(b.participation-a.participation)*u
        return 1+self.strength*(participation-1)

class Section(Strict):
    start_us:int=Field(ge=0,strict=True)
    end_us:int=Field(gt=0,strict=True)
    participation:float=Field(ge=.75,le=1)
    label:str=Field(min_length=1,max_length=100)
    reason:str=Field(min_length=20,max_length=1500)

class ProgressionRequest(Strict):
    expected_revision:int=Field(ge=1)
    intent:str=Field(min_length=10,max_length=3000)
    reviewer:str=Field(min_length=1,max_length=150)
    assessment:str=Field(min_length=20,max_length=3000)
    music:MusicBinding|None=None
    strength:float=Field(default=1,ge=0,le=1)
    sections:list[Section]=Field(min_length=1,max_length=48)

def active(spec):return spec is not None and spec.enabled and spec.strength>0

def effective_grade(grade,output_us):
    if not active(grade.progression):return grade
    result=grade.model_copy(deep=True)
    result.vnext.development.amount*=grade.progression.factor(output_us)
    return result

def music_binding(timeline,item_id,resolve=None):
    from editing_core.provenance import object_sha256,content_sha256
    track,item=timeline.item(item_id)
    if track.kind!='audio' or track.muted or not item.enabled or item.audio is None or item.audio.role!='bgm':raise ValueError('Choose an enabled audible BGM item')
    if item.speed_num!=item.speed_den or item.properties.get('loop'):raise ValueError('Music colour context requires an explicit unlooped unit-speed interval')
    if item.audio.gain_db<=-60 or (item.audio.envelope and max(p.gain for p in item.audio.envelope)==0):raise ValueError('Muted music cannot establish colour progression')
    asset=timeline.media[item.media_id]
    if item.source_out_us>asset.duration_us:raise ValueError('Music interval exceeds known source duration')
    if resolve and content_sha256(resolve(asset.resolver_uri))!=asset.fingerprint:raise ValueError('Music source bytes changed')
    graph={'tracks':[t.model_dump(mode='json') for t in timeline.tracks if t.kind=='audio'],'mix':timeline.project_settings.get('audio_mix')}
    return MusicBinding(item_id=item_id,media_id=item.media_id,source_sha256=asset.fingerprint,audio_graph_sha256=object_sha256(graph))

def validate_music(timeline,spec,resolve=None):
    if active(spec) and spec.music is not None:
        if music_binding(timeline,spec.music.item_id,resolve)!=spec.music:raise ValueError('Music source or timeline changed; review colour progression again')

def music_context(state,root,resolve,item_id=None):
    from editing_core.adapters import legacy_state_to_timeline
    from audio_intelligence.analysis import analyze_file
    timeline=legacy_state_to_timeline(state)
    if item_id is None:
        choices=[i.item_id for t in timeline.tracks if t.kind=='audio' and not t.muted for i in t.items if i.enabled and i.audio and i.audio.role=='bgm']
        if len(choices)!=1:raise ValueError('Select one BGM item explicitly')
        item_id=choices[0]
    binding=music_binding(timeline,item_id,resolve);item=timeline.item(item_id)[1];asset=timeline.media[item.media_id]
    if asset.duration_us>900_000_000:raise ValueError('Review a shorter source asset for bounded music analysis')
    evidence=analyze_file(resolve(asset.resolver_uri),root)
    if evidence.get('content_sha256')!=binding.source_sha256 or music_binding(timeline,item_id,resolve)!=binding:
        raise ValueError('Music analysis source changed; inspect again')
    sections=[]
    for s in evidence['sections']:
        a=max(item.source_in_us,round(s['start']*1e6));b=min(item.source_out_us,round(s['end']*1e6))
        if a>=b:continue
        sections.append({'start_us':item.timeline_start_us+a-item.source_in_us,'end_us':item.timeline_start_us+b-item.source_in_us,
                         'character':s['character'],'energy_db':s['energy_db'],'recurrence_group':s['recurrence_group']})
    return {'revision':state['revision'],'music':binding.model_dump(mode='json'),'sections':sections,'silent':evidence['silent'],
            'limitations':['Acoustic section suggestions, not emotion, verse/chorus or narrative recognition','Review and merge short sections; no automatic colour decisions','Times include the selected canonical source offset']}

def compile_progression(state,request,resolve):
    from editing_core.adapters import legacy_state_to_timeline
    req=ProgressionRequest.model_validate(request);timeline=legacy_state_to_timeline(state)
    if state['revision']!=req.expected_revision:raise ValueError('Stale colour progression revision')
    if req.sections[0].start_us!=0 or req.sections[-1].end_us!=timeline.duration_us:raise ValueError('Review contiguous sections covering the complete output interval')
    for i,s in enumerate(req.sections):
        if s.end_us-s.start_us<2_000_000:raise ValueError('Review musical/narrative sections of at least two seconds')
        if i and req.sections[i-1].end_us!=s.start_us:raise ValueError('Sections must be ordered, contiguous and nonoverlapping')
    points=[Point(output_us=0,participation=req.sections[0].participation)]
    for left,right in zip(req.sections,req.sections[1:]):
        # One-second smooth transition straddles a reviewed section boundary.
        points.extend([Point(output_us=right.start_us-500_000,participation=left.participation),Point(output_us=right.start_us+500_000,participation=right.participation)])
    points.append(Point(output_us=timeline.duration_us,participation=req.sections[-1].participation))
    spec=LookProgression(enabled=True,strength=req.strength,intent=req.intent,reviewer=req.reviewer,assessment=req.assessment,music=req.music,points=points)
    validate_music(timeline,spec,resolve)
    return {'progression':spec.model_dump(mode='json'),'reviewed_sections':[s.model_dump(mode='json') for s in req.sections],
            'execution':'Same authored look, bounded participation only; technical controls fixed. Existing isolated CPU colour execution.',
            'next':'Attach to an existing shared-look FinishProposal; inspect native design and full-motion review before apply.'}
