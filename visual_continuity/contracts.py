from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from temporal_masking.transition import TransitionMaskBinding

class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

class Actor(Strict):
    kind: Literal['human', 'attached_agent']
    name: str = Field(min_length=1, max_length=150)

class Prepare(Strict):
    expected_revision: int = Field(ge=1)
    from_item_id: str = Field(min_length=1, max_length=200)
    to_item_id: str = Field(min_length=1, max_length=200)
    brief: str = Field(min_length=10, max_length=3000)
    music_context: str = Field(default='', max_length=1500)

class Candidate(Strict):
    expected_revision: int = Field(ge=1)
    actor: Actor
    kind: Literal['clean_cut', 'composition_match_cut', 'motion_bridge', 'occlusion_reveal']
    rationale: str = Field(min_length=30, max_length=3000)
    why_not_cut: str = Field(default='', max_length=1500)
    examined_images: list[str] = Field(min_length=2, max_length=30)
    uncertainties: list[str] = Field(default_factory=list, max_length=12)
    duration_us: int = Field(default=400_000, ge=100_000, le=1_500_000)
    strength: float = Field(default=.25, ge=0, le=.35)
    mask_binding: TransitionMaskBinding | None = None

class Acceptance(Strict):
    expected_revision: int = Field(ge=1)
    actor: Actor
    original_receipt: str = Field(pattern=r'^[0-9a-f]{64}$')
    proposed_receipt: str = Field(pattern=r'^[0-9a-f]{64}$')
    full_motion_reviewed: bool
    assessment: str = Field(min_length=30, max_length=3000)
