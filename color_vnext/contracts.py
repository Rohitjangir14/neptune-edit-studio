"""Versioned, source-bound controls; evidence claims are not detector output."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

class Technical(Strict):
    exposure_ev: float = Field(default=0, ge=-1, le=1)
    red_gain: float = Field(default=1, ge=.8, le=1.25)
    blue_gain: float = Field(default=1, ge=.8, le=1.25)
    black_point: float = Field(default=0, ge=0, le=.18)
    white_point: float = Field(default=1, ge=.82, le=1)
    # Interpretation is explicit even when a reviewed SDR assumption is needed.
    interpretation: Literal['metadata_sdr', 'reviewed_sdr_assumption'] = 'metadata_sdr'
    reason: str = Field(default='', max_length=2000)

class Creative(Strict):
    contrast: float = Field(default=0, ge=0, le=.65)
    density: float = Field(default=0, ge=-.10, le=.10)
    chroma: float = Field(default=0, ge=-.25, le=1.2)
    warmth: float = Field(default=0, ge=-.035, le=.035)
    tint: float = Field(default=0, ge=-.025, le=.025)
    shadow_cool: float = Field(default=0, ge=0, le=.025)
    highlight_softness: float = Field(default=0, ge=0, le=1)
    reason: str = Field(default='', max_length=2000)

class MaskBinding(Strict):
    manifest_uri: str = Field(min_length=1, max_length=1500)
    manifest_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    evidence_id: str = Field(pattern=r'^[a-f0-9]{64}$')
    identity_id: str = Field(min_length=1, max_length=150)
    source_media_id: str = Field(min_length=1, max_length=150)
    source_in_us: int = Field(ge=0)
    source_out_us: int = Field(gt=0)
    reviewed_adjustment: bool = False
    full_motion_reviewed: bool = False
    @model_validator(mode='after')
    def interval(self):
        if self.source_out_us <= self.source_in_us: raise ValueError('Empty source mask interval')
        return self

class Local(Strict):
    region: str = Field(min_length=1, max_length=200)
    mask: MaskBinding
    side: Literal['inside', 'outside'] = 'inside'
    preserve_chroma: float = Field(default=0, ge=0, le=1)
    exposure_ev: float = Field(default=0, ge=-.5, le=.5)
    chroma: float = Field(default=0, ge=-.3, le=.3)
    warmth: float = Field(default=0, ge=-.02, le=.02)
    reason: str = Field(min_length=1, max_length=2000)

from .look_contracts import LookDevelopment

class Stack(Strict):
    version: Literal['perceptual-color-vnext-1'] = 'perceptual-color-vnext-1'
    development: LookDevelopment | None = None
    technical: Technical = Field(default_factory=Technical)
    creative: Creative = Field(default_factory=Creative)
    locals: list[Local] = Field(default_factory=list, max_length=4)
    finishing: 'Finishing' = Field(default_factory=lambda: Finishing())
    provenance: dict = Field(default_factory=dict)

class Finishing(Strict):
    """Highlight-only light scatter; never a face/skin blur or motion effect."""
    bloom: float = Field(default=0, ge=0, le=.25)
    radius: float = Field(default=.012, ge=.003, le=.025)
    threshold: float = Field(default=.78, ge=.65, le=.98)
    reason: str = Field(default='', max_length=2000)

class Patch(Strict):
    """Reviewed source-coordinate patch. Video patches are sampled evidence, not tracking."""
    sample_index: int = Field(ge=0, le=8)
    box: tuple[float, float, float, float]
    purpose: Literal['neutral', 'skin', 'product', 'foliage', 'sky', 'black', 'face']
    confidence: float = Field(ge=0, le=1)
    note: str = Field(min_length=1, max_length=1000)
    reference_id: str = Field(default='', max_length=100)
    @model_validator(mode='after')
    def bounds(self):
        x,y,r,b=self.box
        if not all(0<=v<=1 for v in self.box) or r<=x or b<=y: raise ValueError('Invalid source patch')
        return self

class Observation(Strict):
    evidence_key: str = Field(pattern=r'^[a-f0-9]{64}$')
    observer: str = Field(min_length=1, max_length=200)
    role: Literal['visual_agent', 'user']
    seen_samples: list[int] = Field(min_length=1, max_length=9)
    description: str = Field(min_length=15, max_length=3000)
    lighting: Literal['neutral_daylight','overcast','warm_indoor','golden_hour','mixed','colored_stage','neon','night','unknown']
    intent: Literal['natural','high_key','low_key','silhouette','stylized','uncertain'] = 'uncertain'
    scene_id: str = Field(default='', max_length=100)
    setup_id: str = Field(default='', max_length=100)
    subject_id: str = Field(default='', max_length=100)
    baseline_issue: Literal['none','cast','underexposure','overexposure','compressed_sdr','uncertain'] = 'uncertain'
    confidence: float = Field(ge=0, le=1)
    assumed_sdr: bool = False
    patches: list[Patch] = Field(default_factory=list, max_length=24)
    masks: list[MaskBinding] = Field(default_factory=list, max_length=4)
    protected_regions: list[str] = Field(default_factory=list, max_length=12)

class Direction(Strict):
    """Continuous taste axes; names are explanatory, not preset lookup keys."""
    mode: Literal['natural_professional','creative_cinematic'] = 'natural_professional'
    development: LookDevelopment | None = None
    name: str = Field(min_length=1, max_length=100)
    contrast: float = Field(default=.5, ge=0, le=1)
    density: float = Field(default=0, ge=-1, le=1)
    richness: float = Field(default=.4, ge=-1, le=1)
    warmth: float = Field(default=0, ge=-1, le=1)
    tint: float = Field(default=0, ge=-1, le=1)
    separation: float = Field(default=0, ge=0, le=1)
    subject_presence: float = Field(default=0, ge=0, le=1)
    subject_participation: float = Field(default=0, ge=0, le=1)
    bloom: float = Field(default=0, ge=0, le=1)
    rationale: str = Field(min_length=15, max_length=2000)

class Issue(Strict):
    kind: Literal['skin_cast','neutral_cast','product_cast','clipping','crushing','saturation','mask_boundary','shot_mismatch','lighting_intent','exposure','excessive_glow','texture_loss','taste','other']
    severity: Literal['notice','repair','reject']
    sample_indices: list[int] = Field(min_length=1, max_length=9)
    region: str = Field(min_length=1, max_length=200)
    finding: str = Field(min_length=15, max_length=2000)

class Critique(Strict):
    candidate_key: str = Field(pattern=r'^[a-f0-9]{64}$')
    rendered_hashes: list[str] = Field(min_length=1, max_length=9)
    reviewer: str = Field(min_length=1, max_length=200)
    role: Literal['visual_agent','user']
    decision: Literal['USE','ADJUST','PRESERVE','ABSTAIN']
    issues: list[Issue] = Field(default_factory=list, max_length=20)
    assessment: str = Field(min_length=30, max_length=5000)
    # A still review must not certify motion it did not inspect.
    full_motion_reviewed: bool = False
    motion_review_sha256: str | None = Field(default=None,pattern=r'^[a-f0-9]{64}$')
