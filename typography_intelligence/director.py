"""Reviewed alternatives -> safety gates -> existing Decision Backbone -> EditPlan."""
from typing import Literal
from pydantic import Field, model_validator
from .contracts import Strict, Box, Typography
from .readability import judge
from .art_direction import ArtDirection,validate_direction
from editing_core.adapters import legacy_state_to_timeline
from editing_core.actions import EditAction, EditPlan, CandidateEditAction
from editing_core.engine import EditEngine
from editing_core.provenance import object_sha256
from editing_knowledge_base.protection_rules import ProtectionPipeline, ProtectionRuleRegistry, RuleOutcome
from editing_knowledge_base.global_scoring import GlobalScoringEngine
from editing_knowledge_base.conflict_resolver import GlobalConflictResolver
from editing_knowledge_base.editing_budgets import EditingBudgetEngine
from editing_knowledge_base.decision_models import ScoredCandidate

class Region(Strict):
    start_us:int=Field(ge=0)
    end_us:int=Field(gt=0)
    box:Box
    kind:Literal['face','source_text','subject','payoff']

class DecisionBasis(Strict):
    why_text:str=Field(min_length=10,max_length=800)
    why_words:str=Field(min_length=10,max_length=800)
    why_hierarchy:str=Field(min_length=10,max_length=800)
    why_placement:str=Field(min_length=10,max_length=800)
    why_style:str=Field(min_length=10,max_length=800)
    why_motion:str=Field(min_length=10,max_length=800)
    why_now:str=Field(min_length=10,max_length=800)
    why_duration:str=Field(min_length=10,max_length=800)
    why_not_alternative:str=Field(min_length=10,max_length=800)
    why_not_no_text:str=Field(min_length=10,max_length=800)
    why_amount:str|None=Field(default=None,min_length=10,max_length=800)
    why_footage_audio:str|None=Field(default=None,min_length=10,max_length=800)
    why_exit:str|None=Field(default=None,min_length=10,max_length=800)

class Alternative(Strict):
    alternative_id:str=Field(min_length=1,max_length=80)
    start_us:int=Field(ge=0)
    end_us:int=Field(gt=0)
    design:Typography|None=None
    decision_basis:DecisionBasis|None=None
    copy_kind:Literal['editorial_nonfactual','approved_verbatim','verified_lyric','omit']
    reasoning:str=Field(min_length=20,max_length=1500)
    grounding:str=Field(min_length=10,max_length=1500)
    benefit:float=Field(ge=0,le=1)
    @model_validator(mode='after')
    def valid(self):
        if self.end_us<=self.start_us:raise ValueError('Invalid alternative interval')
        if (self.design is None)!=(self.copy_kind=='omit'):raise ValueError('Omission must have no design')
        return self

class Review(Strict):
    job_id:str
    provider:str=Field(min_length=1,max_length=200)
    model:str=Field(min_length=1,max_length=200)
    observations:str=Field(min_length=30,max_length=5000)
    inspected_frame_indices:list[int]=Field(min_length=2,max_length=1200)
    semantic_interval_reviewed:bool
    missing_evidence:str=Field(default='',max_length=1500)
    regions:list[Region]=Field(default_factory=list,max_length=100)
    alternatives:list[Alternative]=Field(min_length=1,max_length=20)
    art_direction:ArtDirection|None=None

class TypeBudgets(EditingBudgetEngine):
    @staticmethod
    def category(candidate):return 'captions'

def backbone(state,timeline,actions):
    registry=ProtectionRuleRegistry()
    for rule in ('protection.locked_edits','protection.missing_analysis'):
        registry.rules[rule].applicable_actions=list(set(registry.rules[rule].applicable_actions+['ADD_COMPOSITION_LAYER']))
    protection=ProtectionPipeline(registry);scoring=GlobalScoringEngine();scored=[];rows=[]
    candidates=[CandidateEditAction.from_edit_action(a,source_rule='typography.review',estimated_editorial_benefit=a.metadata['benefit'],expected_revision=state['revision']) for a in actions]
    for c in candidates:
        a=c.to_edit_action();p=protection.evaluate(timeline,[a],{}).decisions[0]
        check=EditEngine().validate(state,EditPlan(plan_id='typography_check_'+a.action_id,expected_revision=state['revision'],actions=[a]))
        row={'candidate_id':c.candidate_id,'protection':p.model_dump(mode='json'),'canonical_validation':check};rows.append(row)
        if p.outcome in (RuleOutcome.REJECT,RuleOutcome.ABSTAIN) or not check['valid']:continue
        score=scoring.score(c,p.resolved_action,[],candidates);row['score']=score.model_dump(mode='json')
        if score.final_score>=scoring.minimum_score:scored.append(ScoredCandidate(candidate=c,safe_action=p.resolved_action,protection_outcome=p.outcome,protection_results=p.results,score=score))
    survivors,conflicts,rejected=GlobalConflictResolver().resolve(scored)
    selected,budget_rejected,usage=TypeBudgets().enforce(survivors,timeline.duration_us,[])
    existing=sum(l.enabled and l.layer_type.value=='TEXT_LAYER' for l in timeline.composition.layers)
    remaining=max(0,min(usage.limits['captions'].hard_allowed,usage.limits['global'].hard_allowed)-existing)
    selected=selected[:remaining]
    return [c.safe_action for c in selected],{'stages':['copy/evidence','readability','protection','canonical_validation','scoring','conflict','budget','EditPlan','EditEngine'],
        'candidates':rows,'conflicts':[r.model_dump(mode='json') for r in conflicts],'budget':usage.model_dump(mode='json'),'existing_text_layers':existing,'selected':[c.candidate.candidate_id for c in selected]}

