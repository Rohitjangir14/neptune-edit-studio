"""Source-anchored semantic observations -> canonical editorial proposals.

The observer reports visible events, never transition placements. An attached
agent can supply observations; this module does not pretend to run a video VLM.
"""
from typing import Literal
from pydantic import BaseModel,ConfigDict,Field,model_validator
from editing_core.actions import EditAction,EditPlan
from editing_core.adapters import legacy_state_to_timeline
from editing_core.engine import EditEngine
from editing_core.provenance import object_sha256,content_sha256
from editing_core.media import resolve_canonical_media
from editing_core.transitions import BoundaryTransition,validate_transition
from .action_evidence import logical_shots

POLICY='action-payoff-editorial-v1'

class Anchor(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    time_us:int=Field(ge=0)
    visible:str=Field(min_length=12,max_length=1500)

class Event(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    shot_id:str
    kind:Literal['arm_raise_release','foreground_pass','gesture_hold','social_reaction','unresolved']
    description:str=Field(min_length=15,max_length=2000)
    confidence:float=Field(ge=0,le=1)
    anchors:list[Anchor]=Field(min_length=2,max_length=30)
    setup_us:int|None=None
    apex_start_us:int|None=None
    apex_end_us:int|None=None
    release_us:int|None=None
    foreground_coverage:float=Field(default=0,ge=0,le=1)
    identity_continuity:Literal['unknown','same_visible_take']='unknown'

    @model_validator(mode='after')
    def ordered(self):
        times=[a.time_us for a in self.anchors]
        if times!=sorted(set(times)):raise ValueError('Observation anchors must be unique and ordered')
        if self.kind=='arm_raise_release':
            phases=[self.setup_us,self.apex_start_us,self.apex_end_us,self.release_us]
            if any(x is None for x in phases) or phases!=sorted(phases) or self.setup_us>=self.apex_start_us or self.apex_end_us>=self.release_us:
                raise ValueError('Gesture requires observed setup, apex interval and release')
            if not all(times[0]<=x<=times[-1] for x in phases):raise ValueError('Phases outside observed anchors')
        return self

class ObservationBundle(BaseModel):
    model_config=ConfigDict(extra='forbid')
    packet_sha256:str
    observer:str=Field(min_length=3,max_length=200)
    mode:Literal['agent_visual_review','local_pose_observation']
    events:list[Event]=Field(max_length=200)


def action_packet(state):
    timeline=legacy_state_to_timeline(state)
    ids={c.media_id for c in timeline.track('video').items}
    payload={'policy':POLICY,'revision':state['revision'],'timeline_sha256':object_sha256(timeline.model_dump(mode='json')),
             'source_sha256':{i:content_sha256(resolve_canonical_media(timeline.media[i].resolver_uri)) for i in sorted(ids)}}
    payload['shots']=[{'id':s['id'],'start_us':s['clips'][0].timeline_start_us,'end_us':s['clips'][-1].timeline_end_us,
                       'media_id':s['clips'][0].media_id,'source_in_us':s['clips'][0].source_in_us,'source_out_us':s['clips'][-1].source_out_us} for s in logical_shots(timeline)]
    return {**payload,'packet_sha256':object_sha256(payload),
            'observer_instruction':'Inspect temporal frames through canonical preview. Report observed events with timestamps and uncertainty; never supply effect placements. Pose is not proof of action meaning. No person identity, mask or depth inference.',
            'preview_endpoint':'/api/composition/preview-frame?time_us={time_us}&revision='+str(state['revision'])}


def plan_actions(state, observations):
    packet=action_packet(state);bundle=ObservationBundle.model_validate(observations)
    if bundle.packet_sha256!=packet['packet_sha256']:raise ValueError('Stale or wrong-source action evidence; prepare a new packet')
    timeline=legacy_state_to_timeline(state);shots=logical_shots(timeline);by_id={s['id']:s for s in shots}
    if bundle.mode=='local_pose_observation' and any(e.kind not in ('arm_raise_release','unresolved') for e in bundle.events):raise ValueError('Pose-only observer cannot assert semantic foreground or social events')
    for e in bundle.events:
        if e.shot_id not in by_id:raise ValueError('Observation references an unknown shot')
        shot=by_id[e.shot_id];start=shot['clips'][0].timeline_start_us;end=shot['clips'][-1].timeline_end_us
        if not all(start<=a.time_us<end for a in e.anchors):raise ValueError('Observation anchors cross the selected shot/source interval')
    evidence={'observer':bundle.observer,'mode':bundle.mode,'packet_sha256':bundle.packet_sha256}
    decisions=[];temporal=[];actions=[];spent=0
    seed=object_sha256(bundle.model_dump())[:16]
    # Complete observed gesture phases can refine an existing temporal profile.
    for shot in shots:
        candidates=[e for e in bundle.events if e.shot_id==shot['id'] and e.kind=='arm_raise_release' and e.confidence>=.8]
        first,last=shot['clips'][0],shot['clips'][-1]
        if not candidates:
            temporal.append({'shot':shot['id'],'decision':'retain_existing_timing','reason':'No confidently observed complete setup/apex/release sequence'})
            continue
        event=max(candidates,key=lambda e:(e.confidence,-e.apex_start_us))
        center=(event.apex_start_us+event.apex_end_us)//2
        focus=(center-first.timeline_start_us)/(last.timeline_end_us-first.timeline_start_us)
        if not .2<=focus<=.8:
            temporal.append({'shot':shot['id'],'decision':'retain_existing_timing','reason':'Payoff near edge; a bounded ramp cannot safely center it without changing selected coverage','event':event.model_dump()})
            continue
        old=first.properties.get('retime_profile')
        if not old:
            temporal.append({'shot':shot['id'],'decision':'retain_existing_timing','reason':'Gesture is readable at current speed; no demonstrated need to add temporal treatment','event':event.model_dump()})
            continue
        old_time=first.timeline_start_us+old['focus']*(last.timeline_end_us-first.timeline_start_us)
        if event.apex_start_us<=old_time<=event.apex_end_us:
            temporal.append({'shot':shot['id'],'decision':'retain_existing_timing','reason':'Existing emphasis already overlaps the observed apex','event':event.model_dump()})
            continue
        # Source-map the observed phase before changing the time warp. Avoid drift.
        mapping=timeline.map_output_to_source(center)
        source_focus=(mapping['source_us']-first.source_in_us)/(last.source_out_us-first.source_in_us)
        # Solve curve(focus) == observed source phase; profile coordinates are
        # output-normalized, so copying a source fraction would shift the apex.
        import math
        amount,width=old['amount'],old['width']
        def source_at_focus(f):
            integral=lambda x:width*math.sqrt(math.pi)/2*(math.erf((x-f)/width)-math.erf(-f/width))
            return (f-amount*integral(f))/(1-amount*integral(1))
        if not source_at_focus(.2)<=source_focus<=source_at_focus(.8):continue
        lo,hi=.2,.8
        for _ in range(50):
            mid=(lo+hi)/2
            if source_at_focus(mid)<source_focus:lo=mid
            else:hi=mid
        source_focus=(lo+hi)/2
        action=EditAction(action_id=f'apex_{seed}_{len(actions)}',action_type='REPROFILE_RETIME_GROUP',target_ids=[first.item_id],created_at=0,origin='model_assisted',
            parameters={**old,'focus':source_focus},reason='Center existing emphasis on the observed arm apex rather than foreground motion magnitude',evidence=[evidence,event.model_dump()])
        check=EditEngine().validate(state,EditPlan(expected_revision=state['revision'],actions=[action]))
        if check['valid']:
            actions.append(action);temporal.append({'shot':shot['id'],'decision':'recenter_existing_emphasis','event':event.model_dump(),'old_focus':old['focus'],'new_focus':source_focus,'protected_information':'Complete rise and release; unchanged shot and soundtrack duration'})
        else:temporal.append({'shot':shot['id'],'decision':'retain_existing_timing','reason':'Canonical protection rejects reprofile','details':check})
    for left,right in zip(shots,shots[1:]):
        a,b=left['clips'][-1],right['clips'][0];cut=b.timeline_start_us
        events=[e for e in bundle.events if e.shot_id==left['id']]
        decision={'cut_us':cut,'from_shot':left['id'],'to_shot':right['id'],'decision':'clean_cut','observations':[e.model_dump() for e in events],
                  'alternatives':['clean_cut','movement_bridge','appearance_bridge','temporal_emphasis'],
                  'reason':'No established cross-shot action continuation; preserve readable subjects',
                  'protected_information':'Selected source coverage and incoming subject clarity'}
        if any(e.kind=='arm_raise_release' and e.apex_end_us>=cut-250_000 for e in events):
            decision['reason']='Gesture payoff is near the boundary; a blend would obscure it'
        else:
            foreground=[e for e in events if e.kind=='foreground_pass' and e.confidence>=.85 and e.foreground_coverage>=.75
                        and len([x for x in e.anchors if cut-250_000<=x.time_us<cut])>=2]
            if foreground and not any(x.action_type.value=='REPROFILE_RETIME_GROUP' and x.target_ids[0] in (left['id'],right['id']) for x in actions):
                event=max(foreground,key=lambda e:e.confidence)
                duration=min(200_000,2*(cut-event.anchors[-2].time_us))
                fps=timeline.fps_num/timeline.fps_den;duration=round(max(2,round(duration*fps/1e6))*1e6/fps)
                effect=BoundaryTransition(transition_id=f'appearance_{seed}_{len(actions)}',from_item_id=a.item_id,to_item_id=b.item_id,family='match_blend',duration_us=duration,strength=.35+.5*event.foreground_coverage)
                try:
                    validate_transition(timeline,effect)
                    if spent+duration>timeline.duration_us*.04:raise ValueError('Appearance-treatment budget exhausted')
                    action=EditAction(action_id=effect.transition_id,action_type='SET_TRANSITION',created_at=0,origin='model_assisted',parameters={'transition':effect.model_dump()},
                        reason='Brief source blend during an observed foreground lens crossing; do not fabricate a matte or whip',evidence=[evidence,event.model_dump()])
                    check=EditEngine().validate(state,EditPlan(expected_revision=state['revision'],actions=[action]))
                    if not check['valid']:raise ValueError('Canonical source/lock/composition protection')
                    actions.append(action);spent+=duration;decision.update(decision='appearance_bridge',duration_us=duration,
                        reason=action.reason,protected_information='Incoming subject reveal after outgoing foreground interruption; no generated occlusion or depth')
                except ValueError as exc:decision['reason']=str(exc)
            elif any(e.kind=='social_reaction' for e in events):
                decision['reason']='Social expression needs clear faces; no verified continuation or coverage-safe boundary adjustment'
            elif any(e.kind=='arm_raise_release' for e in events):
                decision['reason']='Observed gesture completes within the shot; clean cut separates the next action'
        decisions.append(decision)
    report={'policy':POLICY,'observer':evidence,'boundary_decisions':decisions,'temporal_decisions':temporal,
            'limits':['Agent-supplied semantics are observations, not automatically verified truth','No standalone video-language model is connected','No tracking/mattes/depth or verified cross-shot identity','No audio, Color or shot selection changes']}
    plan=EditPlan(plan_id=f'action_{seed}',expected_revision=state['revision'],origin='model_assisted',actions=actions,summary='Action-phase and foreground-event judgement',evidence=[report])
    check=EditEngine().validate(state,plan)
    if not check['valid']:raise ValueError(check)
    return {'report':report,'plan':plan.model_dump(mode='json')}
