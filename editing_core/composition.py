"""Renderer-neutral visual composition contracts and deterministic evaluation.

Project-facing RGBA is straight alpha. Compositing temporarily uses
premultiplied values internally and returns straight-alpha RGBA.
"""
from __future__ import annotations

import enum
import math
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
from pydantic import BaseModel, Field, model_validator

from core_contracts import TimeDomain
from .transitions import BoundaryTransition


class LayerType(str, enum.Enum):
    VIDEO_LAYER = "VIDEO_LAYER"
    IMAGE_LAYER = "IMAGE_LAYER"
    TEXT_LAYER = "TEXT_LAYER"
    GRAPHIC_LAYER = "GRAPHIC_LAYER"
    DERIVED_VISUAL_LAYER = "DERIVED_VISUAL_LAYER"


class BlendMode(str, enum.Enum):
    NORMAL = "NORMAL"


class Interpolation(str, enum.Enum):
    LINEAR = "LINEAR"
    HOLD = "HOLD"
    EASE_IN = "EASE_IN"
    EASE_OUT = "EASE_OUT"
    EASE_IN_OUT = "EASE_IN_OUT"
    CUBIC_BEZIER = "CUBIC_BEZIER"


class MaskShape(str, enum.Enum):
    RECTANGLE = "RECTANGLE"
    ELLIPSE = "ELLIPSE"
    POLYGON = "POLYGON"


class TrackingTarget(str, enum.Enum):
    PERSON = "PERSON"
    FACE = "FACE"
    OBJECT = "OBJECT"
    SCREEN_REGION = "SCREEN_REGION"
    CUSTOM_REGION = "CUSTOM_REGION"


class TrackingState(str, enum.Enum):
    AVAILABLE = "AVAILABLE"
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    UNAVAILABLE = "UNAVAILABLE"


class DerivedQuality(str, enum.Enum):
    READY = "READY"
    PARTIAL = "PARTIAL"
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    FAILED = "FAILED"


class Transform2D(BaseModel):
    """Renderer-neutral transform in normalized composition coordinates.

    position ±1 spans half the canvas, scale 1 preserves source size, rotation
    is clockwise degrees, and anchor is normalized within the source bounds.
    """
    position_x: float = Field(default=0.0, ge=-2.0, le=2.0)
    position_y: float = Field(default=0.0, ge=-2.0, le=2.0)
    scale_x: float = Field(default=1.0, gt=0.0, le=8.0)
    scale_y: float = Field(default=1.0, gt=0.0, le=8.0)
    rotation_degrees: float = Field(default=0.0, ge=-3600.0, le=3600.0)
    anchor_x: float = Field(default=0.5, ge=0.0, le=1.0)
    anchor_y: float = Field(default=0.5, ge=0.0, le=1.0)
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)
    crop: Optional[Dict[str, float]] = None

    @model_validator(mode="after")
    def valid_crop(self):
        if self.crop is None:
            return self
        values = {key: float(self.crop.get(key, 0.0)) for key in ("left", "right", "top", "bottom")}
        if any(value < 0 or value >= 1 for value in values.values()):
            raise ValueError("crop margins must be normalized to [0, 1)")
        if values["left"] + values["right"] >= 1 or values["top"] + values["bottom"] >= 1:
            raise ValueError("crop must retain visible pixels")
        self.crop = values
        return self


class Keyframe(BaseModel):
    timestamp_us: int = Field(ge=0)
    value: float
    interpolation: Interpolation = Interpolation.LINEAR
    cubic_bezier: Tuple[float, float, float, float] = (0.25, 0.1, 0.25, 1.0)

    @model_validator(mode="after")
    def finite(self):
        if not math.isfinite(self.value) or any(not math.isfinite(v) for v in self.cubic_bezier):
            raise ValueError("keyframe values must be finite")
        if any(v < 0 or v > 1 for v in self.cubic_bezier):
            raise ValueError("cubic bezier controls must be in [0, 1]")
        return self