def plan(state,store,raw_review,*,require_art_direction=False,selected_alternative_ids=None,_assessments=None):
    review=Review.model_validate(raw_review);job=store.current(state,review.job_id);timeline=legacy_state_to_timeline(state)
    regions=list(review.regions)
    if 'native_review' in job:
        regions.extend(Region.model_validate(row['region']) for row in job['region_evidence'])
    if require_art_direction and review.art_direction is None:
        raise ValueError('New agent plans require rendered art-direction exploration and critique; prepare /explore first')
    direction=validate_direction(state,store,review)
    valid_indices={f['index'] for f in job['frames']}
    if not set(review.inspected_frame_indices)<=valid_indices:raise ValueError('Review references unrelated frames')
    if len({a.alternative_id for a in review.alternatives})!=len(review.alternatives):raise ValueError('Duplicate alternatives')
    if selected_alternative_ids is not None:
        if (not isinstance(selected_alternative_ids,list) or not selected_alternative_ids
                or any(not isinstance(i,str) for i in selected_alternative_ids)
                or len(set(selected_alternative_ids))!=len(selected_alternative_ids)
                or not set(selected_alternative_ids)<={a.alternative_id for a in review.alternatives}):
            raise ValueError('Select distinct alternatives from this exact reviewed delivery')
    if not any(a.design is None for a in review.alternatives):raise ValueError('Judge a no-text alternative explicitly')
    portrait=job['height']>job['width']
    safe=Box(x=.08,y=.16 if portrait else .08,width=.80 if portrait else .84,height=.52 if portrait else .84)
    decisions=[];eligible=[]
    for alt in review.alternatives:
        row={'id':alt.alternative_id,'reason':alt.reasoning,'grounding':alt.grounding,'benefit':alt.benefit,'decision':'omit'};decisions.append(row)
        if not alt.design:continue
        spec=alt.design
        if alt.decision_basis:row['decision_basis']=alt.decision_basis.model_dump(mode='json')
        if (spec.paragraph_styles or spec.choreography or spec.graphics) and alt.decision_basis is None:
            row['reason']='Expressive hierarchy requires explicit editorial decision basis';continue
        if spec.choreography or spec.graphics:
            if not all(getattr(alt.decision_basis,k) for k in ('why_amount','why_footage_audio','why_exit')):
                row['reason']='Composed motion requires amount, footage/audio relationship and exit judgement';continue
            # The audience needs enough time with the complete message, not just
            # a long layer whose text arrives too late to be read.
            phases=[p.phase for p in spec.choreography]
            hold=(min(p.depart for p in phases)-max(p.arrive for p in phases)) if phases else 1
            if hold*(alt.end_us-alt.start_us)<max(900000,len(spec.text.split())*180000):
                row['reason']='Choreography leaves insufficient complete-message reading hold';continue
            styles={p.paragraph:p for p in spec.paragraph_styles}
            row['motion_assessment']={'common_hold_us':round(hold*(alt.end_us-alt.start_us)),
                'paragraphs':[{'paragraph':p.paragraph,'arrival_us':round(p.phase.arrive*(alt.end_us-alt.start_us)),
                  'entry_duration_us':round((p.phase.arrive-p.phase.begin)*(alt.end_us-alt.start_us)),
                  'travel_em':round((p.from_x_em**2+p.from_y_em**2)**.5,4),
                  'entry_scale':p.from_scale,'reveal':p.reveal,'easing':p.phase.easing} for p in spec.choreography],
                'graphics':len(spec.graphics),'perceptual_quality':'requires moving human review; no genre/template score'}
        if alt.end_us-alt.start_us < max(900000,len(spec.text.split())*240000):
            row['reason']='Insufficient reading time for proposed copy';continue
        if not any(a<=alt.start_us and alt.end_us<=b for a,b in job['intervals']):raise ValueError('Design lies outside reviewed interval')
        if not review.semantic_interval_reviewed or review.missing_evidence:
            row['reason']='Missing semantic evidence: '+review.missing_evidence;continue
        if spec.language!=job['language']:row['reason']='Copy language differs from requested language';continue
        if alt.copy_kind=='approved_verbatim':
            if spec.text not in job.get('approved_copy',[]):row['reason']='Factual copy lacks approved verbatim source';continue
        elif alt.copy_kind=='verified_lyric':
            if spec.purpose!='lyric':row['reason']='Lyric cannot be relabeled editorial';continue
        elif spec.purpose in ('fact','offer','spoken_caption','brand','lyric'):
            row['reason']='Purpose requires an approved factual source or verified lyric';continue
        if spec.text.strip().upper() in ('ENERGY','GOOD VIBES','CRAZY NIGHT','BEST DAY'):
            row['reason']='Empty generic copy adds no specific editorial meaning';continue
        # Existing/manual text is authoritative; never cover or duplicate it.
        if any(l.enabled and l.layer_type.value=='TEXT_LAYER' and l.timeline_start_us<alt.end_us and l.timeline_end_us>alt.start_us for l in timeline.composition.layers):
            row['reason']='Existing text occupies this interval';continue
        try:
            readability=(judge(spec,alt.start_us,alt.end_us,store.frames(job,alt.start_us,alt.end_us),regions,safe)
                if _assessments is None else _assessments.assess(judge,store,job,spec,alt.start_us,alt.end_us,regions,safe))
        except ValueError as exc:readability={'pass':False,'reason':str(exc)}
        row['readability']=readability
        if not readability['pass']:
            row['reason']=readability['reason'];continue
        if direction:
            if direction['ranks'][alt.alternative_id]>=direction['omissions'][alt.alternative_id]:
                row['reason']='No-text alternative preferred in rendered creative review';continue
        else:
            omitted=max((a.benefit for a in review.alternatives if a.design is None and a.start_us<alt.end_us and a.end_us>alt.start_us),default=1)
            if alt.benefit<=omitted:row['reason']='No-text alternative judged stronger';continue
        if selected_alternative_ids is not None and alt.alternative_id not in selected_alternative_ids:
            row['decision']='not_chosen';continue
        row['decision']='candidate';eligible.append(alt)
    # Mutually exclusive overlapping alternatives: editorial judgement, then a stable id tie-break.
    chosen=[]
    for alt in sorted(eligible,key=lambda a:(direction['ranks'][a.alternative_id] if direction else -a.benefit,a.alternative_id)):
        if not any(a.start_us<alt.end_us and a.end_us>alt.start_us for a in chosen):chosen.append(alt)
    actions=[]
    for alt in chosen:
        lid='type_'+object_sha256({'job':job['job_id'],'alternative':alt.model_dump(mode='json')})[:20]
        layer={'layer_id':lid,'layer_type':'TEXT_LAYER','timeline_start_us':alt.start_us,'timeline_end_us':alt.end_us,
               'z_order':max([0]+[l.z_order for l in timeline.composition.layers])+1,'content':{'typography_v1':alt.design.model_dump(mode='json')},
               'provenance':{'system':'typography-v1','job_id':job['job_id'],'review_sha256':object_sha256(review.model_dump(mode='json'))}}
        actions.append(EditAction(action_id=lid,action_type='ADD_COMPOSITION_LAYER',interval={'start_us':alt.start_us,'end_us':alt.end_us},parameters={'layer':layer},
            origin='model_assisted',confidence=.9,reason=alt.reasoning,created_at=0,metadata={'benefit':alt.benefit},evidence=[{'grounding':alt.grounding,'job_id':job['job_id']}]))
    selected,audit=backbone(state,timeline,actions)
    selected_ids={a.action_id for a in selected}
    chosen_ids={a.alternative_id:action.action_id for a,action in zip(chosen,actions)}
    for row in decisions:
        if row['decision']=='candidate':
            row['decision']='selected' if chosen_ids.get(row['id']) in selected_ids else 'alternative_or_protected'
    identity=review.model_dump(mode='json') if selected_alternative_ids is None else {'review':review.model_dump(mode='json'),'selected_alternative_ids':sorted(selected_alternative_ids)}
    result=EditPlan(plan_id='typography_'+object_sha256(identity)[:20],expected_revision=state['revision'],origin='model_assisted',actions=selected,
                    summary='Source-grounded typography alternatives and full-interval readability',evidence=[{'decisions':decisions,'backbone':audit,'art_direction':direction}])
    check=EditEngine().validate(state,result)
    if not check['valid']:raise ValueError(check)
    return {'plan':result.model_dump(mode='json'),'report':{'decisions':decisions,'backbone':audit,'art_direction':direction or {'status':'legacy review; no art-direction acceptance'},'provider':review.provider,'model':review.model,'human_visual_acceptance':'pending',
        'text_context':{'presentation':job.get('native_review',{}).get('policy','composition-only legacy evidence'),
                        'mandatory_region_count':len(job.get('region_evidence',[]))}}}
