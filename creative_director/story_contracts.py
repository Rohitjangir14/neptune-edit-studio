"""Reviewed source moments for the existing Director; no autonomous story author.

Pixel observations, editorial interpretation and an operator's continuous-review
attestation are separate. A packet of stills never proves a whole action, causal
relationship, personal identity, or that video/audio was continuously reviewed.
"""
from typing import Literal

from pydantic import Field, model_validator
from color_vnext.contracts import Strict
from .contracts import Actor
from .reel_contracts import ReviewedFraming


class SourcePacketRequest(Strict):
    media_id: str = Field(min_length=1, max_length=200)
    start_us: int = Field(ge=0)
    end_us: int = Field(gt=0)
    sample_count: int = Field(default=9, ge=3, le=24)
    max_side: int = Field(default=640, ge=64, le=1280)

    @model_validator(mode='after')
    def range(self):
        if self.end_us <= self.start_us:
            raise ValueError('Source review interval must have positive duration')
        return self


class SourceFact(Strict):
    statement: str = Field(min_length=15, max_length=1500)
    image_ids: list[str] = Field(min_length=1, max_length=48)
    temporal: bool = False

    @model_validator(mode='after')
    def citations(self):
        if len(set(self.image_ids)) != len(self.image_ids):
            raise ValueError('Observation image citations must be unique')
        if self.temporal and len(self.image_ids) < 2:
            raise ValueError('Temporal observations require multiple source frames')
        return self


class ReviewedMoment(ReviewedFraming):
    moment_id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,100}$')
    media_id: str = Field(min_length=1, max_length=200)
    start_us: int = Field(ge=0)
    end_us: int = Field(gt=0)
    packet_ids: list[str] = Field(min_length=1, max_length=12)
    observed: list[SourceFact] = Field(min_length=1, max_length=24)
    interpretation: str = Field(min_length=15, max_length=1500)
    uncertainties: list[str] = Field(default_factory=list, max_length=12)
    role: Literal['opening', 'development', 'action', 'detail', 'reaction',
                  'resolution', 'closing', 'bridge', 'contrast', 'atmosphere']
    continuous_review: bool = False
    review_assessment: str = Field(min_length=30, max_length=2500)

    @model_validator(mode='after')
    def range(self):
        if self.end_us <= self.start_us:
            raise ValueError('Reviewed moment must have positive source duration')
        if len(set(self.packet_ids)) != len(self.packet_ids):
            raise ValueError('Moment source packets must be unique')
        return self


class ShotRelationship(Strict):
    from_moment_id: str
    to_moment_id: str
    kind: Literal['motif', 'contrast', 'same_source_continuity',
                  'intentional_cut', 'sound_bridge']
    packet_ids: list[str] = Field(min_length=1, max_length=24)
    interpretation: str = Field(min_length=15, max_length=2500)
    uncertainties: list[str] = Field(default_factory=list, max_length=12)
    # Exact source adjacency is verifiable. These stronger claims are not.
    identity_verified: Literal[False] = False
    causality_verified: Literal[False] = False


class SourceOmission(Strict):
    media_id: str
    disposition: Literal['unreviewed', 'weak', 'redundant', 'out_of_scope']
    reason: str = Field(min_length=15, max_length=2000)
    packet_ids: list[str] = Field(default_factory=list, max_length=12)

    @model_validator(mode='after')
    def support(self):
        if self.disposition in ('weak', 'redundant') and not self.packet_ids:
            raise ValueError('Visual weakness/redundancy requires inspected source packets')
        if self.disposition == 'unreviewed' and self.packet_ids:
            raise ValueError('Unreviewed omission must not claim packet inspection')
        return self


class RejectedMoment(Strict):
    """An inspected unused interval, including tails of a selected original."""
    moment_id: str | None = Field(default=None, pattern=r'^[A-Za-z0-9_-]{1,100}$')
    media_id: str = Field(min_length=1, max_length=200)
    start_us: int = Field(ge=0)
    end_us: int = Field(gt=0)
    packet_ids: list[str] = Field(min_length=1, max_length=12)
    reason: str = Field(min_length=15, max_length=2000)
    observed: list[SourceFact] = Field(default_factory=list, max_length=24)
    disposition: Literal['weak', 'repetitive', 'obstructed', 'incomplete', 'out_of_scope']

    @model_validator(mode='after')
    def support(self):
        if self.end_us <= self.start_us:
            raise ValueError('Rejected source interval must have positive duration')
        if len(set(self.packet_ids)) != len(self.packet_ids):
            raise ValueError('Rejected moment packets must be unique')
        if self.disposition != 'out_of_scope' and not self.observed:
            raise ValueError('Visual rejection needs actual cited source observations')
        return self


class EditorialStory(Strict):
    actor: Actor
    concept: str = Field(min_length=30, max_length=4000)
    moments: list[ReviewedMoment] = Field(min_length=1, max_length=24)
    order: list[str] = Field(min_length=1, max_length=24)
    relationships: list[ShotRelationship] = Field(default_factory=list, max_length=23)
    omissions: list[SourceOmission] = Field(default_factory=list, max_length=12)
    uncertainties: list[str] = Field(default_factory=list, max_length=20)
    revision_reason: str = Field(default='', max_length=2500)
    rejected_moments: list[RejectedMoment] = Field(default_factory=list, max_length=24)

    @model_validator(mode='after')
    def identities(self):
        ids = [m.moment_id for m in self.moments]
        if len(set(ids)) != len(ids) or len(set(self.order)) != len(self.order):
            raise ValueError('Moment identities and sequence order must be unique')
        if set(ids) != set(self.order):
            raise ValueError('Order must include each reviewed selected moment exactly once')
        pairs = [(r.from_moment_id, r.to_moment_id) for r in self.relationships]
        expected = list(zip(self.order, self.order[1:]))
        if len(set(pairs)) != len(pairs) or set(pairs) != set(expected):
            raise ValueError('Review exactly each adjacent sequence relationship')
        omitted = [o.media_id for o in self.omissions]
        if len(set(omitted)) != len(omitted):
            raise ValueError('Source omission decisions must be unique')
        rejected = [(m.media_id, m.start_us, m.end_us) for m in self.rejected_moments]
        if len(set(rejected)) != len(rejected):
            raise ValueError('Rejected source moment ranges must be unique')
        return self
