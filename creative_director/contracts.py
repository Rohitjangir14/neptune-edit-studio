"""Public rationale and pixel citations, never private chain of thought."""
from typing import Literal
from pydantic import Field, model_validator
from color_vnext.contracts import Strict, Direction, Patch


class Actor(Strict):
    kind: Literal['human', 'attached_agent']
    name: str = Field(min_length=1, max_length=150)


class Brief(Strict):
    text: str = Field(min_length=10, max_length=3000)
    freedom: Literal['natural', 'creative', 'open'] = 'open'
    music_context: str = Field(default='', max_length=1500)
    preferences: list[str] = Field(default_factory=list, max_length=12)
    constraints: list[str] = Field(default_factory=list, max_length=12)


class RunRequest(Strict):
    expected_revision: int = Field(ge=1)
    clip_id: str = Field(min_length=1, max_length=200)
    brief: Brief
    external_media_permission: bool = False
    max_candidates: int = Field(default=2, ge=1, le=3)
    max_model_calls: int = Field(default=6, ge=3, le=6)
    max_revision_rounds: int = Field(default=1, ge=0, le=1)


class Finding(Strict):
    image_ids: list[str] = Field(min_length=1, max_length=30)
    region: str = Field(min_length=2, max_length=250)
    observation: str = Field(min_length=15, max_length=1500)
    basis: Literal['visible_observation', 'creative_preference', 'uncertain']


class Understanding(Strict):
    description: str = Field(min_length=15, max_length=3000)
    lighting: Literal['neutral_daylight', 'overcast', 'warm_indoor', 'golden_hour', 'mixed', 'colored_stage', 'neon', 'night', 'unknown']
    intent: Literal['natural', 'high_key', 'low_key', 'silhouette', 'stylized', 'uncertain']
    baseline_issue: Literal['none', 'cast', 'underexposure', 'overexposure', 'compressed_sdr', 'uncertain']
    confidence: float = Field(ge=0, le=1)
    assumed_sdr: bool = False
    patches: list[Patch] = Field(default_factory=list, max_length=12)
    findings: list[Finding] = Field(min_length=1, max_length=12)


class Proposal(Strict):
    packet_id: str
    examined_images: list[str] = Field(min_length=1, max_length=40)
    understanding: Understanding
    directions: list[Direction] = Field(default_factory=list, max_length=3)
    preserve_reason: str = Field(default='', max_length=1500)
    uncertainties: list[str] = Field(default_factory=list, max_length=12)


class Comparison(Strict):
    label: str
    strengths: list[Finding] = Field(min_length=1, max_length=12)
    weaknesses: list[Finding] = Field(default_factory=list, max_length=12)


class RevisionSuggestion(Strict):
    target_label: str
    reason: str = Field(min_length=15, max_length=1500)
    findings: list[Finding] = Field(min_length=1, max_length=8)


class Judgment(Strict):
    packet_id: str
    examined_images: list[str] = Field(min_length=1, max_length=40)
    comparisons: list[Comparison] = Field(min_length=2, max_length=6)
    ranking: list[str] = Field(min_length=2, max_length=6)
    ties: list[list[str]] = Field(default_factory=list, max_length=3)
    selected_label: str | None
    outcome: Literal['select', 'preserve', 'uncertain']
    confidence: float = Field(ge=0, le=1)
    rationale: str = Field(min_length=30, max_length=3000)
    revision: RevisionSuggestion | None = None
    uncertainties: list[str] = Field(default_factory=list, max_length=12)

    @model_validator(mode='after')
    def selection(self):
        if self.outcome != 'uncertain' and self.selected_label is None:
            raise ValueError('A confident judgment must identify a candidate')
        return self


class RevisionProposal(Strict):
    packet_id: str
    examined_images: list[str] = Field(min_length=1, max_length=40)
    direction: Direction
    rationale: str = Field(min_length=30, max_length=3000)
    uncertainties: list[str] = Field(default_factory=list, max_length=12)


RESPONSES = {'propose': Proposal, 'judge': Judgment, 'judge_check': Judgment, 'revise': RevisionProposal}
