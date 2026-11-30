"""Reviewed copy/design choices; derived evidence only, existing writer applies plans."""
import copy,json
from typing import Literal
from pydantic import Field
from .contracts import Strict,Typography,Box
from .director import Review,Region,plan
from .art_direction import load_exploration
from .readability import judge
from .assessment_session import AssessmentSession
from editing_core.actions import EditAction,EditPlan
from editing_core.adapters import legacy_state_to_timeline
from editing_core.engine import EditEngine
from editing_core.provenance import object_sha256,save_manifest

POLICY='creative-delivery-v1'
class Intent(Strict):
    treatment:Literal['poetry','reflection','chosen_words','verified_song_line']='chosen_words'
    desired_feeling:str=Field(min_length=1,max_length=240)
    scene_reading:str=Field(min_length=10,max_length=1200)
    music_relationship:str=Field(min_length=10,max_length=1000)
    # Interpretation is editorial, never a medical/identity or automatic audio claim.
    interpretation:Literal['editorial_proposal']='editorial_proposal'

def _path(store,job_id,delivery_id):
    if len(delivery_id)!=64 or any(c not in '0123456789abcdef' for c in delivery_id):raise ValueError('Invalid delivery identity')
    return store.path(job_id)/'deliveries'/(delivery_id+'.json')

def _qualify(state,job,review,intent):
    text=[a for a in review.alternatives if a.design]
    if intent.treatment=='verified_song_line' and any(a.copy_kind!='verified_lyric' for a in text):
        raise ValueError('A song-line treatment requires verified lyric alternatives')
    timeline=legacy_state_to_timeline(state)
    for alt in text:
        proof=alt.design.lyric
        if proof:
            _,item=timeline.item(proof.audio_item_id)
            if proof.audio_sha256!=job['binding']['media'].get(item.media_id):
                raise ValueError('Verified song words require the exact reviewed audio bytes')

def publish(state,store,raw_review,raw_intent,*,brief_id=None):
    review=Review.model_validate(raw_review);intent=Intent.model_validate(raw_intent)
    job=store.current(state,review.job_id)
    if 'native_review' not in job:raise ValueError('Prepare native picture/caption evidence before publishing creative choices')
    _qualify(state,job,review,intent)
    assessments=AssessmentSession()
    plan(state,store,review.model_dump(mode='json'),require_art_direction=True,_assessments=assessments)
    descriptor={'policy':POLICY,'review':review.model_dump(mode='json'),'intent':intent.model_dump(mode='json')}
    if brief_id is not None:
        from .brief import current as current_brief,validate_intent
        validate_intent(current_brief(state,store,review.job_id,brief_id),intent)
        descriptor['brief_id']=brief_id
    identity=object_sha256(descriptor)
    # Source identity, comparisons and candidate image inventory remain immutable.
    save_manifest(_path(store,review.job_id,identity),descriptor|{'delivery_id':identity})
    return current(state,store,review.job_id,identity,_assessments=assessments)

def _load(state,store,job_id,delivery_id,*,include_brief=False):
    job=store.current(state,job_id)
    raw=json.loads(_path(store,job_id,delivery_id).read_text(encoding='utf8'))
    descriptor={k:raw[k] for k in ('policy','review','intent')}
    if 'brief_id' in raw:descriptor['brief_id']=raw['brief_id']
    if raw.get('delivery_id')!=delivery_id or object_sha256(descriptor)!=delivery_id or raw['policy']!=POLICY:
        raise ValueError('Creative delivery changed; prepare it again')
    review=Review.model_validate(raw['review']);intent=Intent.model_validate(raw['intent'])
    if review.job_id!=job_id:raise ValueError('Delivery belongs to a different source review')
    if 'brief_id' in raw:
        from .brief import current as current_brief,validate_intent
        validate_intent(current_brief(state,store,job_id,raw['brief_id']),intent)
    _qualify(state,job,review,intent)
    return (review,intent,raw.get('brief_id')) if include_brief else (review,intent)

def current(state,store,job_id,delivery_id,*,_assessments=None):
    review,intent,brief_id=_load(state,store,job_id,delivery_id,include_brief=True)
    assessments=_assessments if _assessments is not None else AssessmentSession()
    packet=load_exploration(state,store,job_id,review.art_direction.exploration_id)
    images={e['alternative_id']:e['samples'] for e in packet['entries']}
    concepts={c.alternative_id:c for c in review.art_direction.concepts};options=[]
    for alt in review.alternatives:
        result=plan(state,store,review.model_dump(mode='json'),require_art_direction=True,selected_alternative_ids=[alt.alternative_id],_assessments=assessments)
        decision=next(r for r in result['report']['decisions'] if r['id']==alt.alternative_id)
        concept=concepts.get(alt.alternative_id)
        options.append({'id':alt.alternative_id,'text':alt.design.text if alt.design else '',
            'start_us':alt.start_us,'end_us':alt.end_us,'is_omission':alt.design is None,
            'available':alt.design is None or bool(result['plan']['actions']),
            'can_rewrite':bool(alt.design and alt.copy_kind=='editorial_nonfactual' and alt.design.purpose in ('story','context','hook','emphasis')),
            'idea':concept.creative_idea if concept else alt.reasoning,'feeling':concept.viewer_feeling if concept else '',
            'tradeoff':concept.tradeoff if concept else 'Keep the picture and sound without adding text.',
            'reason':decision.get('reason',''),'images':images[alt.alternative_id]})
    return {'delivery_id':delivery_id,'job_id':job_id,'revision':state['revision'],'intent':intent.model_dump(mode='json'),
        'brief_id':brief_id,
        'options':options,'applied':False,'semantic_provider':review.provider,'semantic_model':review.model,
        'limits':['Editorial proposals from an attached reviewer; no unattended emotion/song understanding.',
            'Entry/hold/exit images and audio replay support review; continuous musical/moving human acceptance remains required.']}

