"""Sequence Color V1: editable SDR primary and creative parameters."""
from typing import Literal
from pydantic import BaseModel,ConfigDict,Field,model_validator,model_serializer
from core_contracts import ColorSourceProfile
from color_vnext.contracts import Stack
from color_vnext.progression import LookProgression, active, validate_music
class Grade(BaseModel):
 model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
 version:Literal['sequence-color-v1']='sequence-color-v1'
 enabled:bool=True
 strength:float=Field(default=1,ge=0,le=1)
 manual:bool=False
 source_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')
 profile:ColorSourceProfile
 exposure:float=Field(default=0,ge=-1,le=1)
 black:float=Field(default=0,ge=0,le=.04)
 balance_r:float=Field(default=1,ge=.9,le=1.1)
 balance_b:float=Field(default=1,ge=.9,le=1.1)
 range_black:float=Field(default=0,ge=0,le=.18)
 range_white:float=Field(default=1,ge=.8,le=1)
 contrast:float=Field(default=0,ge=0,le=1.5)
 midtone:float=Field(default=0,ge=-.15,le=.28)
 richness:float=Field(default=0,ge=0,le=.3)
 shoulder:float=Field(default=0,ge=0,le=1)
 shadow_tone:float=Field(default=0,ge=0,le=.02)
 group_id:str=''
 look:str='neutral'
 evidence:dict=Field(default_factory=dict)
 vnext:Stack|None=None
 progression:LookProgression|None=None

 @model_serializer(mode='wrap')
 def serialize_optional_progression(self,handler):
  value=handler(self)
  if self.progression is None:value.pop('progression',None)
  return value

 @model_validator(mode='before')
 @classmethod
 def strict_vnext_profile(cls,data):
  if isinstance(data,dict) and data.get('vnext') is not None and isinstance(data.get('profile'),dict):
   if set(data['profile'])-set(ColorSourceProfile.model_fields)-{'range'}:raise ValueError('Unknown VNext source profile fields')
  return data

 @model_validator(mode='after')
 def validate_vnext(self):
  if active(self.progression) and (self.vnext is None or self.vnext.development is None or self.vnext.development.amount==0):
   raise ValueError('Active progression requires an authored VNext look')
  if self.vnext is not None:
   from color_vnext.source import validate_profile
   validate_profile(self.profile,self.vnext.technical.interpretation)
   defaults={'exposure':0,'black':0,'balance_r':1,'balance_b':1,'range_black':0,'range_white':1,'contrast':0,'midtone':0,'richness':0,'shoulder':0,'shadow_tone':0}
   if any(getattr(self,k)!=v for k,v in defaults.items()):raise ValueError('VNext stages cannot be stacked with implicit V1 controls')
  return self


def set_grade(timeline,action):
 from editing_core.engine import PlanApplyError
 if not action.target_ids:raise PlanApplyError('Sequence color requires target video clips')
 if set(action.parameters)-{'grade'}:raise PlanApplyError('Only grade is accepted')
 raw=action.parameters.get('grade');grade=Grade.model_validate(raw) if raw is not None else None
 if grade is not None and grade.enabled and grade.strength>0:validate_music(timeline,grade.progression)
 for identity in action.target_ids:
  try:track,item=timeline.item(identity)
  except KeyError as exc:raise PlanApplyError("Unknown sequence color target") from exc
  if track.kind!='video':raise PlanApplyError('Sequence color targets primary video only')
  if track.locked or item.locked:raise PlanApplyError('Track or colour target is locked',code='locked_target')
  if action.origin.value!='user' and item.properties.get('sequence_color',{}).get('manual'):
   raise PlanApplyError('Automatic colour cannot replace a manual grade',code='manual_grade_protected')
  if grade is not None:
   for layer in timeline.composition.layers:
    if layer.enabled and layer.layer_type.value=='VIDEO_LAYER' and layer.timeline_start_us<item.timeline_end_us and layer.timeline_end_us>item.timeline_start_us and layer.source_media_id!=item.media_id:raise PlanApplyError('Sequence grade cannot silently skip a different primary composition source')
  if grade is None:item.properties.pop('sequence_color',None)
  else:
   value=grade.model_copy(deep=True)
   if action.origin.value=='user':value.manual=True
   item.properties['sequence_color']=value.model_dump(mode='json')


def validate_stack(state,timeline):
    for clip in timeline.track('video').items:
        raw=clip.properties.get('sequence_color')
        if raw and raw.get('enabled',True) and raw.get('strength',1)>0:
            grade=Grade.model_validate(raw);validate_music(timeline,grade.progression)
    normalized=any('source_normalization' in c.properties for c in timeline.track('video').items)
    if normalized and state.get('color_grading',{}).get('enabled'):
        raise ValueError('Source normalization and global legacy color cannot be stacked implicitly')
    if normalized and state.get('color_grading',{}).get('output_profile','sdr_rec709')!='sdr_rec709':
        raise ValueError('Decoded HLG source normalization requires SDR Rec.709 output tagging')
    active=any(c.properties.get('sequence_color',{}).get('enabled',False) and c.properties['sequence_color'].get('strength',1)>0 for c in timeline.track('video').items)
    if active and state.get('color_grading',{}).get('enabled'):
        raise ValueError('Global legacy color and Sequence Color cannot be stacked implicitly; bypass one explicitly')


def validate_composition(timeline):
    for clip in timeline.track('video').items:
        raw=clip.properties.get('sequence_color',{})
        if not raw.get('enabled',False) or raw.get('strength',1)==0:continue
        for layer in timeline.composition.layers:
            if layer.enabled and layer.layer_type.value=='VIDEO_LAYER' and layer.timeline_start_us<clip.timeline_end_us and layer.timeline_end_us>clip.timeline_start_us and layer.source_media_id!=clip.media_id:
                raise ValueError('Sequence grade cannot cover a different primary composition source; assign color at that source explicitly')