class AnimatedProperty(BaseModel):
    property_name: str
    keyframes: List[Keyframe]

    @model_validator(mode="after")
    def valid(self):
        supported = {"position_x", "position_y", "scale_x", "scale_y", "rotation_degrees", "opacity"}
        if self.property_name not in supported:
            raise ValueError(f"unsupported animated property: {self.property_name}")
        self.keyframes.sort(key=lambda item: item.timestamp_us)
        times = [item.timestamp_us for item in self.keyframes]
        if not times or len(times) != len(set(times)):
            raise ValueError("animated property requires unique keyframe timestamps")
        return self

    def evaluate(self, timestamp_us: int) -> float:
        if timestamp_us <= self.keyframes[0].timestamp_us:
            return self.keyframes[0].value
        if timestamp_us >= self.keyframes[-1].timestamp_us:
            return self.keyframes[-1].value
        for left, right in zip(self.keyframes, self.keyframes[1:]):
            if left.timestamp_us <= timestamp_us <= right.timestamp_us:
                if left.interpolation == Interpolation.HOLD:
                    return left.value
                ratio = (timestamp_us - left.timestamp_us) / (right.timestamp_us - left.timestamp_us)
                eased = easing_value(ratio, left.interpolation, left.cubic_bezier)
                value = left.value + (right.value - left.value) * eased
                if not math.isfinite(value):
                    raise ValueError("keyframe evaluation produced a non-finite result")
                return value
        return self.keyframes[-1].value


def easing_value(ratio: float, interpolation: Interpolation,
                 controls: Tuple[float, float, float, float] = (0.25, 0.1, 0.25, 1.0)) -> float:
    t = max(0.0, min(1.0, float(ratio)))
    if interpolation == Interpolation.HOLD:
        return 0.0
    if interpolation == Interpolation.LINEAR:
        return t
    if interpolation == Interpolation.EASE_IN:
        return t * t
    if interpolation == Interpolation.EASE_OUT:
        return 1.0 - (1.0 - t) ** 2
    if interpolation == Interpolation.EASE_IN_OUT:
        return 2 * t * t if t < 0.5 else 1 - ((-2 * t + 2) ** 2) / 2
    x1, y1, x2, y2 = controls
    lo, hi = 0.0, 1.0
    u = t
    for _ in range(24):
        u = (lo + hi) / 2
        x = 3 * (1-u) ** 2 * u * x1 + 3 * (1-u) * u ** 2 * x2 + u ** 3
        if x < t:
            lo = u
        else:
            hi = u
    y = 3 * (1-u) ** 2 * u * y1 + 3 * (1-u) * u ** 2 * y2 + u ** 3
    return max(0.0, min(1.0, y))


class TrackSample(BaseModel):
    timestamp_us: int = Field(ge=0)
    position_x: float = Field(ge=-2.0, le=2.0)
    position_y: float = Field(ge=-2.0, le=2.0)
    bounds: Optional[Tuple[float, float, float, float]] = None
    confidence: float = Field(ge=0.0, le=1.0)


class VisualTrack(BaseModel):
    track_id: str
    target: TrackingTarget
    samples: List[TrackSample]
    min_confidence: float = Field(default=0.6, ge=0.0, le=1.0)
    max_gap_us: int = Field(default=1_000_000, ge=1)
    provenance: Dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def ordered(self):
        self.samples.sort(key=lambda item: item.timestamp_us)
        if len({s.timestamp_us for s in self.samples}) != len(self.samples):
            raise ValueError("track sample timestamps must be unique")
        return self

    def evaluate(self, timestamp_us: int) -> "TrackEvaluation":
        if not self.samples or timestamp_us < self.samples[0].timestamp_us or timestamp_us > self.samples[-1].timestamp_us:
            return TrackEvaluation(state=TrackingState.UNAVAILABLE, reason="outside analyzed tracking interval")
        for sample in self.samples:
            if sample.timestamp_us == timestamp_us:
                if sample.confidence < self.min_confidence:
                    return TrackEvaluation(state=TrackingState.LOW_CONFIDENCE, confidence=sample.confidence,
                                           reason="sample confidence below threshold")
                return TrackEvaluation(state=TrackingState.AVAILABLE, position_x=sample.position_x,
                                       position_y=sample.position_y, bounds=sample.bounds,
                                       confidence=sample.confidence)
        for left, right in zip(self.samples, self.samples[1:]):
            if left.timestamp_us < timestamp_us < right.timestamp_us:
                if right.timestamp_us - left.timestamp_us > self.max_gap_us:
                    return TrackEvaluation(state=TrackingState.UNAVAILABLE, reason="tracking sample gap too large")
                confidence = min(left.confidence, right.confidence)
                if confidence < self.min_confidence:
                    return TrackEvaluation(state=TrackingState.LOW_CONFIDENCE, confidence=confidence,
                                           reason="interpolated confidence below threshold")
                ratio = (timestamp_us - left.timestamp_us) / (right.timestamp_us - left.timestamp_us)
                bounds = None
                if left.bounds and right.bounds:
                    bounds = tuple(a + (b-a)*ratio for a, b in zip(left.bounds, right.bounds))
                return TrackEvaluation(state=TrackingState.AVAILABLE,
                    position_x=left.position_x + (right.position_x-left.position_x)*ratio,
                    position_y=left.position_y + (right.position_y-left.position_y)*ratio,
                    bounds=bounds, confidence=confidence)
        return TrackEvaluation(state=TrackingState.UNAVAILABLE, reason="missing tracking interval")


