"""Semantic evidence gate -> existing Decision Backbone -> canonical EditPlan."""
from editing_core.actions import EditAction,EditPlan,CandidateEditAction
from editing_core.engine import EditEngine
from editing_core.provenance import object_sha256
from editing_core.transitions import BoundaryTransition,validate_transition
from editing_knowledge_base.protection_rules import ProtectionPipeline,ProtectionRuleRegistry,RuleOutcome
from editing_knowledge_base.global_scoring import GlobalScoringEngine
from editing_knowledge_base.conflict_resolver import GlobalConflictResolver
from editing_knowledge_base.editing_budgets import EditingBudgetEngine
from editing_knowledge_base.decision_models import ScoredCandidate


class SemanticBudgets(EditingBudgetEngine):
    @staticmethod
    def category(candidate):
        return 'transitions' if candidate.safe_action.action_type.value=='SET_TRANSITION' else EditingBudgetEngine.category(candidate)


def backbone(state,timeline,actions):
    registry=ProtectionRuleRegistry()
    # Extend only this invocation's existing lock protection to the additive action.
    for rule in ('protection.locked_edits','protection.missing_analysis'):
        registry.rules[rule].applicable_actions=list(set(registry.rules[rule].applicable_actions+['SET_TRANSITION','REPROFILE_RETIME_GROUP']))
    protection=ProtectionPipeline(registry);scoring=GlobalScoringEngine();conflicts=GlobalConflictResolver();budgets=SemanticBudgets()
    candidates=[CandidateEditAction.from_edit_action(a,source_rule='semantic.deep_inspection',estimated_editorial_benefit=.72,expected_revision=state['revision']) for a in actions]
    scored=[];audit=[]
    for candidate in candidates:
        action=candidate.to_edit_action().model_copy(update={'created_at':0})
        protected=protection.evaluate(timeline,[action],{}).decisions[0]
        check=EditEngine().validate(state,EditPlan(expected_revision=state['revision'],actions=[action]))
        row={'candidate_id':candidate.candidate_id,'protection':protected.model_dump(mode='json'),'canonical_validation':check}
        if protected.outcome in (RuleOutcome.REJECT,RuleOutcome.ABSTAIN) or not check['valid']:
            row['decision']='protection_rejected';audit.append(row);continue
        score=scoring.score(candidate,protected.resolved_action,[],candidates)
        row['score']=score.model_dump(mode='json')
        if score.final_score<scoring.minimum_score:row['decision']='below_score_threshold'
        else:scored.append(ScoredCandidate(candidate=candidate,safe_action=protected.resolved_action,protection_outcome=protected.outcome,protection_results=protected.results,score=score))
        audit.append(row)
    survivors,records,rejected=conflicts.resolve(scored);selected,budget_rejected,usage=budgets.enforce(survivors,timeline.duration_us,[])
    # Existing effects consume the same transition allowance across subsequent batches.
    existing=sum(e.enabled for e in timeline.composition.transitions)
    allowance=usage.limits['transitions'].hard_allowed
    remaining=max(0,min(allowance,usage.limits['global'].hard_allowed)-existing)
    if len(selected)>remaining:
        for item in selected[remaining:]:budget_rejected[item.candidate.candidate_id]='existing_transition_budget'
        selected=selected[:remaining]
    usage.limits['transitions'].used_before=existing
    usage.limits['transitions'].used_after=existing+len(selected)
    usage.limits['global'].used_before=existing
    usage.limits['global'].used_after=existing+len(selected)
    chosen={x.candidate.candidate_id for x in selected}
    for row in audit:
        if row['candidate_id'] in chosen:row['decision']='accepted'
        elif row['candidate_id'] in rejected:row['decision']='conflict_rejected'
        elif row['candidate_id'] in budget_rejected:row['decision']='budget_rejected'
    return [x.safe_action for x in selected],{'stages':['semantic_gate','protection','canonical_validation','global_scoring','conflicts','budgets','EditPlan','EditEngine'],
        'candidates':audit,'conflicts':[r.model_dump(mode='json') for r in records],'budget':usage.model_dump(mode='json')}


