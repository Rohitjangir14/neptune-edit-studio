"""Data models for Neptune Multi-Source Selects Engine V1.

Authoritative contracts for candidate moments, quality signals, duplicate groupings,
explainable score breakdowns, budget profiles, and selection reports.
"""
from __future__ import annotations

import enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field

from core_contracts import ObservationState


def source_signals(moment, signals):
    """Admit only explicitly source-bound source-time editorial observations.

    The shared EditorialSignal contract normally describes OUTPUT time. An
    overlapping number alone cannot map a signal onto an arbitrary raw source.
    Source producers opt in with both metadata fields; unbound signals abstain.
    """
    return [signal for signal in (signals or [])
            if signal.metadata.get("media_id") == moment.media_id
            and signal.metadata.get("time_domain") == "SOURCE_MEDIA_TIME"]


class SelectStatus(str, enum.Enum):
    CANDIDATE = "candidate"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    DUPLICATE_SUBORDINATE = "duplicate_subordinate"


class RejectionCode(str, enum.Enum):
    REJECTED_CORRUPTED = "rejected_corrupted"
    REJECTED_BLACK_FRAME = "rejected_black_frame"
    REJECTED_EXTREME_BLUR = "rejected_extreme_blur"
    REJECTED_TOO_SHORT = "rejected_too_short"
    REJECTED_INVALID_DURATION = "rejected_invalid_duration"
    REJECTED_TECHNICAL_ERROR = "rejected_technical_error"


class QualitySignals(BaseModel):
    sharpness: float = Field(default=0.0, ge=0.0, description="Laplacian variance across sampled frames")
    mean_luminance: float = Field(default=128.0, ge=0.0, le=255.0, description="Mean gray luminance 0..255")
    exposure_score: float = Field(default=1.0, ge=0.0, le=1.0, description="Exposure quality penalizing clipping")
    motion_score: float = Field(default=0.5, ge=0.0, le=1.0, description="Normalized optical/frame difference")
    is_static: bool = Field(default=False, description="True if very low motion detected")
    is_blurry: bool = Field(default=False, description="True if sharpness below blur threshold")
    is_black: bool = Field(default=False, description="True if luminance indicates black/empty frame")
    audio_available: bool = Field(default=False, description="Whether source media contains an audio stream")
    visual_stability: float = Field(default=1.0, ge=0.0, le=1.0, description="Consistency across sampled frames")
    face_presence: Optional[bool] = Field(default=None, description="None if NOT_ANALYZED; bool if run")
    speech_presence: Optional[bool] = Field(default=None, description="None if NOT_ANALYZED; bool if run")


class SelectScoreBreakdown(BaseModel):
    moment_id: str
    policy_version: str = "select_scoring_v1"
    final_score: float = Field(ge=0.0, le=1.0)
    components: Dict[str, float] = Field(default_factory=dict)
    penalties: Dict[str, float] = Field(default_factory=dict)
    explanation: str = ""


class SourceMoment(BaseModel):
    """Structured representation of a usable interval in a source video."""
    moment_id: str = Field(..., min_length=4)
    media_id: str = Field(..., min_length=2)
    source_start_us: int = Field(..., ge=0)
    source_end_us: int = Field(..., gt=0)
    duration_us: int = Field(..., gt=0)
    analysis_states: Dict[str, ObservationState] = Field(default_factory=dict)
    quality_signals: QualitySignals = Field(default_factory=QualitySignals)
    motion_signals: Dict[str, Any] = Field(default_factory=dict)
    visual_signals: Dict[str, Any] = Field(default_factory=dict)
    speech_story_signals: Dict[str, Any] = Field(default_factory=dict)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    evidence: List[Dict[str, Any]] = Field(default_factory=list)
    status: SelectStatus = SelectStatus.CANDIDATE
    rejection_reason: Optional[str] = None
    duplicate_group_id: Optional[str] = None
    is_duplicate_preferred: bool = True
    score_breakdown: Optional[SelectScoreBreakdown] = None
    final_score: float = Field(default=0.0, ge=0.0, le=1.0)
    metadata: Dict[str, Any] = Field(default_factory=dict)
    provenance: Dict[str, Any] = Field(default_factory=dict)


class DuplicateGroup(BaseModel):
    group_id: str
    similarity: float = Field(ge=0.0, le=1.0)
    preferred_moment_id: str
    member_moment_ids: List[str] = Field(default_factory=list)


class SelectsBudget(BaseModel):
    target_duration_us: int = Field(default=30_000_000, ge=1_000_000)
    min_shot_duration_us: int = Field(default=1_500_000, ge=500_000)
    max_shot_duration_us: int = Field(default=5_000_000, ge=1_000_000)
    source_diversity_preference: float = Field(default=0.15, ge=0.0, le=1.0)


class OrderedSelectSequence(BaseModel):
    items: List[SourceMoment] = Field(default_factory=list)
    total_duration_us: int = 0
    ordering_strategy: str = "opener_dynamic_closer_v1"


class SelectsReport(BaseModel):
    session_id: str
    policy_version: str = "selects_engine_v1"
    target_duration_us: int
    selected_total_duration_us: int
    all_moments: List[SourceMoment] = Field(default_factory=list)
    accepted_selects: List[SourceMoment] = Field(default_factory=list)
    rejected_moments: List[SourceMoment] = Field(default_factory=list)
    duplicate_groups: List[DuplicateGroup] = Field(default_factory=list)
    score_breakdowns: Dict[str, SelectScoreBreakdown] = Field(default_factory=dict)
    source_coverage: Dict[str, int] = Field(default_factory=dict)
    source_diversity_count: int = 0
    warnings: List[str] = Field(default_factory=list)
