"""Explicit human/attached review, using existing actors and finishing requests."""
from typing import Literal
from pydantic import Field
from color_vnext.contracts import Strict
from .contracts import Actor
from .finish_contracts import FinishProposal

class StyleObservation(Strict):
    clip_id:str=Field(min_length=1,max_length=200)
    image_ids:list[str]=Field(min_length=1,max_length=20)
    lighting:Literal['unknown','daylight','shade','sunset','night','intentionally_coloured']='unknown'
    group_id:str=Field(min_length=1,max_length=60,pattern=r'^[A-Za-z0-9_-]+$')
    hero:bool=False
    observation:str=Field(min_length=20,max_length=1500)
    technical_correction_verified:bool=False
    technical_evidence:str=Field(default='',max_length=1500)

class StyleRequest(Strict):
    expected_revision:int=Field(ge=1)
    actor:Actor
    intent:str=Field(min_length=10,max_length=3000)
    family:str=Field(min_length=1,max_length=80)
    preferred_style_ids:list[str]=Field(default_factory=list,max_length=3)
    observations:list[StyleObservation]=Field(min_length=1,max_length=24)
    samples_reviewed:bool=False
    colour_critical:bool=False
    essential_effects:list[str]=Field(default_factory=list,max_length=12)
    pace:Literal['preserve','gentle','balanced','energetic']='preserve'
    text_preference:Literal['preserve','none','sparse','reviewed_titles']='preserve'

class StyleCompile(Strict):
    expected_revision:int=Field(ge=1)
    recommendation_receipt:str=Field(pattern=r'^[a-f0-9]{64}$')
    style_id:str=Field(min_length=1,max_length=100)
    omitted_effects_acknowledged:bool=False
    controls_reviewed:bool=False
    proposal:FinishProposal

class StylePreference(Strict):
    expected_revision:int=Field(ge=1)
    recommendation_receipt:str=Field(pattern=r'^[a-f0-9]{64}$')
    actor:Actor
    style_id:str=Field(min_length=1,max_length=100)
    reason:str=Field(min_length=20,max_length=1500)
    permission:bool=False

class StyleReset(Strict):
    expected_revision:int=Field(ge=1)