def _finish(result,**choice):
    # Creation timestamps are not editorial input. Normalize them for an exact,
    # repeatable proposal fingerprint that final apply can recompute.
    def normalized(value):
        if isinstance(value,dict):return {k:0 if k=='created_at' else normalized(v) for k,v in value.items()}
        if isinstance(value,list):return [normalized(v) for v in value]
        return value
    result['plan']=normalized(result['plan'])
    return result|choice|{'plan_sha256':object_sha256(result['plan'])}

def choose(state,store,job_id,delivery_id,alternative_id,*,replacement_text=None,copy_confirmed=False):
    review,intent=_load(state,store,job_id,delivery_id)
    alt=next((a for a in review.alternatives if a.alternative_id==alternative_id),None)
    if alt is None:raise ValueError('Choose words from this exact delivery')
    result=plan(state,store,review.model_dump(mode='json'),require_art_direction=True,selected_alternative_ids=[alternative_id])
    if alt.design is None:
        if replacement_text is not None:raise ValueError('No-text choice cannot contain replacement words')
        return _finish(result,choice=alternative_id,omitted=True,applied=False,manual_rewrite=False)
    if len(result['plan']['actions'])!=1:raise ValueError('This treatment did not pass its editorial/readability/protection checks')
    if replacement_text is not None and replacement_text!=alt.design.text:
        if alt.copy_kind!='editorial_nonfactual' or alt.design.purpose not in ('story','context','hook','emphasis'):
            raise ValueError('Song/factual words require a new verified source review; they cannot be rewritten as original poetry')
        if not copy_confirmed or not isinstance(replacement_text,str) or not replacement_text.strip() or len(replacement_text)>400:
            raise ValueError('Confirm your nonempty original creative wording (at most 400 characters)')
        spec=Typography.model_validate(alt.design.model_dump(mode='json')|{'text':replacement_text})
        if alt.end_us-alt.start_us<max(900000,len(spec.text.split())*240000):raise ValueError('Rewritten words need a longer reading hold')
        if spec.choreography or spec.graphics:
            phases=spec.choreography
            hold=min((p.phase.depart for p in phases),default=1)-max((p.phase.arrive for p in phases),default=0)
            if hold*(alt.end_us-alt.start_us)<max(900000,len(spec.text.split())*180000):
                raise ValueError('Rewritten words need a longer complete-message hold')
        job=store.current(state,job_id);regions=list(review.regions)
        regions.extend(Region.model_validate(r['region']) for r in job.get('region_evidence',[]))
        portrait=job['height']>job['width'];safe=Box(x=.08,y=.16 if portrait else .08,width=.80 if portrait else .84,height=.52 if portrait else .84)
        assessment=judge(spec,alt.start_us,alt.end_us,store.frames(job,alt.start_us,alt.end_us),regions,safe)
        if not assessment['pass']:raise ValueError('Rewritten type needs adjustment: '+assessment['reason'])
        action=EditAction.model_validate(result['plan']['actions'][0]);layer=copy.deepcopy(action.parameters['layer'])
        identity=object_sha256({'delivery':delivery_id,'choice':alternative_id,'user_words':replacement_text})
        layer['layer_id']='type_user_'+identity[:20];layer['content']['typography_v1']=spec.model_dump(mode='json')
        layer['provenance'].update(user_rewrite=True,original_delivery_id=delivery_id,original_alternative_id=alternative_id,
                                  copy_review='Explicit user wording; original agent copy critique does not qualify rewritten wording')
        action=EditAction(action_id=layer['layer_id'],action_type='ADD_COMPOSITION_LAYER',origin='user',
            interval={'start_us':alt.start_us,'end_us':alt.end_us},parameters={'layer':layer},
            reason='Explicit user rewrite of original creative text, with fresh native readability checks')
        proposed=EditPlan(plan_id='type_delivery_'+identity[:20],expected_revision=state['revision'],origin='user',actions=[action],summary='Chosen creative words and reviewed presentation')
        check=EditEngine().validate(state,proposed)
        if not check['valid']:raise ValueError('Canonical editor rejected rewritten delivery')
        result={'plan':proposed.model_dump(mode='json'),'report':{'manual_wording':True,'original_agent_critique_applies_to_old_copy_only':True,'readability':assessment}}
    return _finish(result,choice=alternative_id,omitted=False,applied=False,manual_rewrite=replacement_text is not None and replacement_text!=alt.design.text)
