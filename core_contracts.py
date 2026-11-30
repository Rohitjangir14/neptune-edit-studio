"""Core Shared Contracts for Neptune Edit Studio.

Authoritative data models, time domains, and validation schemas defining the
contracts between the editor brain, rule engine, template library, and the
Codex timeline engine.
"""

from __future__ import annotations
import enum
import math
import time
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, field_validator, model_validator


# ============================================================================
# 1. TIME DOMAINS & RATIONAL TIME SPECIFICATION
# ============================================================================

class TimeDomain(str, enum.Enum):
    """Explicit time domains preventing misaligned cuts, captions, and overlays."""
    SOURCE_MEDIA_TIME = "source_media_time"       # Coordinates within raw source footage
    REFERENCE_REEL_TIME = "reference_reel_time"   # Coordinates within ingested reference reel
    OUTPUT_TIMELINE_TIME = "output_timeline_time" # Coordinates on the assembled final reel


class RationalTime(BaseModel):
    """Frame-accurate rational time representation (numerator / denominator seconds).
    
    Prevents floating-point drift across repeated cuts and FPS transformations.
    Examples:
      - 30 FPS: RationalTime(numerator=1, denominator=30)
      - 29.97 FPS (NTSC): RationalTime(numerator=1001, denominator=30000)
      - Milliseconds: RationalTime(numerator=1250, denominator=1000)
    """
    numerator: int = Field(..., description="Integer time units / ticks")
    denominator: int = Field(default=1000, gt=0, description="Denominator / time-base scale")

    @field_validator("numerator")
    @classmethod
    def validate_numerator(cls, v: int) -> int:
        if v < 0:
            raise ValueError("Time numerator cannot be negative.")
        return v

    def to_seconds(self) -> float:
        """Converts rational time to floating point seconds."""
        return self.numerator / self.denominator

    def to_frames(self, fps: float = 30.0) -> int:
        """Converts rational time to integer frames at given FPS."""
        if fps <= 0:
            raise ValueError("FPS must be greater than zero.")
        return int(round((self.numerator / self.denominator) * fps))

    def to_microseconds(self) -> int:
        """Converts rational time to integer microseconds."""
        return int(round((self.numerator * 1_000_000) / self.denominator))

    @classmethod
    def from_seconds(cls, seconds: float, precision: int = 10000) -> RationalTime:
        """Constructs rational time from float seconds at given precision."""
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError(f"Invalid seconds value: {seconds}. Must be finite and non-negative.")
        return cls(numerator=int(round(seconds * precision)), denominator=precision)

    @classmethod
    def from_frames(cls, frame: int, fps: float = 30.0) -> RationalTime:
        """Constructs rational time from integer frames at given FPS."""
        if frame < 0:
            raise ValueError("Frame count must be non-negative.")
        if fps <= 0:
            raise ValueError("FPS must be positive.")
        # Handle standard 29.97 FPS accurately
        if abs(fps - 29.97) < 0.01:
            return cls(numerator=frame * 1001, denominator=30000)
        # Handle standard 23.976 FPS accurately
        if abs(fps - 23.976) < 0.01:
            return cls(numerator=frame * 1001, denominator=24000)
        # Integer FPS
        if fps.is_integer():
            return cls(numerator=frame, denominator=int(fps))
        return cls(numerator=int(round(frame * 1000)), denominator=int(round(fps * 1000)))

    # Rational arithmetic
    def __add__(self, other: RationalTime) -> RationalTime:
        if not isinstance(other, RationalTime):
            return NotImplemented
        num = self.numerator * other.denominator + other.numerator * self.denominator
        den = self.denominator * other.denominator
        gcd_val = math.gcd(num, den)
        return RationalTime(numerator=num // gcd_val, denominator=den // gcd_val)

    def __sub__(self, other: RationalTime) -> RationalTime:
        if not isinstance(other, RationalTime):
            return NotImplemented
        num = self.numerator * other.denominator - other.numerator * self.denominator
        if num < 0:
            raise ValueError("Subtractive time cannot be negative.")
        den = self.denominator * other.denominator
        gcd_val = math.gcd(num, den)
        return RationalTime(numerator=num // gcd_val, denominator=den // gcd_val)

    def __lt__(self, other: RationalTime) -> bool:
        if not isinstance(other, RationalTime):
            return NotImplemented
        return (self.numerator * other.denominator) < (other.numerator * self.denominator)

    def __le__(self, other: RationalTime) -> bool:
        if not isinstance(other, RationalTime):
            return NotImplemented
        return (self.numerator * other.denominator) <= (other.numerator * self.denominator)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, RationalTime):
            return False
        return (self.numerator * other.denominator) == (other.numerator * self.denominator)

    def __gt__(self, other: RationalTime) -> bool:
        if not isinstance(other, RationalTime):
            return NotImplemented
        return (self.numerator * other.denominator) > (other.numerator * self.denominator)

    def __ge__(self, other: RationalTime) -> bool:
        if not isinstance(other, RationalTime):
            return NotImplemented
        return (self.numerator * other.denominator) >= (other.numerator * self.denominator)


class TimeInterval(BaseModel):
    """An explicit time interval bounded in a specific time domain."""
    start: RationalTime
    end: RationalTime
    time_domain: TimeDomain

    @model_validator(mode="after")
    def validate_bounds(self) -> TimeInterval:
        if self.end < self.start:
            raise ValueError(f"Interval end ({self.end.to_seconds()}s) cannot precede start ({self.start.to_seconds()}s).")
        return self

    @property
    def duration_seconds(self) -> float:
        return (self.end - self.start).to_seconds()

    def contains(self, t: RationalTime, domain: TimeDomain) -> bool:
        if domain != self.time_domain:
            return False
        return self.start <= t <= self.end

    def overlaps(self, other: TimeInterval) -> bool:
        if self.time_domain != other.time_domain:
            return False
        return max(self.start, other.start) < min(self.end, other.end)


def source_to_output_time(
    source_t: RationalTime,
    clip_source_in: RationalTime,
    clip_source_out: RationalTime,
    clip_timeline_in: RationalTime
) -> RationalTime:
    """Translates a source media timestamp to the output timeline domain for a given clip placement."""
    if source_t < clip_source_in or source_t > clip_source_out:
        raise ValueError(f"Source time {source_t.to_seconds()}s falls outside clip range [{clip_source_in.to_seconds()}s, {clip_source_out.to_seconds()}s]")
    offset = source_t - clip_source_in
    return clip_timeline_in + offset


def output_to_source_time(
    output_t: RationalTime,
    clip_source_in: RationalTime,
    clip_source_out: RationalTime,
    clip_timeline_in: RationalTime
) -> RationalTime:
    """Translates an output timeline timestamp back to the source media domain for a given clip placement."""
    clip_duration = clip_source_out - clip_source_in
    clip_timeline_out = clip_timeline_in + clip_duration
    if output_t < clip_timeline_in or output_t > clip_timeline_out:
        raise ValueError(f"Output time {output_t.to_seconds()}s falls outside timeline range [{clip_timeline_in.to_seconds()}s, {clip_timeline_out.to_seconds()}s]")
    offset = output_t - clip_timeline_in
    return clip_source_in + offset


# ============================================================================
# 2. MEDIA REFERENCE CONTRACT
# ============================================================================

class ProbeStatus(str, enum.Enum):
    UNPROBED = "unprobed"
    PROBED_VALID = "probed_valid"
    PROBE_FAILED = "probe_failed"
    CORRUPTED = "corrupted"


class MediaReference(BaseModel):
    """Stable media asset reference preventing filename-only identification."""
    media_id: str = Field(..., min_length=8, description="Stable, collision-resistant media ID")
    resolver_uri: str = Field(..., min_length=1, description="Managed relative path or URI")
    original_name: str = Field(..., min_length=1, description="Original human-readable filename")
    fingerprint: str = Field(..., description="SHA-256 or mtime/size content hash")
    duration_sec: float = Field(ge=0.0, description="Measured duration in seconds")
    width: int = Field(ge=0, description="Frame width in pixels")
    height: int = Field(ge=0, description="Frame height in pixels")
    fps: float = Field(gt=0.0, description="Video frame rate")
    time_base_num: int = Field(default=1, gt=0)
    time_base_den: int = Field(default=30, gt=0)
    has_audio: Optional[bool] = Field(default=None, description="Audio presence: True/False/None if unprobed")
    probe_status: ProbeStatus = Field(default=ProbeStatus.UNPROBED)

    def rational_duration(self) -> RationalTime:
        return RationalTime.from_seconds(self.duration_sec)


# ============================================================================
# 3. FEATURE OBSERVATION CONTRACT
# ============================================================================

class FeatureType(str, enum.Enum):
    SILENCE_INTERVAL = "silence_interval"
    SPEECH_INTERVAL = "speech_interval"
    TRANSCRIPT_WORD = "transcript_word"
    VISUAL_SHOT_BOUNDARY = "visual_shot_boundary"
    AUDIO_BEAT = "audio_beat"
    EMPHASIS_POINT = "emphasis_point"
    ONSCREEN_FACE = "onscreen_face"
    CAMERA_MOTION = "camera_motion"
    ENERGY_LEVEL = "energy_level"


class ProvenanceType(str, enum.Enum):
    OBSERVED = "observed"           # Measured directly by an analyzer
    INFERRED = "inferred"           # Derived from other observations
    USER_OVERRIDE = "user_override" # Manually specified by user
    DEFAULT = "default"             # Fallback default parameter


class ObservationAvailability(str, enum.Enum):
    NOT_ANALYZED = "not_analyzed"                 # Analyzer has not run
    AVAILABLE = "available"                       # Observation successfully gathered
    UNSUPPORTED = "unsupported"                   # Analyzer is not installed/capable
    ANALYSIS_FAILED = "analysis_failed"           # Analyzer threw error during run
    ANALYZED_NOT_DETECTED = "analyzed_not_detected" # Analyzer ran, feature did not occur


class FeatureObservation(BaseModel):
    """An observed or derived feature on a specific media interval."""
    source_media_id: str = Field(..., description="Associated MediaReference ID")
    feature_type: FeatureType
    interval: TimeInterval
    value: Any = Field(default=None, description="Extracted payload: text, bbox, loudness, score")
    method: str = Field(..., description="Analyzer identifier & version, e.g. 'faster_whisper:v1'")
    provenance: ProvenanceType = Field(default=ProvenanceType.OBSERVED)
    availability: ObservationAvailability = Field(default=ObservationAvailability.AVAILABLE)
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0, description="Analyzer confidence if provided")
    metadata: Dict[str, Any] = Field(default_factory=dict)


