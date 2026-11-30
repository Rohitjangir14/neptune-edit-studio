"""Sequence extension of the Creative Director's trusted public tool boundary."""
import math
from typing import Literal
from pydantic import Field, field_validator, model_validator
from color_vnext.contracts import Strict, Technical, Creative, Finishing
from color_vnext.look_contracts import LookDevelopment
from .contracts import Actor
from editing_core.models import Transform


class ReviewedFraming(Strict):
    """An operator's static framing decision, using the existing clip transform.

    Automatic modes keep their existing transforms. An explicit manual transform
    must survive review/compilation unchanged; it is not a subject-tracking claim.
    """
    framing_mode: Literal['CONTAIN', 'COVER', 'MANUAL'] = 'CONTAIN'
    transform: Transform | None = None

    @field_validator('transform', mode='before')
    @classmethod
    def known_transform_fields(cls, value):
        if isinstance(value, dict) and set(value) - set(Transform.model_fields):
            raise ValueError('Reviewed framing supports only canonical Transform fields')
        return value

    @model_validator(mode='after')
    def explicit_manual(self):
        if self.framing_mode == 'MANUAL':
            if self.transform is None:
                raise ValueError('MANUAL framing requires an explicit canonical transform')
            values = [self.transform.scale, self.transform.x, self.transform.y]
            values.extend((self.transform.crop or {}).values())
            if any(not math.isfinite(value) for value in values):
                raise ValueError('Reviewed framing transform must be finite')
        elif self.transform is not None:
            raise ValueError('An explicit transform requires MANUAL framing')
        return self

class ReelRequest(Strict):
    expected_revision: int = Field(ge=1)
    source_uris: list[str] = Field(min_length=1, max_length=12)
    music_uri: str | None = None
    music_rights: dict = Field(default_factory=dict)
    source_audio_policy: Literal['preserve', 'music_only'] = 'preserve'
    brief: str = Field(min_length=10, max_length=3000)
    target_seconds: float = Field(default=28, ge=5, le=60)
    width: int = Field(default=720, ge=240, le=1920)
    height: int = Field(default=1280, ge=240, le=1920)
    replace_current: bool = False

class ReelColor(Strict):
    technical: Technical = Field(default_factory=Technical)
    creative: Creative = Field(default_factory=Creative)
    development: LookDevelopment | None = None
    finishing: Finishing = Field(default_factory=Finishing)
    assumed_sdr: bool = False

class ReelShot(ReviewedFraming):
    media_id: str
    start_us: int = Field(ge=0)
    end_us: int = Field(gt=0)
    image_ids: list[str] = Field(default_factory=list, max_length=20)
    reason: str = Field(min_length=15, max_length=1500)
    color: ReelColor | None = None

class ReelProposal(Strict):
    expected_revision: int = Field(ge=1)
    use_measured_proposal: bool = False
    actor: Actor | None = None
    shots: list[ReelShot] = Field(default_factory=list, max_length=24)
    rationale: str = Field(default='', max_length=4000)
    uncertainties: list[str] = Field(default_factory=list, max_length=20)
    align_cuts: bool = False
    revision_reason: str = Field(default='', max_length=2500)
    @model_validator(mode='after')
    def truthful(self):
        if not self.use_measured_proposal and (self.actor is None or not self.shots or len(self.rationale)<30):
            raise ValueError('Inspected creative proposals need an actor, shots and substantive rationale')
        if self.use_measured_proposal and (self.actor or self.shots):
            raise ValueError('Rule draft cannot impersonate a creative operator')
        return self

class ReelApply(Strict):
    expected_revision: int = Field(ge=1)
    actor: Actor
    receipt_sha256: str = Field(pattern='^[a-f0-9]{64}$')
    assessment: str = Field(min_length=30, max_length=5000)

