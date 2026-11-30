"""Explicit reviewed occlusion intent -> protections -> canonical EditPlan.

This adapter does not choose text, style, placement, subject or a reveal effect.
It attaches reviewed source evidence to already editable graphics/text.
"""
from pathlib import Path
from typing import Literal
from pydantic import Field
from .contracts import Contract
from .store import EvidenceReader
from editing_core.adapters import legacy_state_to_timeline
from editing_core.actions import EditAction,EditPlan
from editing_core.engine import EditEngine
from editing_core.provenance import content_sha256,object_sha256
from editing_knowledge_base.protection_rules import ProtectionPipeline,ProtectionRuleRegistry,RuleOutcome

class Review(Contract):
    expected_revision:int=Field(ge=1)
    evidence_id:str=Field(pattern=r'^[0-9a-f]{64}$')
    evidence_sha256:str=Field(pattern=r'^[0-9a-f]{64}$')
    identity_id:str
    start_us:int=Field(ge=0)
    end_us:int=Field(gt=0)
    behind_layer_ids:list[str]=Field(min_length=1,max_length=20)
    decision:Literal['USE','ADJUST','ABSTAIN']
    reason:str=Field(min_length=20,max_length=2000)
    why_not_omit:str=Field(min_length=20,max_length=1000)
    edge_assessment:str=Field(min_length=20,max_length=1000)
    readability_assessment:str=Field(min_length=20,max_length=1000)
    inspected_source_frames:list[int]=Field(min_length=1,max_length=1200)
    full_motion_reviewed:bool=False
    accept_adjustment:bool=False