# ============================================================================
# 4. EDIT PROPOSAL / EDIT PLAN CONTRACT
# ============================================================================

class ActionType(str, enum.Enum):
    SPLIT_CLIP = "split_clip"
    TRIM_CLIP = "trim_clip"
    RIPPLE_DELETE = "ripple_delete"
    SET_CAPTION_STYLE = "set_caption_style"
    ADD_CAPTION = "add_caption"
    REMOVE_CAPTION = "remove_caption"
    ADD_BROLL_OVERLAY = "add_broll_overlay"
    REMOVE_BROLL_OVERLAY = "remove_broll_overlay"
    APPLY_PUNCH_IN = "apply_punch_in"
    SET_AUDIO_LEVELS = "set_audio_levels"
    SET_SPEED = "set_speed"
    # Canonical timeline engine actions. Older names remain valid adapters.
    TRIM_CLIP_START = "trim_clip_start"
    TRIM_CLIP_END = "trim_clip_end"
    REMOVE_RANGE = "remove_range"
    MOVE_CLIP = "move_clip"
    SET_TRANSFORM = "set_transform"
    UPDATE_CAPTION_STYLE = "update_caption_style"
    UPDATE_OVERLAY = "update_overlay"
    SET_AUDIO_LEVEL = "set_audio_level"
    LOCK_TRACK = "lock_track"
    UNLOCK_TRACK = "unlock_track"
    UPDATE_PROJECT_SETTINGS = "update_project_settings"
    LOCK_ITEM = "lock_item"
    UNLOCK_ITEM = "unlock_item"
    REMOVE_ITEM = "remove_item"
    ADD_COMPOSITION_LAYER = "add_composition_layer"
    UPDATE_COMPOSITION_LAYER = "update_composition_layer"
    REMOVE_COMPOSITION_LAYER = "remove_composition_layer"
    ADD_SOURCE_CLIP = "add_source_clip"


