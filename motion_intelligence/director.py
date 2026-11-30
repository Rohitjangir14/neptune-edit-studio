"""Footage-motivated proposals. Music is corroboration, never the trigger."""
from datetime import datetime,timezone
import math
import numpy as np
from editing_core.adapters import legacy_state_to_timeline
from editing_core.actions import EditAction,EditPlan
from editing_core.engine import EditEngine
from editing_core.transitions import BoundaryTransition,validate_transition
from editing_core.provenance import object_sha256
from editing_core.media import resolve_canonical_media
from .analysis import analyze_timeline

POLICY='transition-motion-intelligence-v1'


def trend_adjustment(context,family,now=None):
    if not context:return {'status':'unknown','adjustment':0.,'reason':'No verified dated visual-trend context'}
    now=now or datetime.now(timezone.utc)
    try:
        observed=datetime.fromisoformat(context['observed_at'].replace('Z','+00:00'))
        expires=datetime.fromisoformat(context['expires_at'].replace('Z','+00:00'))
        status=context['status']
        scores={'fresh_emerging':.03,'current_strong':.02,'mainstream':0.,'saturated_overused':-.03,'dated':-.03}
        if observed.tzinfo is None or expires.tzinfo is None or not observed<=now<expires or (expires-observed).days>30:
            raise ValueError('Expired/future/long-lived context')
        if context.get('family')!=family or not context.get('source_url','').startswith('https://') or len(context.get('evidence',''))<20:
            raise ValueError('Missing family-specific sourced evidence')
        return {**context,'adjustment':scores[status]}
    except (KeyError,TypeError,ValueError):return {'status':'unknown','adjustment':0.,'reason':'Invalid or expired context'}


def judge_boundary(left,right,boundary,quiet=False,music_support=0.):
    a=np.array([left['vx'],left['vy']]);b=np.array([right['vx'],right['vy']])
    speed_a,speed_b=np.linalg.norm(a),np.linalg.norm(b)
    cosine=float(np.dot(a,b)/max(speed_a*speed_b,1e-9))
    coherence=min(left['coherence'],right['coherence'])
    stable=min(left['direction_stability'],right['direction_stability'])
    similarity=boundary['appearance_similarity'];gap=boundary['luma_gap']
    match=cosine>.75 and min(speed_a,speed_b)>.018 and stable>.5
    result={'decision':'clean_cut','reason':'No sufficiently evidenced visual bridge; retain the selected moments',
        'motion_relationship':'direction_match' if match else 'incompatible_or_uncertain',
        'direction_cosine':cosine,'coherence':coherence,'direction_stability':stable,'candidates':[],
        'speed_decision':'retain_source_speed','speed_reason':'No verified action continuity across this cut; intra-shot temporal emphasis is assessed separately',
        'masking_decision':'abstain','masking_reason':'No temporally verified foreground/depth matte',
        'music_support':music_support}
    if match and similarity>.72 and gap<.12:
        result['reason']='Direction and appearance already carry the cut; an effect would obscure the match'
        return result
    # Two independent motion observations and a discontinuity must justify a bridge.
    if match and coherence>.55 and min(speed_a,speed_b)>.025 and gap<.3:
        benefit=.35*cosine+.25*coherence+.2*stable+.2*min(1,min(speed_a,speed_b)/.15)
        cost=.62+(.12 if quiet else 0)+.14*gap+.08*(1-similarity)
        vector=a+b;norm=float(np.linalg.norm(vector))
        result['candidates'].append({'family':'directional_bridge','benefit':benefit,'cost':cost,
            'utility':benefit-cost+min(.035,max(0,music_support)*.035),
            'direction_x':float(vector[0]/max(norm,1e-8)),'direction_y':float(vector[1]/max(norm,1e-8)),
            'reason':'Stable matching screen motion supports a short bridge across a visible scene discontinuity'})
    else:
        result['directional_rejection']='Insufficient stable matching camera/image motion, excessive lighting gap, or incoherent foreground movement'
    # No added flash: blend only when both sources actually supply bright light.
    if min(left['bright_fraction'],right['bright_fraction'])>.25 and max(abs(left['light_change']),abs(right['light_change']))>.08 and gap<.16:
        result['candidates'].append({'family':'light_bridge','benefit':.75,'cost':.67+(.12 if quiet else 0),
            'utility':.08-(.12 if quiet else 0),'direction_x':0.,'direction_y':0.,
            'reason':'A real bright lighting event on both sides can hide the scene change without adding a flash'})
    if result['candidates']:
        choice=max(result['candidates'],key=lambda c:(c['utility'],c['family']))
        if choice['utility']>.035:result.update(decision='candidate',selected=choice,reason=choice['reason'])
        else:result['reason']='Treatment cost exceeds its marginal visual benefit; a clean cut is stronger'
    return result


