"""Portable perception contracts. All coordinates/PTS refer to the source image.

Occupancy, alpha, model confidence and editorial permission are distinct. No
timeline revision, typography, grade or audio belongs in the inference request.
"""
from __future__ import annotations
from fractions import Fraction
from typing import Literal
from pathlib import PurePosixPath
from pydantic import BaseModel,ConfigDict,Field,model_validator
from performance_pipeline.cache import key

class Contract(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)

class Point(Contract):
    x:float=Field(ge=0,le=1)
    y:float=Field(ge=0,le=1)
    foreground:bool=True

class Target(Contract):
    target_id:str=Field(min_length=1,max_length=80,pattern=r'^[a-zA-Z0-9_-]+$')
    description:str=Field(min_length=1,max_length=500)
    semantic_kind:str=Field(default='object',max_length=80)
    # Semantics are a prompt claim, not an installed text-prompt detector.
    prompt_origin:Literal['user','visual_agent']
    points:list[Point]=Field(default_factory=list,max_length=32)
    box:tuple[float,float,float,float]|None=None
    @model_validator(mode='after')
    def valid(self):
        if self.box is not None:
            x0,y0,x1,y1=self.box
            if not 0<=x0<x1<=1 or not 0<=y0<y1<=1:raise ValueError('Invalid normalized prompt box')
        if self.box is None and not any(p.foreground for p in self.points):raise ValueError('A positive source point or box is required')
        return self

class Request(Contract):
    source_media_id:str=Field(min_length=1,max_length=200)
    source_sha256:str=Field(pattern=r'^[0-9a-f]{64}$')
    first_frame:int=Field(default=0,ge=0)
    last_frame:int=Field(default=0,ge=0)
    targets:list[Target]=Field(min_length=1,max_length=4)
    provider:Literal['sam2.1-tiny','efficienttam-tiny-512']='sam2.1-tiny'
    refinement:Literal['none','vitmatte-small']='vitmatte-small'
    max_side:int=Field(default=1024,ge=256,le=1280)
    device:Literal['cpu','cuda']='cpu'
    @model_validator(mode='after')
    def valid(self):
        if self.last_frame<self.first_frame or self.last_frame-self.first_frame>=1200:raise ValueError('Request must contain 1–1200 consecutive source frames')
        if len({t.target_id for t in self.targets})!=len(self.targets):raise ValueError('Duplicate target identity')
        return self

class Quality(Contract):
    decision:Literal['USE','ADJUST','ABSTAIN']
    identity:Literal['visible','uncertain','lost']
    reasons:list[str]
    measurements:dict[str,float|bool|None]
    # Heuristic observations are not calibrated probabilities or ground truth.
    method:str='component-gates-v1'

class Frame(Contract):
    index:int=Field(ge=0)
    pts_num:int=Field(ge=0)
    pts_den:int=Field(gt=0)
    alpha_file:str
    alpha_sha256:str=Field(pattern=r'^[0-9a-f]{64}$')
    occupancy_file:str
    occupancy_sha256:str=Field(pattern=r'^[0-9a-f]{64}$')
    bounds:tuple[float,float,float,float]|None
    centroid:tuple[float,float]|None
    quality:Quality
    @model_validator(mode='after')
    def paths(self):
        for name in (self.alpha_file,self.occupancy_file):
            p=PurePosixPath(name)
            if p.is_absolute() or '..' in p.parts or '\\' in name or ':' in name or p.suffix!='.png':raise ValueError('Mask path must be a relative PNG inside evidence')
        return self
    @property
    def pts(self):return Fraction(self.pts_num,self.pts_den)

class ObjectEvidence(Contract):
    identity_id:str
    target:Target
    frames:list[Frame]=Field(min_length=1,max_length=1200)
    @model_validator(mode='after')
    def timing(self):
        if any(b.index!=a.index+1 or b.pts<=a.pts for a,b in zip(self.frames,self.frames[1:])):raise ValueError('Evidence must contain consecutive ordered source frames/PTS')
        return self

class Evidence(Contract):
    format:Literal['neptune-source-masks-v1']='neptune-source-masks-v1'
    evidence_id:str=Field(pattern=r'^[0-9a-f]{64}$')
    request:Request
    source_width:int=Field(gt=0)
    source_height:int=Field(gt=0)
    mask_width:int=Field(gt=0,le=1280)
    mask_height:int=Field(gt=0,le=1280)
    still:bool
    provider_fingerprint:dict
    objects:list[ObjectEvidence]=Field(min_length=1,max_length=4)
    metrics:dict
    limitations:list[str]
    @model_validator(mode='after')
    def complete(self):
        if [o.target for o in self.objects]!=self.request.targets:raise ValueError('Evidence target/prompt mismatch')
        expected=list(range(self.request.first_frame,self.request.last_frame+1))
        for obj in self.objects:
            if [f.index for f in obj.frames]!=expected:raise ValueError('Incomplete source frame coverage')
        if self.still and expected!=[0]:raise ValueError('Still evidence has exactly one source frame')
        return self

def identity_id(source_sha256,target_id):return key(['source-object-v1',source_sha256,target_id])
def evidence_key(request,fingerprint):return key(['source-masks-v1',request.model_dump(mode='json'),fingerprint])