class ActionOrigin(str, enum.Enum):
    USER = "user"
    RULE = "rule"
    TEMPLATE = "template"
    MODEL_ASSISTED = "model_assisted"


class EditAction(BaseModel):
    """An individual proposed editing action with explicit units and preconditions."""
    action_id: str = Field(..., min_length=4)
    action_type: ActionType
    target_ids: List[str] = Field(default_factory=list, description="Target clip, subtitle, or overlay IDs")
    time_domain: TimeDomain
    time_interval: Optional[TimeInterval] = None
    parameters: Dict[str, Any] = Field(
        default_factory=dict,
        description="Explicit parameters with documented units (e.g. scale: 1.15, gain_db: -3.0)"
    )
    preconditions: List[str] = Field(default_factory=list, description="IDs of actions or states required first")
    origin: ActionOrigin = Field(default=ActionOrigin.RULE)


class EditPlan(BaseModel):
    """A complete, non-mutating edit proposal generated by rules, template, or model."""
    plan_id: str = Field(..., min_length=4)
    contract_version: str = Field(default="1.0.0")
    project_id: str = Field(default="default_project")
    expected_revision: Optional[int] = Field(default=None, description="Target project revision token")
    relevant_media_ids: List[str] = Field(default_factory=list)
    proposed_actions: List[EditAction] = Field(default_factory=list)
    reasons_and_evidence: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Audit log explaining each decision with source observations"
    )
    required_capabilities: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    requires_user_approval: bool = Field(default=True, description="Strictly true for all automated proposals")