class TrackEvaluation(BaseModel):
    state: TrackingState
    position_x: Optional[float] = None
    position_y: Optional[float] = None
    bounds: Optional[Tuple[float, float, float, float]] = None
    confidence: Optional[float] = None
    reason: str = ""


class TrackBinding(BaseModel):
    track_id: str
    bind_position: bool = True
    offset_x: float = 0.0
    offset_y: float = 0.0


class Mask(BaseModel):
    mask_id: str
    shape: MaskShape
    points: List[Tuple[float, float]]
    feather: float = Field(default=0.0, ge=0.0, le=0.5)
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)
    invert: bool = False
    enabled: bool = True
    start_us: Optional[int] = Field(default=None, ge=0)
    end_us: Optional[int] = Field(default=None, ge=0)
    tracking_binding: Optional[TrackBinding] = None
    provenance: Dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def geometry(self):
        minimum = 3 if self.shape == MaskShape.POLYGON else 2
        if len(self.points) < minimum or any(x < 0 or x > 1 or y < 0 or y > 1 for x, y in self.points):
            raise ValueError("mask geometry must use normalized points")
        if self.start_us is not None and self.end_us is not None and self.end_us <= self.start_us:
            raise ValueError("mask interval must have positive duration")
        return self


class DerivedVisualAsset(BaseModel):
    derived_asset_id: str
    source_media_id: str
    source_start_us: int = Field(ge=0)
    source_end_us: int = Field(gt=0)
    matte_reference: str
    track_id: Optional[str] = None
    generation_method: str
    confidence: float = Field(ge=0.0, le=1.0)
    quality_status: DerivedQuality
    warnings: List[str] = Field(default_factory=list)
    version: str = "1.0.0"
    provenance: Dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def valid_interval(self):
        if self.source_end_us <= self.source_start_us:
            raise ValueError("derived asset source interval must have positive duration")
        return self


class CompositionLayer(BaseModel):
    layer_id: str
    layer_type: LayerType
    source_media_id: Optional[str] = None
    source_item_id: Optional[str] = None
    derived_asset_id: Optional[str] = None
    timeline_start_us: int = Field(ge=0)
    timeline_end_us: int = Field(gt=0)
    z_order: int = 0
    enabled: bool = True
    locked: bool = False
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)
    transform: Transform2D = Field(default_factory=Transform2D)
    animations: Dict[str, AnimatedProperty] = Field(default_factory=dict)
    masks: List[Mask] = Field(default_factory=list)
    tracking_binding: Optional[TrackBinding] = None
    blend_mode: BlendMode = BlendMode.NORMAL
    content: Dict[str, Any] = Field(default_factory=dict)
    originating_action_id: Optional[str] = None
    originating_candidate_id: Optional[str] = None
    provenance: Dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def valid(self):
        if self.timeline_end_us <= self.timeline_start_us:
            raise ValueError("composition layer interval must have positive duration")
        if 'typography_v1' in self.content:
            from typography_intelligence.contracts import validate_layer
            validate_layer(self)
        for name, animation in self.animations.items():
            if name != animation.property_name:
                raise ValueError("animation map key must equal property_name")
        return self


