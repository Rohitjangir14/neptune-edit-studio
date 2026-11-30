from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field, field_validator, model_validator
from .composition import CompositionState
from .audio_models import AudioControls, AudioRights

class Provenance(BaseModel):
    origin: Literal["user", "rule", "template", "model_assisted", "reference_template", "migration", "legacy_adapter"] = "user"
    reason: str = ""
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    evidence: List[Dict[str, Any]] = Field(default_factory=list)
    priority: int = Field(default=100, ge=0, le=1000)


class Transform(BaseModel):
    scale: float = Field(default=1.0, gt=0.0, le=8.0)
    x: float = Field(default=0.0, ge=-1.0, le=1.0)
    y: float = Field(default=0.0, ge=-1.0, le=1.0)
    crop: Optional[Dict[str, float]] = None
    interpolation: Literal["hold", "linear", "ease_in_out"] = "hold"

    @model_validator(mode="after")
    def valid_crop(self):
        if self.crop is None:
            return self
        allowed = {"left", "right", "top", "bottom"}
        if set(self.crop) - allowed:
            raise ValueError("crop supports normalized left/right/top/bottom margins")
        values = {key: float(self.crop.get(key, 0.0)) for key in allowed}
        if any(value < 0 or value >= 1 for value in values.values()):
            raise ValueError("crop margins must be in [0, 1)")
        if values["left"] + values["right"] >= 1 or values["top"] + values["bottom"] >= 1:
            raise ValueError("opposing crop margins must leave a visible image")
        self.crop = values
        return self


class MediaAsset(BaseModel):
    audio_rights: Optional[AudioRights] = None
    media_id: str
    resolver_uri: str
    original_name: str
    fingerprint: str
    duration_us: int = Field(ge=0)
    width: int = Field(default=0, ge=0)
    height: int = Field(default=0, ge=0)
    fps_num: int = Field(default=30, gt=0)
    fps_den: int = Field(default=1, gt=0)
    has_audio: Optional[bool] = None
    probe_status: Literal["unprobed", "probed_valid", "probe_failed", "corrupted"] = "unprobed"

    @field_validator("resolver_uri")
    @classmethod
    def managed_relative_uri(cls, value: str) -> str:
        normalized = value.replace("\\", "/")
        parts = normalized.split("/")
        if not normalized or normalized.startswith("/") or ":" in parts[0] or ".." in parts:
            raise ValueError("media resolver_uri must be a managed relative path")
        return normalized


class TimelineWord(BaseModel):
    word: str
    start_us: int = Field(ge=0)
    end_us: int = Field(ge=0)

    @model_validator(mode="after")
    def valid_range(self):
        if self.end_us < self.start_us:
            raise ValueError("word end precedes start")
        return self


class TimelineItem(BaseModel):
    audio: Optional[AudioControls] = None
    item_id: str
    item_type: Literal["video", "caption", "overlay", "audio"]
    timeline_start_us: int = Field(ge=0)
    timeline_end_us: int = Field(ge=0)
    media_id: Optional[str] = None
    enabled: bool = True
    source_in_us: Optional[int] = Field(default=None, ge=0)
    source_out_us: Optional[int] = Field(default=None, ge=0)
    text: str = ""
    style_template_id: Optional[str] = None
    words: List[TimelineWord] = Field(default_factory=list)
    style: Dict[str, Any] = Field(default_factory=dict)
    properties: Dict[str, Any] = Field(default_factory=dict)
    transform: Transform = Field(default_factory=Transform)
    speed_num: int = Field(default=1, gt=0)
    speed_den: int = Field(default=1, gt=0)
    locked: bool = False
    metadata: Dict[str, Any] = Field(default_factory=dict)
    provenance: Provenance = Field(default_factory=Provenance)

    @model_validator(mode="after")
    def valid_item(self):
        if "source_normalization" in self.properties:
            from .source_normalization import SourceNormalization
            if self.item_type != "video":raise ValueError("Source normalization requires video")
            SourceNormalization.model_validate(self.properties["source_normalization"])
        if "sequence_color" in self.properties:
            from sequence_color.contracts import Grade
            if self.item_type != "video":raise ValueError("Sequence color requires video")
            Grade.model_validate(self.properties["sequence_color"])
        if self.timeline_end_us <= self.timeline_start_us:
            raise ValueError(f"item {self.item_id} has an empty or reversed interval")
        if self.item_type in ("video", "audio"):
            if not self.media_id or self.source_in_us is None or self.source_out_us is None:
                raise ValueError(f"{self.item_type} item requires media and source bounds")
            if self.source_out_us <= self.source_in_us:
                raise ValueError(f"item {self.item_id} has invalid source bounds")
            source_duration = self.source_out_us - self.source_in_us
            timeline_duration = self.timeline_end_us - self.timeline_start_us
            if abs(source_duration * self.speed_den - timeline_duration * self.speed_num) > max(self.speed_num, self.speed_den):
                raise ValueError(f"item {self.item_id} source/timeline duration does not match speed")
        return self