# ============================================================================
# 5. TEMPLATE PROFILE CONTRACT
# ============================================================================

class ReferenceAnalysisStatus(str, enum.Enum):
    REFERENCE_REGISTERED = "reference_registered"
    METADATA_AVAILABLE = "metadata_available"
    STYLE_ANALYSIS_NOT_RUN = "style_analysis_not_run"
    PARTIAL_OBSERVATIONS_AVAILABLE = "partial_observations_available"
    NEEDS_USER_REVIEW = "needs_user_review"
    PROFILE_CONFIGURED = "profile_configured"
    COMPATIBILITY_CHECKED = "compatibility_checked"


class TemplateProfile(BaseModel):
    """A reusable editing pattern profile derived from a reference reel or manual specification."""
    template_id: str = Field(..., min_length=4)
    version: str = Field(default="1.0.0")
    name: str = Field(..., min_length=1, max_length=120)
    reference_media_id: Optional[str] = Field(default=None, description="Associated Reference MediaReference ID")
    
    # Observed from probe / light analysis
    observed_characteristics: Dict[str, Any] = Field(
        default_factory=dict,
        description="Empirical measurements: aspect_ratio, measured_cut_count, average_shot_duration_sec"
    )
    
    # Inferred by pattern analyzer
    inferred_characteristics: Dict[str, Any] = Field(
        default_factory=dict,
        description="Derived patterns: energy_tempo, probable_caption_density, hook_duration_ratio"
    )
    
    # Explicitly set or overridden by user
    user_specified_settings: Dict[str, Any] = Field(
        default_factory=dict,
        description="Explicit user overrides: caption_position_y, punch_in_intensity, music_preference"
    )
    
    required_capabilities: List[str] = Field(
        default_factory=list,
        description="Capabilities required to apply: e.g. 'punch_in', 'broll_overlay'"
    )
    
    analysis_status: ReferenceAnalysisStatus = Field(default=ReferenceAnalysisStatus.REFERENCE_REGISTERED)
    compatibility_warnings: List[str] = Field(default_factory=list)
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)


# ============================================================================
# 6. CAPABILITY DESCRIPTION CONTRACT
# ============================================================================

class CapabilityDescription(BaseModel):
    """Accurate description of engine capabilities separating declaration from execution."""
    analysis_available: bool = Field(default=False, description="Analyzer is available in runtime environment")
    action_supported: bool = Field(default=False, description="Engine can parse and validate this action")
    preview_supported: bool = Field(default=False, description="Canvas / preview renderer can display this action")
    export_supported: bool = Field(default=False, description="Full-fidelity export pipeline can render this action")
    details: str = Field(default="", description="Capability details, dependencies, or limitations")


