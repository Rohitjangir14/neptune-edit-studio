"""Bounded finishing tools on the existing Reel review, not an autonomous editor."""
from typing import Literal
from pydantic import Field, model_validator
from color_vnext.contracts import Strict
from color_vnext.look_contracts import LookDevelopment
from editing_core.models import Transform
from typography_intelligence.director import Alternative, Review,Region
from .contracts import Actor
from .reel_contracts import ReelColor
from .finish_audio import AudioCue
from .color_identity import ColorIdentity, validate_identity
from color_vnext.progression import LookProgression

class FinishRequest(Strict):
    expected_revision:int=Field(ge=1)
    brief:str=Field(min_length=10,max_length=3000)

class FinishShot(Strict):
    clip_id:str
    image_ids:list[str]=Field(min_length=1,max_length=20)
    reason:str=Field(min_length=20,max_length=1500)
    color:ReelColor|None=None
    shared_amount:float=Field(default=1,ge=0,le=1)
    inherit_shared:bool=False
    color_exception:str=Field(default='',max_length=1500)
    transform:Transform|None=None

class FinishType(Alternative):
    source_item_ids:list[str]=Field(min_length=1,max_length=12)

class FinishCue(AudioCue):
    """The same strict audio interval/rights/cut contract, before expensive design."""

class FinishProposal(Strict):
    expected_revision:int=Field(ge=1)
    actor:Actor
    rationale:str=Field(min_length=30,max_length=4000)
    shared_look:LookDevelopment|None=None
    color_identity:ColorIdentity|None=None
    progression:LookProgression|None=None
    shots:list[FinishShot]=Field(min_length=1,max_length=24)
    typography:list[FinishType]=Field(default_factory=list,max_length=12)
    cues:list[FinishCue]=Field(default_factory=list,max_length=8)
    uncertainties:list[str]=Field(default_factory=list,max_length=20)
    revision_reason:str=Field(default='',max_length=2500)

    @model_validator(mode='after')
    def coherent_identity(self):
        validate_identity(self)
        return self

class FinishColorReview(Strict):
    identity_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')
    rendered_hashes:dict[str,str]=Field(min_length=1,max_length=72)
    assessment:str=Field(min_length=30,max_length=5000)

class FinishRender(Strict):
    expected_revision:int=Field(ge=1)
    actor:Actor
    assessment:str=Field(min_length=30,max_length=5000)
    typography_review:Review|None=None
    color_review:FinishColorReview|None=None

class FinishSelections(Strict):
    expected_revision:int=Field(ge=1)
    actor:Actor
    assessment:str=Field(min_length=30,max_length=5000)
    color_review:FinishColorReview|None=None
    inspected_samples:list[str]=Field(default_factory=list,max_length=120)
    concept_criticism:dict[str,str]=Field(default_factory=dict)
    preferences:list['FinishPreference']=Field(default_factory=list,max_length=8)
    semantic_interval_reviewed:bool=False
    regions:list[Region]=Field(default_factory=list,max_length=100)

class FinishPreference(Strict):
    start_us:int=Field(ge=0)
    end_us:int=Field(gt=0)
    preference:list[str]=Field(min_length=1,max_length=20)
    assessment:str=Field(min_length=30,max_length=1500)

FinishSelections.model_rebuild()