class TimelineTrack(BaseModel):
    track_id: str
    kind: Literal["video", "caption", "overlay", "audio"]
    name: str
    locked: bool = False
    muted: bool = False
    items: List[TimelineItem] = Field(default_factory=list)

    @model_validator(mode="after")
    def valid_items(self):
        if any(item.item_type != self.kind for item in self.items):
            raise ValueError(f"track {self.track_id} contains a different item type")
        self.items.sort(key=lambda item: (item.timeline_start_us, item.item_id))
        if self.kind == "video":
            for left, right in zip(self.items, self.items[1:]):
                if left.timeline_end_us > right.timeline_start_us:
                    raise ValueError(f"track {self.track_id} has overlapping items")
        return self


class CanonicalTimeline(BaseModel):
    schema_version: str = "1.0.0"
    project_revision: int = Field(default=1, ge=1)
    time_unit: Literal["microseconds"] = "microseconds"
    fps_num: int = Field(default=30, gt=0)
    fps_den: int = Field(default=1, gt=0)
    duration_us: int = Field(default=0, ge=0)
    output_settings: Dict[str, Any] = Field(default_factory=dict)
    media: Dict[str, MediaAsset] = Field(default_factory=dict)
    project_settings: Dict[str, Any] = Field(default_factory=dict)
    tracks: List[TimelineTrack] = Field(default_factory=list)
    composition: CompositionState = Field(default_factory=CompositionState)

    @model_validator(mode="after")
    def valid_timeline(self):
        ids: set[str] = set()
        track_ids: set[str] = set()
        max_end = 0
        for track in self.tracks:
            if track.track_id in track_ids:
                raise ValueError(f"duplicate track id: {track.track_id}")
            track_ids.add(track.track_id)
            for item in track.items:
                if item.item_id in ids:
                    raise ValueError(f"duplicate item id: {item.item_id}")
                ids.add(item.item_id)
                if item.media_id and item.media_id not in self.media:
                    raise ValueError(f"item {item.item_id} references missing media {item.media_id}")
                if 'caption_recognition_v1' in item.metadata:
                    from caption_recognition_evidence import Evidence
                    if track.kind!='caption':raise ValueError('Speech recognition diagnostics belong to caption items')
                    Evidence.model_validate(item.metadata['caption_recognition_v1'])
                max_end = max(max_end, item.timeline_end_us)
        self.duration_us = max_end
        if 'caption_sequence_review_v1' in self.project_settings:
            from .caption_sequence_review import SequenceRecord
            SequenceRecord.model_validate(self.project_settings['caption_sequence_review_v1'])
        if ('caption_design_v1' in self.project_settings or 'caption_brands_v1' in self.project_settings or
                any('caption_design_v1' in item.style for track in self.tracks if track.kind == 'caption' for item in track.items)):
            from .caption_design import validate_timeline
            validate_timeline(self)
        if 'caption_audio_reviews_v1' in self.project_settings or any('caption_accessibility_v1' in item.metadata for track in self.tracks for item in track.items):
            from .caption_annotations import validate_timeline
            validate_timeline(self)
        from .transitions import validate_transition
        intervals=sorted(validate_transition(self,effect) for effect in self.composition.transitions)
        if any(a[1]>b[0] for a,b in zip(intervals,intervals[1:])):
            raise ValueError("Composition transitions cannot overlap")
        from sequence_color.contracts import validate_composition
        validate_composition(self)
        if any('source_normalization' in item.properties for track in self.tracks for item in track.items):
            from .source_normalization import validate_timeline
            validate_timeline(self)
        if any('typography_v1' in layer.content for layer in self.composition.layers):
            from typography_intelligence.contracts import validate_timeline
            validate_timeline(self)
        return self

    def track(self, kind_or_id: str) -> TimelineTrack:
        for track in self.tracks:
            if track.track_id == kind_or_id or track.kind == kind_or_id:
                return track
        raise KeyError(f"timeline track not found: {kind_or_id}")

    def item(self, item_id: str) -> tuple[TimelineTrack, TimelineItem]:
        for track in self.tracks:
            for item in track.items:
                if item.item_id == item_id:
                    return track, item
        raise KeyError(f"timeline item not found: {item_id}")

    def map_output_to_source(self, output_us: int) -> Optional[Dict[str, Any]]:
        for item in self.track("video").items:
            if item.enabled and item.timeline_start_us <= output_us < item.timeline_end_us:
                offset = output_us - item.timeline_start_us
                source_us = item.source_in_us + int(round(offset * item.speed_num / item.speed_den))
                return {"clip_id": item.item_id, "media_id": item.media_id,
                        "source_us": source_us, "transform": item.transform.model_dump()}
        return None

    def map_source_to_output(self, media_id: str, source_us: int, clip_id: Optional[str] = None) -> Optional[int]:
        for item in self.track("video").items:
            if item.media_id != media_id or (clip_id and item.item_id != clip_id):
                continue
            if item.source_in_us <= source_us < item.source_out_us:
                return item.timeline_start_us + int(round((source_us - item.source_in_us) * item.speed_den / item.speed_num))
        return None