# ============================================================================
# 7. EDITORIAL SIGNAL CONTRACT
# ============================================================================

import uuid


class ObservationState(str, enum.Enum):
    """Honest evaluation states for multimodal feature observations."""
    AVAILABLE = "AVAILABLE"
    NOT_ANALYZED = "NOT_ANALYZED"
    UNSUPPORTED = "UNSUPPORTED"
    FAILED = "FAILED"


class SignalType(str, enum.Enum):
    """Core editorial signal types produced by story, pacing, and editorial rules."""
    # Story signals
    HOOK = "HOOK"
    KEY_STATEMENT = "KEY_STATEMENT"
    EMOTIONAL_MOMENT = "EMOTIONAL_MOMENT"
    SECTION_BOUNDARY = "SECTION_BOUNDARY"
    CTA = "CTA"
    ENDING = "ENDING"
    # Pacing signals
    DEAD_AIR = "DEAD_AIR"
    HESITATION = "HESITATION"
    STATIC_SECTION = "STATIC_SECTION"
    PACING_FAST = "PACING_FAST"
    PACING_NORMAL = "PACING_NORMAL"
    PACING_SLOW = "PACING_SLOW"


class EditorialSignal(BaseModel):
    """Authoritative versioned representation of an editorial meaning signal.
    
    Story rules emit signals representing semantic and narrative understanding
    rather than proposing direct visual effects or timeline mutations.
    """
    signal_id: str = Field(default_factory=lambda: f"sig_{uuid.uuid4().hex[:12]}")
    signal_type: SignalType
    version: str = "1.0.0"
    start_us: int = Field(ge=0, description="Start time on output timeline in microseconds")
    end_us: int = Field(ge=0, description="End time on output timeline in microseconds")
    confidence: float = Field(ge=0.0, le=1.0, description="Confidence in detection (0.0 - 1.0)")
    importance: float = Field(ge=0.0, le=1.0, description="Editorial significance weight (0.0 - 1.0)")
    source_rule: str = Field(..., description="Stable rule identifier that produced this signal")
    evidence: List[Dict[str, Any]] = Field(default_factory=list, description="Audit log of supporting cues")
    observation_status: ObservationState = Field(default=ObservationState.AVAILABLE)
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Signal-specific attributes")
    provenance: Dict[str, Any] = Field(default_factory=dict, description="Origin and rule execution info")

    @model_validator(mode="after")
    def validate_interval(self) -> EditorialSignal:
        if self.end_us < self.start_us:
            raise ValueError(f"end_us ({self.end_us}) cannot be less than start_us ({self.start_us})")
        return self

    @property
    def duration_us(self) -> int:
        return self.end_us - self.start_us

    @property
    def start_sec(self) -> float:
        return self.start_us / 1_000_000.0

    @property
    def end_sec(self) -> float:
        return self.end_us / 1_000_000.0

    @property
    def duration_sec(self) -> float:
        return (self.end_us - self.start_us) / 1_000_000.0


# ============================================================================
# 8. UNIVERSAL COLOR MANAGEMENT & GRADING CONTRACTS
# ============================================================================

class ColorPrimaries(str, enum.Enum):
    BT709 = "bt709"
    BT2020 = "bt2020"
    BT601_NTSC = "smpte170m"
    BT601_PAL = "bt470bg"
    SRGB = "srgb"
    DISPLAY_P3 = "display_p3"
    UNSPECIFIED = "unspecified"


class ColorTransfer(str, enum.Enum):
    BT709 = "bt709"
    SRGB = "iec61966-2-1"
    LINEAR = "linear"
    HLG = "arib-std-b67"
    PQ = "smpte2084"
    APPLE_LOG = "apple_log"
    BT601 = "smpte170m"
    UNSPECIFIED = "unspecified"


class ColorMatrix(str, enum.Enum):
    BT709 = "bt709"
    BT2020_NC = "bt2020nc"
    BT601_NTSC = "smpte170m"
    BT601_PAL = "bt470bg"
    IDENTITY = "identity"
    UNSPECIFIED = "unspecified"


class ColorRange(str, enum.Enum):
    LIMITED = "limited"  # TV range: Y 16-235, CbCr 16-240
    FULL = "full"        # PC range: 0-255
    UNSPECIFIED = "unspecified"


