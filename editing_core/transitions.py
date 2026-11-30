"""Boundary-anchored composition transitions; no independent timeline or renderer."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from temporal_masking.transition import TransitionMaskBinding

class BoundaryTransition(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    transition_id:str
    from_item_id:str
    to_item_id:str
    family:Literal['directional_bridge','match_blend','light_bridge','occlusion_reveal']
    duration_us:int=Field(gt=0,le=1_500_000)
    direction_x:float=Field(default=0,ge=-1,le=1)
    direction_y:float=Field(default=0,ge=-1,le=1)
    strength:float=Field(default=.25,ge=0,le=1)
    enabled:bool=True
    locked:bool=False
    provenance:dict=Field(default_factory=dict)
    mask_binding:TransitionMaskBinding|None=None

    @model_validator(mode='after')
    def validate_family_controls(self):
        if self.family=='occlusion_reveal':
            if self.mask_binding is None:
                raise ValueError('Foreground reveal requires reviewed source-bound mask evidence')
        else:
            if self.duration_us>800_000:
                raise ValueError('Existing transition families are limited to 800 milliseconds')
            if self.mask_binding is not None:
                raise ValueError('Mask binding is only supported by foreground reveal transitions')
        return self


def transition_interval(timeline,transition):
    left=timeline.item(transition.from_item_id)[1];right=timeline.item(transition.to_item_id)[1]
    cut=right.timeline_start_us
    return cut-transition.duration_us//2,cut+(transition.duration_us-transition.duration_us//2),left,right


def validate_transition(timeline,transition):
    start,end,left,right=transition_interval(timeline,transition)
    video=timeline.track('video').items
    if left not in video or right not in video or not left.enabled or not right.enabled:
        raise ValueError('Transitions require two enabled primary video clips')
    if left.timeline_end_us!=right.timeline_start_us:
        raise ValueError('Transition clips must meet at one cut')
    if start<left.timeline_start_us or end>right.timeline_end_us:
        raise ValueError('Transition is longer than its neighboring shot intervals')
    for clip in (left,right):
        first=clip.source_in_us+round((start-clip.timeline_start_us)*clip.speed_num/clip.speed_den)
        last=clip.source_in_us+round((end-clip.timeline_start_us)*clip.speed_num/clip.speed_den)
        if first<0 or last>timeline.media[clip.media_id].duration_us:
            raise ValueError('Insufficient real source handles for transition; no frozen or fabricated frames')
    for layer in timeline.composition.layers:
        if layer.enabled and layer.layer_type.value=='VIDEO_LAYER' and layer.timeline_start_us<end and layer.timeline_end_us>start:
            raise ValueError('Transition conflicts with an existing primary composition/camera layer')
    if transition.family=='occlusion_reveal':
        for layer in timeline.composition.layers:
            if layer.enabled and layer.timeline_start_us<end and layer.timeline_end_us>start and layer.content.get('source_mask_v1',{}).get('mode')=='same_source_occlusion':
                raise ValueError('Foreground reveal conflicts with existing same-source occlusion; review the full layer relationship separately')
        from temporal_masking.transition import validate_transition_binding
        validate_transition_binding(timeline,transition)
    return start,end


def reconcile_transitions(after,before):
    """Retain only the original boundary; split descendants bind by source edge.

    Effects invalidated by a topology edit are removed in the same undoable
    transaction. Locked effects are rejected by the shared lock guard.
    """
    previous={c.item_id:c for c in before.track('video').items}
    current={c.item_id:c for c in after.track('video').items}
    retained=[]
    for effect in after.composition.transitions:
        effect=effect.model_copy(deep=True)
        for field,edge in [('from_item_id','source_out_us'),('to_item_id','source_in_us')]:
            identity=getattr(effect,field)
            if identity in current:continue
            old=previous.get(identity)
            if old:
                matches=[c for c in current.values() if c.media_id==old.media_id and getattr(c,edge)==getattr(old,edge)
                         and c.item_id.startswith(old.item_id+'_')]
                if len(matches)==1:setattr(effect,field,matches[0].item_id)
        try:validate_transition(after,effect)
        except (KeyError,ValueError):continue
        retained.append(effect)
    after.composition.transitions=retained