class CompositionState(BaseModel):
    schema_version: str = "1.0.0"
    keyframe_time_domain: TimeDomain = TimeDomain.OUTPUT_TIMELINE_TIME
    layers: List[CompositionLayer] = Field(default_factory=list)
    transitions: List[BoundaryTransition] = Field(default_factory=list)
    tracks: List[VisualTrack] = Field(default_factory=list)
    derived_assets: List[DerivedVisualAsset] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_ids(self):
        for values, label in ((self.layers, "layer_id"), (self.transitions, "transition_id"), (self.tracks, "track_id"),
                              (self.derived_assets, "derived_asset_id")):
            ids = [getattr(value, label) for value in values]
            if len(ids) != len(set(ids)):
                raise ValueError(f"duplicate composition {label}")
        self.layers.sort(key=lambda item: (item.z_order, item.layer_id))
        derived_ids = {item.derived_asset_id for item in self.derived_assets}
        for layer in self.layers:
            if layer.layer_type == LayerType.DERIVED_VISUAL_LAYER:
                if not layer.derived_asset_id:
                    raise ValueError("derived visual layer requires derived_asset_id")
                if layer.derived_asset_id not in derived_ids:
                    raise ValueError("derived visual layer references an unknown derived asset")
        return self

    def layer(self, layer_id: str) -> CompositionLayer:
        return next(layer for layer in self.layers if layer.layer_id == layer_id)


class ResolvedCompositionItem(BaseModel):
    layer_id: str
    z_order: int
    transform: Transform2D
    opacity: float
    masks: List[Mask]
    tracking: Optional[TrackEvaluation] = None
    mask_tracking: Dict[str, TrackEvaluation] = Field(default_factory=dict)
    source_media_id: Optional[str] = None
    derived_asset_id: Optional[str] = None
    layer_type: LayerType
    content: Dict[str, Any]


class CompositionEvaluator:
    def evaluate_item(self, item: CompositionLayer, timestamp_us: int,
                      tracks: Dict[str, VisualTrack]) -> Optional[ResolvedCompositionItem]:
        if not item.enabled or not item.timeline_start_us <= timestamp_us < item.timeline_end_us:
            return None
        values = item.transform.model_dump()
        for name, animation in item.animations.items():
            values[name] = animation.evaluate(timestamp_us)
        tracking = None
        if item.tracking_binding:
            track = tracks.get(item.tracking_binding.track_id)
            tracking = track.evaluate(timestamp_us) if track else TrackEvaluation(
                state=TrackingState.UNAVAILABLE, reason="bound track does not exist")
            if tracking.state == TrackingState.AVAILABLE and item.tracking_binding.bind_position:
                values["position_x"] += tracking.position_x + item.tracking_binding.offset_x
                values["position_y"] += tracking.position_y + item.tracking_binding.offset_y
        resolved_masks = []
        mask_tracking = {}
        for mask in item.masks:
            if not mask.enabled or (mask.start_us is not None and timestamp_us < mask.start_us) or \
                    (mask.end_us is not None and timestamp_us >= mask.end_us):
                continue
            resolved_mask = mask
            if mask.tracking_binding:
                bound_track = tracks.get(mask.tracking_binding.track_id)
                result = bound_track.evaluate(timestamp_us) if bound_track else TrackEvaluation(
                    state=TrackingState.UNAVAILABLE, reason="bound mask track does not exist")
                mask_tracking[mask.mask_id] = result
                if result.state == TrackingState.AVAILABLE and mask.tracking_binding.bind_position:
                    # Track position uses the same normalized composition coordinate
                    # system as transforms. Mask geometry uses [0, 1], hence / 2.
                    dx = (result.position_x + mask.tracking_binding.offset_x) / 2
                    dy = (result.position_y + mask.tracking_binding.offset_y) / 2
                    shifted = [(max(0.0, min(1.0, x + dx)), max(0.0, min(1.0, y + dy)))
                               for x, y in mask.points]
                    resolved_mask = mask.model_copy(update={"points": shifted})
            resolved_masks.append(resolved_mask)
        transform = Transform2D.model_validate(values)
        return ResolvedCompositionItem(
            layer_id=item.layer_id, z_order=item.z_order, transform=transform,
            opacity=max(0.0, min(1.0, item.opacity * transform.opacity)), masks=resolved_masks,
            tracking=tracking, mask_tracking=mask_tracking, source_media_id=item.source_media_id,
            derived_asset_id=item.derived_asset_id, layer_type=item.layer_type,
            content=item.content,
        )

    def evaluate(self, composition: CompositionState, timestamp_us: int) -> List[ResolvedCompositionItem]:
        tracks = {track.track_id: track for track in composition.tracks}
        resolved = [self.evaluate_item(item, timestamp_us, tracks) for item in composition.layers]
        return sorted((item for item in resolved if item), key=lambda item: (item.z_order, item.layer_id))