class HDRClassification(str, enum.Enum):
    SDR = "SDR"
    HDR_HLG = "HDR_HLG"
    HDR_PQ = "HDR_PQ"
    WIDE_GAMUT_SDR = "WIDE_GAMUT_SDR"
    UNKNOWN = "UNKNOWN"


class ProfileStatus(str, enum.Enum):
    TAGGED = "TAGGED"
    USER_SELECTED = "USER_SELECTED"
    INFERRED = "INFERRED"
    UNKNOWN = "UNKNOWN"
    CONFLICTING_METADATA = "CONFLICTING_METADATA"


class ColorSourceProfile(BaseModel):
    """Authoritative representation of a source video's color metadata & transfer space."""
    primaries: ColorPrimaries = ColorPrimaries.UNSPECIFIED
    transfer: ColorTransfer = ColorTransfer.UNSPECIFIED
    matrix: ColorMatrix = ColorMatrix.UNSPECIFIED
    color_range: ColorRange = ColorRange.FULL
    bit_depth: int = Field(default=8, ge=8, le=16)
    pixel_format: str = "yuv420p"
    chroma_subsampling: str = "4:2:0"
    hdr_classification: HDRClassification = HDRClassification.SDR
    mastering_display: Optional[Dict[str, Any]] = None
    max_cll: Optional[float] = None
    max_fall: Optional[float] = None
    camera_log_profile: Optional[str] = None  # e.g. "APPLE_LOG"
    metadata_source: str = "ffprobe"
    detection_confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    user_override: Optional[str] = None
    status: ProfileStatus = ProfileStatus.UNKNOWN
    is_flat: bool = False
    details: Dict[str, Any] = Field(default_factory=dict)

    def __init__(self, **data):
        if "range" in data and "color_range" not in data:
            data["color_range"] = data.pop("range")
        super().__init__(**data)

    def to_dict(self) -> Dict[str, Any]:
        return self.model_dump()


class OutputColorProfile(BaseModel):
    """Target color profile and container tagging for video render pipelines."""
    target_id: str = "SDR_REC709"
    primaries: ColorPrimaries = ColorPrimaries.BT709
    transfer: ColorTransfer = ColorTransfer.BT709
    matrix: ColorMatrix = ColorMatrix.BT709
    color_range: ColorRange = ColorRange.FULL
    bit_depth: int = 8

    def __init__(self, **data):
        if "range" in data and "color_range" not in data:
            data["color_range"] = data.pop("range")
        super().__init__(**data)

    def to_dict(self) -> Dict[str, Any]:
        return self.model_dump()


class TechnicalCorrection(BaseModel):
    """Technical exposure, white-balance, and tonal normalization parameters."""
    exposure_ev: float = Field(default=0.0, ge=-5.0, le=5.0)
    temperature: float = Field(default=0.0, ge=-100.0, le=100.0)
    tint: float = Field(default=0.0, ge=-100.0, le=100.0)
    contrast: float = Field(default=1.0, ge=0.1, le=3.0)
    highlights: float = Field(default=0.0, ge=-1.0, le=1.0)
    shadows: float = Field(default=0.0, ge=-1.0, le=1.0)
    whites: float = Field(default=0.0, ge=-1.0, le=1.0)
    blacks: float = Field(default=0.0, ge=-1.0, le=1.0)
    saturation: float = Field(default=1.0, ge=0.0, le=3.0)
    vibrance: float = Field(default=0.0, ge=-1.0, le=1.0)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    explanation: str = ""

    def __init__(self, **data):
        if "temp_offset" in data and "temperature" not in data:
            data["temperature"] = data.pop("temp_offset")
        super().__init__(**data)

    @property
    def temp_offset(self) -> float:
        return self.temperature

    @temp_offset.setter
    def temp_offset(self, val: float) -> None:
        self.temperature = val

    def to_dict(self) -> Dict[str, Any]:
        return self.model_dump()


class ColorWheelAdjustment(BaseModel):
    """Small, bounded three-way adjustment in an opponent-color plane."""
    x: float = Field(default=0.0, ge=-1.0, le=1.0)
    y: float = Field(default=0.0, ge=-1.0, le=1.0)
    luminance: float = Field(default=0.0, ge=-1.0, le=1.0)