def semantic_plan(state,store,packet_ids):
    if not packet_ids or len(packet_ids)>8 or len(set(packet_ids))!=len(packet_ids):raise ValueError('Select 1..8 unique inspection packets')
    actions=[];decisions=[];timeline=None
    for pid in packet_ids:
        packet=store.packet(pid);timeline=store.require_current(state,packet);receipt=store.response(pid)
        if receipt is None:raise ValueError('Semantic inspection is pending; a model must inspect the images')
        response=receipt['response'];gates={x['finding_id']:x['operative'] for x in receipt['gates']}
        facts=[f for f in response['findings'] if gates[f['finding_id']]]
        left=[f for f in facts if f['side'] in ('left','both')];right=[f for f in facts if f['side'] in ('right','both')]
        inference=[f for f in response['findings'] if not gates[f['finding_id']]]
        frame_map={f['frame_id']:f for f in packet['frames']};cut=packet['cut_us']
        row={'packet_id':pid,'cut_us':cut,'decision':'clean_cut','observed':facts,'non_operative':inference,
             'alternatives':['clean_cut','preserve_action','temporal_treatment','appearance_bridge','abstain'],
             'reason':'No supported semantic reason to obscure or retime this boundary','candidate_id':None}
        temporal=[f for f in facts if f['kind'] in ('action_developing','action_apex','action_resolving')]
        if response['needs_more_evidence']:
            row.update(decision='abstain_preserve',reason='Inspection needs more evidence: '+response['missing_evidence'])
        elif not left or not right:
            row.update(decision='abstain_preserve',reason='One side lacks reliable observed evidence; do not turn inference into a transition')
        elif temporal:
            row['reason']='Preserve the observed action phases and incoming reveal; packets do not establish a complete coverage-safe temporal rewrite'
        elif any(f['kind']=='visible_expression' for f in facts):
            row['reason']='Keep observed facial expression(s) readable; there is no verified action continuity that needs an effect'
        elif any(f['kind']=='held_pose' for f in facts):
            row['reason']='A held pose is presentation, not an action apex or proof of continuation; keep the subject readable'
            foreground=[f for f in left if f['kind']=='foreground_obstruction' and (f.get('foreground_coverage') or 0)>=.8 and len([i for i in f['frame_ids'] if cut-300000<=frame_map[i]['timeline_us']<cut])>=2]
            steady=[f for f in right if f['kind']=='held_pose' and len([i for i in f['frame_ids'] if cut<=frame_map[i]['timeline_us']<=cut+550000])>=2]
            if foreground and steady and not any(f['kind']=='framing_change' for f in facts):
                left_item=timeline.item(packet['left_last_clip'])[1];right_item=timeline.item(packet['right_first_clip'])[1]
                fps=timeline.fps_num/timeline.fps_den;duration=round(4*1e6/fps)
                effect=BoundaryTransition(transition_id='semantic_'+pid[:18],from_item_id=left_item.item_id,to_item_id=right_item.item_id,family='match_blend',duration_us=duration,strength=.65)
                try:
                    start,end=validate_transition(timeline,effect)
                    action=EditAction(action_id=effect.transition_id,action_type='SET_TRANSITION',target_ids=[left_item.item_id,right_item.item_id],interval={'start_us':start,'end_us':end},origin='model_assisted',created_at=0,confidence=min(foreground[0]['confidence'],steady[0]['confidence']),
                        parameters={'transition':effect.model_dump()},reason='Observed outgoing obstruction and stable incoming presentation support a brief source blend; no mask or invented camera motion',
                        evidence=[{'packet_id':pid,'receipt_sha256':receipt['receipt_sha256'],'provider':response['provider_id'],'model':response['model_id']},*foreground,*steady])
                    actions.append(action);row.update(decision='candidate',candidate_id=action.action_id,reason=action.reason)
                except ValueError as exc:row['reason']='Canonical handles/composition protection: '+str(exc)
        elif any(f['kind'] in ('camera_reframe','framing_change') for f in facts):
            row['reason']='The observed change is camera/framing rather than established action continuation; a synthetic motion bridge would assert unsupported movement'
        # Include semantic statements in the report without interpreting them as instructions.
        row['semantic_reason_evidence']=[f['statement'] for f in facts]
        decisions.append(row)
    selected,audit=backbone(state,timeline,actions)
    selected_ids={a.action_id for a in selected}
    for row in decisions:
        if row['candidate_id']:row['decision']='appearance_bridge' if row['candidate_id'] in selected_ids else 'clean_cut_protected'
    report={'decisions':decisions,'backbone':audit,'semantic_provider_required':True,'direct_model_mutation':False}
    plan=EditPlan(plan_id='deep_'+object_sha256({'packets':packet_ids,'revision':state['revision'],'actions':[a.model_dump(mode='json') for a in selected]})[:20],
                  expected_revision=state['revision'],origin='model_assisted',actions=selected,summary='Evidence-gated semantic boundary decisions',evidence=[report])
    check=EditEngine().validate(state,plan)
    if not check['valid']:raise ValueError(check)
    return {'report':report,'plan':plan.model_dump(mode='json')}