def occlusion_action(state,evidence_path,review,resolve,*,diagnostic=False):
    """Diagnostic mode is internal to real-media QA, never autonomous selection."""
    review=Review.model_validate(review);tl=legacy_state_to_timeline(state)
    if state['revision']!=review.expected_revision:raise ValueError('Stale review revision')
    if review.end_us<=review.start_us or review.end_us>tl.duration_us:raise ValueError('Invalid reviewed timeline interval')
    reader=EvidenceReader(resolve(str(evidence_path))).validate();e=reader.evidence
    if (reader.manifest_sha,e.evidence_id)!=(review.evidence_sha256,review.evidence_id):raise ValueError('Review evidence changed')
    obj=next((o for o in e.objects if o.identity_id==review.identity_id),None)
    if obj is None:raise ValueError('Unrelated mask identity')
    if len(set(review.inspected_source_frames))!=len(review.inspected_source_frames) or not set(review.inspected_source_frames)<={f.index for f in obj.frames}:raise ValueError('Invalid mask inspection references')
    if not e.still and not review.full_motion_reviewed and not diagnostic:raise ValueError('Moving occlusion needs full-interval visual review')
    layers=[tl.composition.layer(i) for i in review.behind_layer_ids]
    if len(set(review.behind_layer_ids))!=len(layers):raise ValueError('Duplicate behind-layer references')
    if any(l.layer_type.value not in ('TEXT_LAYER','GRAPHIC_LAYER') for l in layers):raise ValueError('Occlusion attaches to existing text/graphics only')
    if any(l.locked or not l.enabled or l.timeline_start_us>review.start_us or l.timeline_end_us<review.end_us for l in layers):raise ValueError('Behind layers are locked, disabled or outside the interval')
    if review.decision=='ABSTAIN':return None,{'decision':'ABSTAIN','reason':review.reason}
    media=tl.media.get(e.request.source_media_id)
    if not media or content_sha256(resolve(media.resolver_uri))!=e.request.source_sha256:raise ValueError('Source content/registration changed')
    from editing_core.source_clock import presentation_index,frame_at
    stamps=None if e.still else presentation_index(resolve(media.resolver_uri))
    from editing_core.timebase import output_frame_time_us,output_frame_count
    used=set()
    for i in range(output_frame_count(tl.duration_us,tl.fps_num,tl.fps_den)):
        timestamp=output_frame_time_us(i,tl.fps_num,tl.fps_den)
        if not review.start_us<=timestamp<review.end_us:continue
        mapping=tl.map_output_to_source(timestamp)
        if not mapping or mapping['media_id']!=e.request.source_media_id:raise ValueError('Occlusion interval crosses a different source or gap')
        clip=tl.item(mapping['clip_id'])[1]
        if clip.locked or tl.track('video').locked:raise ValueError('Source timeline is protected')
        index=0 if e.still else frame_at(stamps,mapping['source_us']);used.add(index)
        if index<e.request.first_frame or index>e.request.last_frame:raise ValueError('Evidence does not cover all output source samples')
    if not used:raise ValueError('No output frames in the selected interval')
    selected=[f for f in obj.frames if f.index in used]
    if not diagnostic:
        if any(f.quality.decision=='ABSTAIN' for f in selected):return None,{'decision':'ABSTAIN','reason':'Unreliable source identity in reviewed interval'}
        if any(f.quality.decision=='ADJUST' for f in selected) and not review.accept_adjustment:return None,{'decision':'ADJUST','reason':'Explicit visual refinement acceptance required'}
    from editing_core.transitions import transition_interval
    if any(t.enabled and transition_interval(tl,t)[0]<review.end_us and transition_interval(tl,t)[1]>review.start_us for t in tl.composition.transitions):raise ValueError('Two-source transition occlusion requires separate evidence review')
    z=max(l.z_order for l in layers)+1
    if any(l.enabled and l.layer_id not in review.behind_layer_ids and l.timeline_start_us<review.end_us and l.timeline_end_us>review.start_us and l.z_order<z for l in tl.composition.layers):raise ValueError('Occluder would cover additional unreviewed layers; review the full layer relationship')
    lid='occlusion_'+object_sha256(review.model_dump(mode='json'))[:20]
    # Existing DerivedVisualAsset format carries a manifest, not a second layer
    # hierarchy. Source times remain source times through ripple/split edits.
    source_end=(round(stamps[e.request.last_frame+1]*1000000) if not e.still and e.request.last_frame+1<len(stamps) else max(1,media.duration_us))
    if e.still:source_end=max(source_end,max(c.source_out_us or 1 for t in tl.tracks for c in t.items if c.media_id==e.request.source_media_id))
    derived=dict(derived_asset_id=lid+'_asset',source_media_id=e.request.source_media_id,source_start_us=round(obj.frames[0].pts*1000000),source_end_us=source_end,matte_reference=str(evidence_path).replace('\\','/'),generation_method='neptune-temporal-masking-v1',confidence=1.0 if all(f.quality.decision=='USE' for f in selected) else 0.0,quality_status='READY' if all(f.quality.decision=='USE' for f in selected) else 'PARTIAL',warnings=['Human diagnostic; not creative acceptance'] if diagnostic else [],provenance={'evidence_id':e.evidence_id,'identity_id':obj.identity_id,'confidence_meaning':'compatibility gate only; see multi-component frame evidence'})
    layer=dict(layer_id=lid,layer_type='DERIVED_VISUAL_LAYER',derived_asset_id=derived['derived_asset_id'],source_media_id=e.request.source_media_id,timeline_start_us=review.start_us,timeline_end_us=review.end_us,z_order=z,content={'source_mask_v1':{'mode':'same_source_occlusion','identity_id':obj.identity_id,'evidence_id':e.evidence_id,'evidence_sha256':reader.manifest_sha,'diagnostic_review':diagnostic,'reviewed_adjustment':review.accept_adjustment,'behind_layer_ids':review.behind_layer_ids}},provenance={'review':review.model_dump(mode='json')})
    action=EditAction(action_id=lid,action_type='ADD_COMPOSITION_LAYER',target_ids=review.behind_layer_ids,interval={'start_us':review.start_us,'end_us':review.end_us},parameters={'layer':layer,'derived_asset':derived},origin='model_assisted',reason=review.reason,created_at=0,evidence=[{'perception':e.evidence_id,'review':review.model_dump(mode='json')}])
    return action,{'decision':'DIAGNOSTIC' if diagnostic else review.decision,'source_frames':sorted(used),'quality_counts':{s:sum(f.quality.decision==s for f in selected) for s in ('USE','ADJUST','ABSTAIN')}}

def plan(state,evidence_path,review,resolve):
    action,report=occlusion_action(state,evidence_path,review,resolve)
    actions=[]
    if action:
        registry=ProtectionRuleRegistry()
        for name in ('protection.locked_edits','protection.missing_analysis'):
            registry.rules[name].applicable_actions=list(set(registry.rules[name].applicable_actions+['ADD_COMPOSITION_LAYER']))
        protection=ProtectionPipeline(registry).evaluate(legacy_state_to_timeline(state),[action],{}).decisions[0]
        report['protection']=protection.model_dump(mode='json')
        if protection.outcome not in (RuleOutcome.REJECT,RuleOutcome.ABSTAIN):actions=[protection.resolved_action]
    result=EditPlan(expected_revision=state['revision'],actions=actions,origin='model_assisted',summary='Reviewed source-bound foreground occlusion of existing editable layers',evidence=[report])
    validation=EditEngine().validate(state,result)
    if not validation['valid']:raise ValueError(validation)
    return {'plan':result.model_dump(mode='json'),'report':report,'boundary':'Explicit creative review -> Protection -> canonical validation -> EditPlan -> existing EditEngine apply; no automatic effect selection'}