def alpha_over(background: np.ndarray, foreground: np.ndarray) -> np.ndarray:
    # Straight-alpha over is local. Avoid floating-point work on the empty
    # portion of a text/graphics canvas while preserving transparent RGB=0.
    x,y,w,h=cv2.boundingRect(foreground[...,3])
    if w==0 or h==0:
        out=background.copy();out[out[...,3]==0]=0
        return out
    if w*h < background.shape[0]*background.shape[1]:
        out=background.copy();out[out[...,3]==0]=0
        out[y:y+h,x:x+w]=alpha_over(background[y:y+h,x:x+w],foreground[y:y+h,x:x+w])
        return out
    bg = background.astype(np.float32) / 255.0
    fg = foreground.astype(np.float32) / 255.0
    ba, fa = bg[..., 3:4], fg[..., 3:4]
    out_a = fa + ba * (1-fa)
    premult = fg[..., :3] * fa + bg[..., :3] * ba * (1-fa)
    out_rgb = np.divide(premult, out_a, out=np.zeros_like(premult), where=out_a > 1e-8)
    return np.clip(np.concatenate([out_rgb, out_a], axis=2) * 255.0 + 0.5, 0, 255).astype(np.uint8)


class CompositionRenderer:
    """Canonical layer evaluation with optional exact pixel composition."""
    def __init__(self, width: int, height: int, *, executor=None, cancel=None):
        self.width, self.height = width, height
        self.evaluator = CompositionEvaluator()
        self.executor, self.cancel = executor, cancel

    def _graphic(self, item: ResolvedCompositionItem) -> np.ndarray:
        frame = np.zeros((self.height, self.width, 4), np.uint8)
        color = tuple(item.content.get("color_rgba", [255, 255, 255, 255]))
        shape = item.content.get("shape", "rectangle")
        if shape == "ellipse":
            cv2.ellipse(frame, (self.width//2, self.height//2), (self.width//5, self.height//5), 0, 0, 360, color, -1)
        elif shape in ("line", "arrow"):
            cv2.arrowedLine(frame, (self.width//4, self.height//2), (3*self.width//4, self.height//2), color,
                            int(item.content.get("thickness", 4)), tipLength=0.2)
        else:
            cv2.rectangle(frame, (self.width//4, self.height//4), (3*self.width//4, 3*self.height//4), color, -1)
        return frame

    def _text(self, item: ResolvedCompositionItem) -> np.ndarray:
        frame = np.zeros((self.height, self.width, 4), np.uint8)
        color = tuple(item.content.get("color_rgba", [255, 255, 255, 255]))
        cv2.putText(frame, str(item.content.get("text", "TEXT")), (self.width//8, self.height//2),
                    cv2.FONT_HERSHEY_SIMPLEX, float(item.content.get("font_scale", 1.0)), color,
                    int(item.content.get("thickness", 2)), cv2.LINE_AA)
        return frame

    def _mask_alpha(self, mask: Mask) -> np.ndarray:
        alpha = np.zeros((self.height, self.width), np.float32)
        points = np.array([(round(x*(self.width-1)), round(y*(self.height-1))) for x, y in mask.points], np.int32)
        if mask.shape == MaskShape.RECTANGLE:
            cv2.rectangle(alpha, tuple(points[0]), tuple(points[1]), 1.0, -1)
        elif mask.shape == MaskShape.ELLIPSE:
            left, top = points[0]; right, bottom = points[1]
            cv2.ellipse(alpha, ((left+right)//2, (top+bottom)//2),
                        (abs(right-left)//2, abs(bottom-top)//2), 0, 0, 360, 1.0, -1)
        else:
            cv2.fillPoly(alpha, [points], 1.0)
        if mask.feather > 0:
            sigma = max(0.5, mask.feather * min(self.width, self.height))
            alpha = cv2.GaussianBlur(alpha, (0, 0), sigmaX=sigma, sigmaY=sigma)
        if mask.invert:
            alpha = 1.0 - alpha
        return 1.0 - mask.opacity + mask.opacity * alpha

    def _transform(self, source: np.ndarray, transform: Transform2D) -> np.ndarray:
        if (not transform.crop and source.shape[:2]==(self.height,self.width)
            and transform.scale_x==transform.scale_y==1 and transform.rotation_degrees==0
            and transform.position_x==transform.position_y==0 and transform.anchor_x==transform.anchor_y==.5):
            return source.copy()
        if transform.crop:
            height, width = source.shape[:2]
            left = round(transform.crop["left"] * width)
            right = width - round(transform.crop["right"] * width)
            top = round(transform.crop["top"] * height)
            bottom = height - round(transform.crop["bottom"] * height)
            source = source[top:bottom, left:right]
        if source.shape[:2] != (self.height, self.width):
            source = cv2.resize(source, (self.width, self.height), interpolation=cv2.INTER_LINEAR)
        anchor = np.array([transform.anchor_x * self.width, transform.anchor_y * self.height], np.float64)
        angle = math.radians(transform.rotation_degrees)
        linear = np.array([[math.cos(angle)*transform.scale_x, math.sin(angle)*transform.scale_y],
                           [-math.sin(angle)*transform.scale_x, math.cos(angle)*transform.scale_y]])
        destination = np.array([(0.5 + transform.position_x/2)*self.width,
                                (0.5 + transform.position_y/2)*self.height])
        translation = destination - linear @ anchor
        matrix = np.concatenate([linear, translation[:, None]], axis=1)
        return cv2.warpAffine(source, matrix, (self.width, self.height), flags=cv2.INTER_LINEAR,
                              borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0, 0))

    def render(self, composition: CompositionState, timestamp_us: int,
               sources: Dict[str, np.ndarray], *, background=None) -> np.ndarray:
        items = self.evaluator.evaluate(composition, timestamp_us)
        factory = lambda: self._layers(composition, timestamp_us, sources, items)
        if self.executor is not None and items:
            return self.executor.compose(factory, (self.height, self.width, 4),
                                         layer_count=len(items), background=background, cancel=self.cancel)
        canvas = np.zeros((self.height, self.width, 4), np.uint8)
        for layer in factory():
            canvas = alpha_over(canvas, layer)
        return alpha_over(background, canvas) if background is not None else canvas

    def _layers(self, composition, timestamp_us, sources, items):
        for item in items:
            if self.cancel and self.cancel():
                raise RuntimeError('Obsolete/cancelled composition')
            if item.layer_type == LayerType.GRAPHIC_LAYER:
                source = self._graphic(item)
            elif item.layer_type == LayerType.TEXT_LAYER:
                if 'typography_v1' in item.content:
                    from typography_intelligence.rendering import render as render_typography
                    original = composition.layer(item.layer_id)
                    source = render_typography(item.content['typography_v1'], self.width, self.height,
                                               timestamp_us-original.timeline_start_us,
                                               original.timeline_end_us-original.timeline_start_us)
                else:
                    source = self._text(item)
            else:
                key = item.derived_asset_id or item.source_media_id or item.layer_id
                source = sources.get(key)
                if source is None:
                    raise KeyError(f"composition source unavailable: {key}")
                source = source.copy()
            if source.shape[2] == 3:
                source = np.dstack([source, np.full(source.shape[:2], 255, np.uint8)])
            layer = self._transform(source, item.transform)
            alpha = layer[..., 3].astype(np.float32) / 255.0
            for mask in item.masks:
                alpha *= self._mask_alpha(mask)
            alpha *= item.opacity
            layer[..., 3] = np.clip(alpha*255 + 0.5, 0, 255).astype(np.uint8)
            yield layer

    def render_preview(self, *args, **kwargs) -> np.ndarray:
        return self.render(*args, **kwargs)

    def render_cpu_export_frame(self, *args, **kwargs) -> np.ndarray:
        return self.render(*args, **kwargs)

    def render_hybrid_export_frame(self, *args, **kwargs) -> np.ndarray:
        return self.render(*args, **kwargs)


def advanced_composition_capabilities() -> Dict[str, Any]:
    return {
        "supports_layers": True, "supports_keyframes": True, "supports_masks": True,
        "supports_alpha": True, "supports_tracking_binding": True,
        "supports_cutout_layer": True,
        "preview": {"supported": True, "implementation": "cpu_reference"},
        "cpu": {"supported": True},
        "hybrid": {"supported": True, "composition": "canonical_cpu_layers_with_optional_exact_opencl_alpha",
                   "encoding": "hardware_when_available", "gpu_admission": "exact_pixel_parity_and_host_inclusive_speed"},
        "gpu": {"supported": False, "fallback": "hybrid_or_cpu", "reason": "GPU compositor has no mask/keyframe implementation"},
        "tracking": {"contract": True, "production_cv_tracker": False},
        "segmentation": {"derived_asset_contract": True, "neural_segmentation": False},
    }


def composite_boundary_frames(outgoing: np.ndarray, incoming: np.ndarray, progress: float, transition,
                              foreground_alpha: np.ndarray | None = None) -> np.ndarray:
    """Opaque primary frames, same canonical compositor. Exact endpoints.

    Directional blur is a bounded spatial shutter approximation, never claimed
    as optical-flow frame synthesis. Match/light families use real source light.
    """
    p=float(np.clip(progress,0,1))
    if p<=0:return outgoing.copy()
    if p>=1:return incoming.copy()
    if transition.family=='occlusion_reveal':
        # The cut occurs behind a verified, nearly full-frame foreground.
        # Afterwards its actual source alpha uncovers the other real shot.
        # No dissolve envelope or spatially invented reveal matte is used.
        if p<.5:return outgoing.copy()
        if foreground_alpha is None:
            raise ValueError('Foreground reveal requires its projected source alpha')
        if outgoing.shape!=incoming.shape or foreground_alpha.shape!=outgoing.shape[:2] or foreground_alpha.dtype!=np.uint8:
            raise ValueError('Foreground reveal alpha must match the canonical picture raster')
        alpha=foreground_alpha.astype(np.float32)[...,None]/255.0
        return np.clip(np.rint(outgoing.astype(np.float32)*alpha+incoming.astype(np.float32)*(1-alpha)),0,255).astype(np.uint8)
    if transition.strength<=0:return outgoing.copy() if p<.5 else incoming.copy()
    soft=float(np.clip((p-.5)/transition.strength+.5,0,1))
    blend=soft*soft*(3-2*soft)
    a=outgoing.astype(np.float32);b=incoming.astype(np.float32)
    if transition.family=='directional_bridge' and transition.strength>0:
        h,w=a.shape[:2];envelope=math.sin(math.pi*p)**2
        dx,dy=transition.direction_x,transition.direction_y
        norm=math.hypot(dx,dy)
        if norm>1e-8:
            dx,dy=dx/norm,dy/norm
            length=max(1,round(min(w,h)*.045*transition.strength*envelope))
            radius=max(1,length);kernel=np.zeros((2*radius+1,2*radius+1),np.float32)
            cv2.line(kernel,(radius-round(dx*radius),radius-round(dy*radius)),
                     (radius+round(dx*radius),radius+round(dy*radius)),1.,1)
            kernel/=kernel.sum()
            a=cv2.filter2D(a,-1,kernel,borderType=cv2.BORDER_REPLICATE)
            b=cv2.filter2D(b,-1,kernel,borderType=cv2.BORDER_REPLICATE)
    return np.clip(np.rint(a*(1-blend)+b*blend),0,255).astype(np.uint8)