class ThreeWayColorGrade(BaseModel):
    shadows: ColorWheelAdjustment = Field(default_factory=ColorWheelAdjustment)
    midtones: ColorWheelAdjustment = Field(default_factory=ColorWheelAdjustment)
    highlights: ColorWheelAdjustment = Field(default_factory=ColorWheelAdjustment)


class ColorFinishing(BaseModel):
    """Editable, clip-stable tonal foundation and hue-selective finishing.

    Defaults are an exact bypass for old projects. Recovery anchors describe
    the measured input luminance, not an assumed camera log format.
    """
    recovery: float = Field(default=0., ge=0., le=1., allow_inf_nan=False)
    chroma_recovery: float = Field(default=1., ge=1., le=3., allow_inf_nan=False)
    black_anchor: float = Field(default=.0, ge=0., le=.35, allow_inf_nan=False)
    mid_anchor: float = Field(default=.5, ge=.36, le=.64, allow_inf_nan=False)
    white_anchor: float = Field(default=1., ge=.65, le=1., allow_inf_nan=False)
    red_density: float = Field(default=0., ge=0., le=1., allow_inf_nan=False)
    green_density: float = Field(default=0., ge=0., le=1., allow_inf_nan=False)
    skin_warmth: float = Field(default=0., ge=-1., le=1., allow_inf_nan=False)


class ColorGradeProfile(BaseModel):
    """Authoritative, serializable grade configuration combining management, correction, and look."""
    version: str = "2.0.0"
    enabled: bool = True
    input_profile: ColorSourceProfile = Field(default_factory=ColorSourceProfile)
    output_profile: OutputColorProfile = Field(default_factory=OutputColorProfile)
    technical_correction: TechnicalCorrection = Field(default_factory=TechnicalCorrection)
    three_way: ThreeWayColorGrade = Field(default_factory=ThreeWayColorGrade)
    finishing: ColorFinishing = Field(default_factory=ColorFinishing)
    auto_correction_strength: float = Field(default=1.0, ge=0.0, le=1.0)
    creative_look: str = "identity"
    # Optional curated display LUT; id + immutable content hash + editable intensity.
    curated_lut: Optional[Dict[str, Any]] = None
    look_strength: float = Field(default=1.0, ge=0.0, le=1.0)
    gamut_mapping: str = "soft_clip"
    skin_protection: bool = True
    skin_protection_strength: float = Field(default=0.70, ge=0.0, le=1.0)
    vignette: float = Field(default=0.0, ge=0.0, le=1.0)
    provenance: Dict[str, Any] = Field(default_factory=dict)

    def __init__(self, **data):
        if "look_name" in data and "creative_look" not in data:
            data["creative_look"] = data.pop("look_name")
        if "technical" in data and "technical_correction" not in data:
            data["technical_correction"] = data.pop("technical")
        if "source_profile" in data and "input_profile" not in data:
            data["input_profile"] = data.pop("source_profile")
        if "protect_skin" in data and "skin_protection" not in data:
            data["skin_protection"] = data.pop("protect_skin")

        # Support direct technical shortcuts if passed at top level
        tech_keys = ["exposure_ev", "contrast", "saturation", "vibrance", "temperature", "tint",
                     "highlights", "shadows", "whites", "blacks"]
        has_direct_tech = any(k in data for k in tech_keys)
        if has_direct_tech:
            tech_dict = {}
            if "technical_correction" in data:
                if isinstance(data["technical_correction"], TechnicalCorrection):
                    tech_dict = data["technical_correction"].model_dump()
                elif isinstance(data["technical_correction"], dict):
                    tech_dict = dict(data["technical_correction"])
            for k in tech_keys:
                if k in data:
                    tech_dict[k] = data.pop(k)
            data["technical_correction"] = TechnicalCorrection(**tech_dict)

        super().__init__(**data)

    @property
    def look_name(self) -> str:
        return self.creative_look

    @property
    def contrast(self) -> float:
        return self.technical_correction.contrast

    @property
    def saturation(self) -> float:
        return self.technical_correction.saturation

    @property
    def vibrance(self) -> float:
        return self.technical_correction.vibrance

    def to_dict(self) -> Dict[str, Any]:
        return self.model_dump()