def music_observations(timeline):
    from audio_intelligence.analysis import analyze_file
    found=[]
    for track in timeline.tracks:
        if track.kind!='audio' or track.muted:continue
        for item in track.items:
            if item.enabled and item.audio and item.audio.role=='bgm':
                asset=timeline.media[item.media_id]
                found.append((item,analyze_file(resolve_canonical_media(asset.resolver_uri),'data/audio_analysis_cache')))
    return found


def music_at(observations,time_us):
    support=0.
    for item,a in observations:
        if not item.timeline_start_us<=time_us<item.timeline_end_us:continue
        t=(item.source_in_us+(time_us-item.timeline_start_us)*item.speed_num/item.speed_den)/1e6
        for section in a['sections']:
            distance=abs(section['start']-t)
            if distance<.3:
                support=max(support,(1-distance/.3)*min(1,abs(section['change_db'])/8))
    return support


class MotionDirector:
    def plan(self,state,*,intent='',trend_context=None,evidence=None):
        timeline=legacy_state_to_timeline(state);clips=[c for c in timeline.track('video').items if c.enabled]
        report={'policy':POLICY,'status':'proposed','decisions':[],'warnings':[]}
        if timeline.track('video').locked or timeline.track('video').muted or timeline.composition.transitions:
            return {'report':{**report,'status':'abstained','reason':'Protected/muted picture or existing transition decisions; inspect/remove explicitly before replanning'},'plan':None}
        if len(clips)<2:return {'report':{**report,'status':'abstained','reason':'At least two shots are required'},'plan':None}
        evidence=evidence or analyze_timeline(timeline)
        music=music_observations(timeline)
        quiet=any(word in intent.lower().split() for word in ['quiet','restrained','calm','intimate','meditative'])
        seed=object_sha256({'timeline':timeline.model_dump(mode='json'),'evidence':evidence['evidence_sha256'],'intent':intent,'policy':POLICY,'trend':trend_context})[:16]
        actions=[];spent=0;last_end=-10**12;uses={}
        budget=timeline.duration_us*(.05 if quiet else .12)
        for boundary in evidence['boundaries']:
            left=timeline.item(boundary['left'])[1];right=timeline.item(boundary['right'])[1]
            l=evidence['clips'][left.item_id]['exit'];r=evidence['clips'][right.item_id]['entry']
            decision={**boundary,**judge_boundary(l,r,boundary,quiet,music_at(music,boundary['cut_us']))}
            decision['trend']= {'status':'unknown','adjustment':0}
            if left.locked or right.locked:
                decision.update(decision='clean_cut',reason='Locked shot protects boundary treatment')
            elif decision['decision']=='candidate':
                candidate=decision['selected'];family=candidate['family'];trend=trend_adjustment(trend_context,family);decision['trend']=trend
                # Repetition and nearby treatment consume editorial value, not a fixed effect quota.
                utility=candidate['utility']+trend['adjustment']-uses.get(family,0)*.06
                fps=timeline.fps_num/timeline.fps_den
                duration=min((left.timeline_end_us-left.timeline_start_us)*.1,(right.timeline_end_us-right.timeline_start_us)*.1,
                    1e6*max(2/fps,min(.32,.06+.24*min(1,(l['speed']+r['speed'])/.25))))
                frames=max(2,round(duration*fps/1e6));duration=round(frames*1e6/fps)
                strength=float(np.clip(.2+.5*max(0,utility),.15,.5))
                effect=BoundaryTransition(transition_id=f'motion_{seed}_{len(actions)}',from_item_id=left.item_id,to_item_id=right.item_id,
                    family=family,duration_us=duration,direction_x=candidate['direction_x'],direction_y=candidate['direction_y'],strength=strength)
                try:
                    start,end=validate_transition(timeline,effect)
                    if utility<=.035 or spent+duration>budget or start-last_end<min(left.timeline_end_us-left.timeline_start_us,1_000_000):
                        raise ValueError('Repetition/proximity budget outweighs this treatment; preserve contrast with clean cuts')
                    action=EditAction(action_id=effect.transition_id,action_type='SET_TRANSITION',origin='rule',created_at=0,
                        parameters={'transition':effect.model_dump()},reason=candidate['reason'],evidence=[decision],confidence=min(l['coherence'],r['coherence']))
                    actions.append(action);spent+=duration;last_end=end;uses[family]=uses.get(family,0)+1
                    decision.update(decision=family,duration_us=duration,strength=strength)
                except ValueError as exc:decision.update(decision='clean_cut',reason=str(exc))
            report['decisions'].append(decision)
        temporal=[];temporal_used=0
        for clip in clips:
            reason=None;asset=timeline.media[clip.media_id]
            if quiet:reason="Quiet intent favors unaltered temporal presence"
            elif clip.locked or clip.properties.get("retime_group"):reason="Locked or already retimed shot"
            elif any(a.action_type.value=="SET_TRANSITION" and clip.item_id in (a.parameters["transition"]["from_item_id"],a.parameters["transition"]["to_item_id"]) for a in actions):reason="Selected boundary transition protects its timing"
            elif clip.speed_num!=clip.speed_den:reason="Existing source-speed treatment is protected"
            elif asset.fps_num/asset.fps_den<timeline.fps_num/timeline.fps_den*1.4:reason="Insufficient native frame density for clean deceleration"
            elif clip.timeline_end_us-clip.timeline_start_us<1_500_000:reason="Insufficient context for temporal emphasis"
            elif any(a.enabled and a.media_id==clip.media_id and a.timeline_start_us<clip.timeline_end_us and a.timeline_end_us>clip.timeline_start_us for a in timeline.track("audio").items):reason="Protect original/live audio synchronization"
            elif timeline.track("caption").items or timeline.composition.layers:reason="Existing timed content is protected"
            if reason:
                temporal.append({'clip':clip.item_id,'decision':'retain_speed','reason':reason});continue
            from .analysis import temporal_observation
            observation=temporal_observation(timeline,clip)
            samples=observation['samples']
            # Look for sustained subject/foreground movement with less camera movement,
            # usable light and frame density; fast motion alone never triggers retiming.
            possible=[s for s in samples if .12<s['activity']<.8 and s['residual']>s['speed']*1.1
                      and abs(s['light_change'])<.12 and s['dark_fraction']<.8]
            if not possible:
                temporal.append({'clip':clip.item_id,'decision':'retain_speed','reason':'No readable foreground-motion emphasis independent of camera/light instability','evidence':observation});continue
            focus=max(possible,key=lambda s:s['residual']-s['speed'])
            amount=min(.32,.16+focus['residual']*.3)
            action=EditAction(action_id=f'temporal_{seed}_{len(actions)}',action_type='RETIME_CLIP',target_ids=[clip.item_id],origin='rule',created_at=0,
                parameters={'focus':focus['focus'],'amount':amount,'width':.22},confidence=.65,
                reason='Give readable foreground movement more viewing time while preserving complete source coverage and music timing',
                evidence=[observation,{'semantic_limit':'Foreground motion evidence, not a verified action-payoff label'}])
            actions.append(action);temporal_used+=clip.timeline_end_us-clip.timeline_start_us
            temporal.append({'clip':clip.item_id,'decision':'temporal_emphasis','profile':action.parameters,'evidence':observation})
        proposals=[a for a in actions if a.action_type.value=='RETIME_CLIP']
        actions=[a for a in actions if a.action_type.value!='RETIME_CLIP']
        def merit(action):
            sample=next(s for s in action.evidence[0]['samples'] if s['focus']==action.parameters['focus'])
            return sample['residual']/(1+sample['speed'])
        chosen=[];temporal_used=0
        for action in sorted(proposals,key=lambda a:(-merit(a),a.target_ids[0])):
            clip=timeline.item(action.target_ids[0])[1];duration=clip.timeline_end_us-clip.timeline_start_us
            nearby=any(min(abs(clip.timeline_start_us-c.timeline_end_us),abs(c.timeline_start_us-clip.timeline_end_us))<min(duration*.25,500_000) for c in chosen)
            if nearby or temporal_used+duration>timeline.duration_us*.28:
                decision=next(d for d in temporal if d['clip']==clip.item_id)
                decision.update(decision='retain_speed',reason='Higher-benefit motion emphasis elsewhere; avoid adjacent/repetitive retiming')
                decision.pop('profile',None)
            else:actions.append(action);chosen.append(clip);temporal_used+=duration
        report['temporal_decisions']=temporal
        report.update(evidence_sha256=evidence['evidence_sha256'],budget_us=budget,used_us=spent,
            warnings=evidence['limitations'],picture_timing='Shot boundaries and total duration unchanged; approved intra-shot source speed may vary',audio='unchanged; no SFX added',
            currentness='Dated context is optional corroboration; no global 2026 freshness claims',motion_evidence=evidence)
        plan=EditPlan(plan_id=f'motion_{seed}',expected_revision=state['revision'],actions=actions,origin='rule',
            summary='Footage-motivated motion bridges with explicit clean-cut decisions',evidence=[report])
        checked=EditEngine().validate(state,plan)
        if not checked['valid']:raise ValueError(checked)
        if not actions:report.update(status='abstained',reason='All boundaries are better preserved as clean cuts with current evidence')
        return {'report':report,'plan':plan.model_dump(mode='json') if actions else None}
