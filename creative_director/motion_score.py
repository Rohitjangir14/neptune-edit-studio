"""Authored motion groups compiled into the existing canonical composition.

No renderer, font fallback, project writer, subject tracker or creative provider
is introduced. The parent Director reviews one complete composition; its bounded
children are then expanded transactionally, rather than competing as unrelated
caption candidates. Preflight is technical evidence, never creative acceptance.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import shutil
import tempfile
import uuid
from fractions import Fraction
from pathlib import Path
from typing import Literal

import cv2
import numpy as np
from pydantic import Field, model_validator

from .contracts import Actor
from color_vnext.contracts import Strict
from editing_core.actions import EditAction
from editing_core.composition import (
    AnimatedProperty, CompositionLayer, CompositionRenderer, CompositionState,
    Interpolation, Keyframe, Transform2D, alpha_over, easing_value,
)
from editing_core.provenance import content_sha256, object_sha256
from editing_core.rendering import output_dimensions
from editing_core.timebase import output_frame_time_us
from performance_pipeline.runtime import Runtime
from typography_intelligence.contracts import Box, Typography
from typography_intelligence.director import Region
from typography_intelligence.rendering import render as render_typography
from typography_intelligence import readability as text_readability

POLICY = 'director-motion-score-1'
TAG = 'director_motion_score'
_CHANNELS = ('x', 'y', 'scale', 'rotation', 'opacity')
_TRANSFORM_CHANNELS = ('position_x', 'position_y', 'scale_x', 'scale_y',
                       'rotation_degrees', 'opacity')


class MotionKey(Strict):
    """An authored target. x/y displace by a fraction of the full canvas.

    The left key owns the following interpolation segment, as in canonical
    AnimatedProperty. Explicit intermediate targets express anticipation and
    settling; there is no hidden spring simulation or stochastic motion.
    """
    at: float = Field(ge=0, le=1)
    x: float = Field(default=0, ge=-.5, le=.5)
    y: float = Field(default=0, ge=-.5, le=.5)
    scale: float = Field(default=1, ge=.5, le=1.8)
    rotation: float = Field(default=0, ge=-45, le=45)
    opacity: float = Field(default=1, ge=0, le=1)
    easing: Literal['HOLD', 'LINEAR', 'EASE_IN', 'EASE_OUT', 'EASE_IN_OUT',
                    'CUBIC_BEZIER'] = 'EASE_IN_OUT'
    cubic_bezier: tuple[float, float, float, float] = (.25, .1, .25, 1)

    @model_validator(mode='after')
    def curve(self):
        if any(not math.isfinite(v) or not 0 <= v <= 1 for v in self.cubic_bezier):
            raise ValueError('Canonical cubic Bezier controls must be finite and in [0, 1]')
        return self


def _identity_keys():
    return [MotionKey(at=0), MotionKey(at=1)]


def _ordered(keys):
    if keys[0].at != 0 or keys[-1].at != 1:
        raise ValueError('Authored keys must include local phase endpoints 0 and 1')
    if any(b.at - a.at < .0001 for a, b in zip(keys, keys[1:])):
        raise ValueError('Motion keys must be strictly ordered and sufficiently distinct')


class ElementPhase(Strict):
    offset: float = Field(default=0, ge=0, lt=1)
    duration: float = Field(default=1, ge=.03, le=1)

    @model_validator(mode='after')
    def fits(self):
        if self.offset + self.duration > 1.000000001:
            raise ValueError('Element phase exceeds the authored group interval')
        return self


class MotionElement(Strict):
    element_id: str = Field(pattern=r'^[A-Za-z][A-Za-z0-9_-]{0,63}$')
    kind: Literal['text', 'rectangle', 'ellipse']
    box: Box
    typography: Typography | None = None
    color_rgba: tuple[int, int, int, int] = (247, 237, 219, 255)
    phase: ElementPhase = Field(default_factory=ElementPhase)
    keyframes: list[MotionKey] = Field(default_factory=_identity_keys, min_length=2, max_length=12)
    reason: str = Field(min_length=20, max_length=1500)

    @model_validator(mode='before')
    @classmethod
    def text_box(cls, value):
        if isinstance(value, dict) and value.get('kind') == 'text' and isinstance(value.get('typography'), dict):
            value = copy.deepcopy(value)
            value['typography'].setdefault('box', value.get('box'))
        return value

    @model_validator(mode='after')
    def content(self):
        _ordered(self.keyframes)
        if any(not 0 <= c <= 255 for c in self.color_rgba):
            raise ValueError('Invalid graphic RGBA')
        if self.kind == 'text':
            if self.typography is None or self.typography.box != self.box:
                raise ValueError('Text requires the real typography specification and matching box')
            t = self.typography
            if not t.text.strip():
                raise ValueError('A text element needs nonempty authored copy')
            if t.purpose not in {'hook', 'story', 'context', 'emphasis', 'cta'} or t.lyric or t.word_cues:
                raise ValueError('Motion score supports nonfactual editorial copy; facts, brands and lyrics need separate evidence')
            if t.motion.kind != 'still' or t.choreography or t.graphics or t.rule or t.scrim:
                raise ValueError('Static typography shaping only: the motion score owns the single animation clock')
        elif self.typography is not None:
            raise ValueError('Graphic elements cannot contain typography')
        return self


class MotionScore(Strict):
    version: Literal['director-motion-score-1'] = POLICY
    group_id: str = Field(pattern=r'^[A-Za-z][A-Za-z0-9_-]{0,63}$')
    start_us: int = Field(ge=0)
    end_us: int = Field(gt=0)
    style: Literal['restrained', 'expressive']
    rationale: str = Field(min_length=30, max_length=3000)
    copy_grounding: str = Field(min_length=30, max_length=3000)
    actor: Actor
    source_item_ids: list[str] = Field(min_length=1, max_length=12)
    # Explicit operator-reviewed regions; these are not generated tracks/mattes.
    regions: list[Region] = Field(default_factory=list, max_length=100)
    semantic_interval_reviewed: bool = False
    safe_box: Box | None = None
    hold_start: float = Field(default=.25, ge=0, lt=1)
    hold_end: float = Field(default=.8, gt=0, le=1)
    group_anchor: tuple[float, float] = (.5, .5)
    group_keyframes: list[MotionKey] = Field(default_factory=_identity_keys, min_length=2, max_length=12)
    elements: list[MotionElement] = Field(min_length=1, max_length=8)

    @model_validator(mode='after')
    def coherent(self):
        if not 900000 <= self.end_us - self.start_us <= 12000000:
            raise ValueError('Motion group interval must be .9–12 seconds')
        if len(set(self.source_item_ids)) != len(self.source_item_ids):
            raise ValueError('Duplicate source item citation')
        if len({e.element_id for e in self.elements}) != len(self.elements):
            raise ValueError('Motion element IDs must be unique')
        if any(not math.isfinite(v) or not 0 <= v <= 1 for v in self.group_anchor):
            raise ValueError('Group anchor must lie on the normalized canvas')
        _ordered(self.group_keyframes)
        text = [e for e in self.elements if e.kind == 'text']
        if not text:
            raise ValueError('This editorial motion score requires at least one grounded text element')
        words = sum(len(e.typography.text.split()) for e in text)
        if sum(len(e.typography.text) for e in text) > 240:
            raise ValueError('Complete authored message exceeds the bounded typography copy scope')
        if self.hold_start >= self.hold_end or (self.hold_end - self.hold_start) * (self.end_us - self.start_us) < max(900000, words * 180000):
            raise ValueError('Motion needs sufficient complete-message reading hold')
        if self.style == 'restrained':
            if len(self.elements) > 4:
                raise ValueError('Restrained composition is bounded to four deliberate elements')
            for key in self.group_keyframes + [k for e in self.elements for k in e.keyframes]:
                if abs(key.x) > .08 or abs(key.y) > .08 or abs(key.rotation) > 4 or not .85 <= key.scale <= 1.15:
                    raise ValueError('Restrained motion exceeds its displacement/rotation/scale authority')
        return self


def _score(value):
    return value if isinstance(value, MotionScore) else MotionScore.model_validate(value)


def _pose(keys, at):
    if at <= 0:
        return {k: getattr(keys[0], k) for k in _CHANNELS}
    if at >= 1:
        return {k: getattr(keys[-1], k) for k in _CHANNELS}
    for left, right in zip(keys, keys[1:]):
        if left.at <= at < right.at:
            t = easing_value((at - left.at) / (right.at - left.at),
                             Interpolation(left.easing), left.cubic_bezier)
            return {k: getattr(left, k) + (getattr(right, k) - getattr(left, k)) * t
                    for k in _CHANNELS}
    return {k: getattr(keys[-1], k) for k in _CHANNELS}


def _rotation(angle):
    # Exactly the canonical image-coordinate affine convention, not a second
    # interpretation of the documented clockwise transform.
    a = math.radians(angle)
    return np.array([[math.cos(a), math.sin(a)], [-math.sin(a), math.cos(a)]])


def resolved_transform(score, element, width, height, progress):
    """Compose uniform parent and child affine transforms without shear.

    Canonical destination=(.5+position/2)*canvas. Text uses its authored box
    centre as source anchor; existing graphic primitives use canvas centre.
    """
    score = _score(score)
    element = element if isinstance(element, MotionElement) else MotionElement.model_validate(element)
    group = _pose(score.group_keyframes, progress)
    local = (progress - element.phase.offset) / element.phase.duration
    child = _pose(element.keyframes, local)
    dimensions = np.array([width, height], dtype=float)
    centre = np.array([element.box.x + element.box.width / 2,
                       element.box.y + element.box.height / 2]) * dimensions
    pivot = np.array(score.group_anchor) * dimensions
    destination = pivot + np.array([group['x'], group['y']]) * dimensions
    destination += group['scale'] * (_rotation(group['rotation']) @
                                    (centre + np.array([child['x'], child['y']]) * dimensions - pivot))
    if element.kind == 'text':
        anchor = centre / dimensions
        sx = sy = 1.
    else:
        anchor = np.array([.5, .5])
        # Current rectangle occupies half of each canvas dimension, ellipse .4.
        base = .5 if element.kind == 'rectangle' else .4
        sx, sy = element.box.width / base, element.box.height / base
    return Transform2D(position_x=2 * (destination[0] / width - .5),
                       position_y=2 * (destination[1] / height - .5),
                       scale_x=sx * child['scale'] * group['scale'],
                       scale_y=sy * child['scale'] * group['scale'],
                       rotation_degrees=child['rotation'] + group['rotation'],
                       anchor_x=float(anchor[0]), anchor_y=float(anchor[1]),
                       opacity=group['opacity'] * child['opacity'])


def _frame_times(score, fps_num, fps_den):
    if not isinstance(fps_num, int) or not isinstance(fps_den, int) or fps_num <= 0 or fps_den <= 0 or not 1 <= Fraction(fps_num, fps_den) <= 60:
        raise ValueError('Motion compilation supports an explicit rational 1–60 fps clock')
    first = max(0, math.floor(Fraction(score.start_us * fps_num, 1000000 * fps_den)) - 1)
    last = math.ceil(Fraction(score.end_us * fps_num, 1000000 * fps_den)) + 1
    result = [(i, output_frame_time_us(i, fps_num, fps_den)) for i in range(first, last + 1)]
    result = [(i, t) for i, t in result if score.start_us <= t < score.end_us]
    if not result or len(result) > 720:
        raise ValueError('Motion score exceeds the bounded 720-output-frame preparation')
    return result


def _layer_identity(layer):
    raw = layer.model_dump(mode='json')
    for key in ('provenance', 'originating_action_id', 'originating_candidate_id'):
        raw.pop(key, None)
    raw['content'].pop(TAG, None)
    return object_sha256(raw)


def compile_score(score, width, height, fps_num=30, fps_den=1):
    """Return real canonical children; this pure compilation does not approve.

    Parent/child products cannot in general be represented by one scalar Bezier.
    They are sampled at the exact global output grid and every authored knot,
    then stored as editable canonical linear keys. This is exact on this FPS
    grid; subframe interpolation is a piecewise-linear approximation. Recompile
    after changing FPS rather than claiming exact continuous affine curves.
    """
    score = _score(score)
    if not isinstance(width, int) or not isinstance(height, int) or min(width, height) < 16 or max(width, height) > 8192:
        raise ValueError('Motion compilation needs bounded real output dimensions')
    frames = _frame_times(score, fps_num, fps_den)
    duration = score.end_us - score.start_us
    times = {score.start_us, score.end_us, *(t for _, t in frames)}
    times.update(score.start_us + round(k.at * duration) for k in score.group_keyframes)
    for element in score.elements:
        times.update(score.start_us + round((element.phase.offset + k.at * element.phase.duration) * duration)
                     for k in element.keyframes)
    times = sorted(times)
    digest = object_sha256(score.model_dump(mode='json'))
    layers = []
    for z, element in enumerate(score.elements):
        states = [resolved_transform(score, element, width, height, (t - score.start_us) / duration) for t in times]
        animations = {name: AnimatedProperty(property_name=name,
                       keyframes=[Keyframe(timestamp_us=t, value=getattr(state, name), interpolation='LINEAR')
                                  for t, state in zip(times, states)]) for name in _TRANSFORM_CHANNELS}
        content = ({'typography_v1': element.typography.model_dump(mode='json')} if element.kind == 'text'
                   else {'shape': element.kind, 'color_rgba': list(element.color_rgba)})
        content[TAG] = {'policy': POLICY, 'group_id': score.group_id, 'element_id': element.element_id,
                        'score_sha256': digest, 'score': score.model_dump(mode='json'),
                        'fps_num': fps_num, 'fps_den': fps_den,
                        'compiled_dimensions': [width, height], 'compiled_identity': ''}
        layer = CompositionLayer(layer_id='motion_' + object_sha256([score.group_id, element.element_id, digest])[:24],
                    layer_type='TEXT_LAYER' if element.kind == 'text' else 'GRAPHIC_LAYER',
                    timeline_start_us=score.start_us, timeline_end_us=score.end_us, z_order=z,
                    transform=states[0], animations=animations, content=content,
                    provenance={'origin': 'model_assisted', 'system': POLICY, 'group_id': score.group_id,
                                'author': score.actor.model_dump(mode='json'), 'human_acceptance': False})
        layer.content[TAG]['compiled_identity'] = _layer_identity(layer)
        layers.append(layer)
    return layers


def score_actions(score, width, height, fps_num=30, fps_den=1, *, z_order=1):
    """Expand ONE reviewed editorial composition into a bounded action set.

    The parent Director owns source/revision/creative review and transaction
    admission. Do not feed these siblings separately to legacy TypeBudgets or
    impersonate USER to evade its same-family conflict policy.
    """
    score = _score(score)
    actions = []
    for layer in compile_score(score, width, height, fps_num, fps_den):
        layer.z_order += z_order
        layer.content[TAG]['compiled_identity'] = _layer_identity(layer)
        actions.append(EditAction(action_id='add_' + layer.layer_id, action_type='ADD_COMPOSITION_LAYER',
                       interval={'start_us': score.start_us, 'end_us': score.end_us},
                       parameters={'layer': layer.model_dump(mode='json')}, origin='model_assisted',
                       reason=score.rationale, confidence=.9, created_at=0,
                       evidence=[{'copy_grounding': score.copy_grounding, 'source_item_ids': score.source_item_ids}],
                       metadata={'motion_group_id': score.group_id, 'requires_group_review': True,
                                 'author': score.actor.model_dump(mode='json')}))
    return actions


def replacement_actions(score, timeline, width, height, fps_num=30, fps_den=1):
    """Remove exactly the previous unmodified owned group, then add its revision.

    Existing animation update merges keys. Remove/add in the same canonical
    transaction avoids stale keys and gives ordinary undo one complete group.
    """
    score = _score(score)
    owned = [l for l in timeline.composition.layers if l.content.get(TAG, {}).get('group_id') == score.group_id]
    for layer in owned:
        tag = layer.content[TAG]
        if layer.locked or layer.provenance.get('origin') == 'user' or tag.get('policy') != POLICY or tag.get('compiled_identity') != _layer_identity(layer):
            raise ValueError('Locked, manual or changed motion child cannot be automatically replaced')
    old_ids = {l.layer_id for l in owned}
    z_order = max([0] + [l.z_order for l in timeline.composition.layers if l.layer_id not in old_ids]) + 1
    actions = []
    if owned:
        actions.append(EditAction(action_id='remove_motion_' + object_sha256(sorted(old_ids))[:20],
                       action_type='REMOVE_COMPOSITION_LAYER', target_ids=sorted(old_ids),
                       origin='model_assisted', reason='Replace the exact reviewed editable motion group without retaining obsolete keys',
                       created_at=0, metadata={'motion_group_id': score.group_id}))
    return actions + score_actions(score, width, height, fps_num, fps_den, z_order=z_order)


def _safe(score, width, height):
    default = Box(x=.08, y=.16 if height > width else .08,
                  width=.80 if height > width else .84, height=.52 if height > width else .84)
    box = score.safe_box or default
    if box.x < default.x or box.y < default.y or box.x + box.width > default.x + default.width + 1e-9 or box.y + box.height > default.y + default.height + 1e-9:
        raise ValueError('A motion safe box can tighten, never weaken, the existing delivery safe area')
    return box


def _sources(score, timeline, runtime, snapshot):
    if score.end_us > timeline.duration_us:
        raise ValueError('Motion score exceeds the edited picture')
    video = timeline.track('video')
    active = sorted([i for i in video.items if i.enabled and i.timeline_start_us < score.end_us and score.start_us < i.timeline_end_us],
                    key=lambda i: i.timeline_start_us)
    if video.muted or {i.item_id for i in active} != set(score.source_item_ids):
        raise ValueError('Motion must cite every actual source item touching its window')
    cursor = score.start_us
    rows = []
    for item in active:
        if item.timeline_start_us > cursor:
            raise ValueError('Motion source citations leave a picture gap')
        cursor = max(cursor, item.timeline_end_us)
        asset = timeline.media[item.media_id]
        digest = content_sha256(runtime.resolve(asset.resolver_uri))
        if snapshot['media'].get(item.media_id) != digest:
            raise ValueError('Motion source identity changed before preparation')
        a, b = max(score.start_us, item.timeline_start_us), min(score.end_us, item.timeline_end_us)
        rows.append({'item_id': item.item_id, 'media_id': item.media_id, 'source_sha256': digest,
                     'output_interval_us': [a, b], 'source_endpoints_us': [timeline.map_output_to_source(t)['source_us'] for t in (a, b - 1)],
                     'canonical_item_sha256': object_sha256(item.model_dump(mode='json'))})
    if cursor < score.end_us:
        raise ValueError('Motion source citations leave a picture gap')
    return rows


def _source_rasters(score, layers, width, height):
    renderer = CompositionRenderer(width, height)
    rasters = []
    for element, layer in zip(score.elements, layers):
        if element.kind == 'text':
            raster = render_typography(element.typography, width, height, 0, score.end_us - score.start_us)
        else:
            resolved = renderer.evaluator.evaluate_item(layer, score.start_us, {})
            raster = renderer._graphic(resolved)
        if not np.any(raster[..., 3] > (200 if element.kind == 'text' else 0)):
            raise ValueError('Motion element has no legible native raster coverage')
        rasters.append(raster)
    return rasters


def _transformed_bounds(raster, transform, width, height):
    yy, xx = np.nonzero(raster[..., 3] > 0)
    corners = np.array([[xx.min(), yy.min()], [xx.max() + 1, yy.min()],
                        [xx.max() + 1, yy.max() + 1], [xx.min(), yy.max() + 1]], dtype=float)
    linear = _rotation(transform.rotation_degrees) @ np.diag([transform.scale_x, transform.scale_y])
    anchor = np.array([transform.anchor_x * width, transform.anchor_y * height])
    destination = np.array([(.5 + transform.position_x / 2) * width,
                            (.5 + transform.position_y / 2) * height])
    points = (corners - anchor) @ linear.T + destination
    return (points[:, 0].min() / width, points[:, 1].min() / height,
            points[:, 0].max() / width, points[:, 1].max() / height)


def _geometry(score, layers, rasters, width, height, frames):
    safe = _safe(score, width, height)
    duration = score.end_us - score.start_us
    errors = []; extents = {}
    # Invisible entrances cannot hide an unsafe path. Authored knots also check
    # an extreme between output frames, without decoding additional footage.
    stamps = sorted({t for _, t in frames} | {k.timestamp_us for l in layers for k in l.animations['position_x'].keyframes})
    for stamp in stamps:
        progress = (stamp - score.start_us) / duration
        for element, layer, raster in zip(score.elements, layers, rasters):
            transform = resolved_transform(score, element, width, height, progress)
            x, y, right, bottom = _transformed_bounds(raster, transform, width, height)
            prior = extents.get(element.element_id, [1., 1., 0., 0.])
            extents[element.element_id] = [min(prior[0], x), min(prior[1], y), max(prior[2], right), max(prior[3], bottom)]
            reason = None
            if x < safe.x - 1 / width or y < safe.y - 1 / height or right > safe.x + safe.width + 1 / width or bottom > safe.y + safe.height + 1 / height:
                reason = 'transformed glyph/graphic sweep leaves the existing messaging safe area'
            for region in score.regions:
                b = region.box
                if region.start_us <= stamp < region.end_us and x < b.x + b.width and b.x < right and y < b.y + b.height and b.y < bottom:
                    reason = 'transformed glyph/graphic sweep collides with an operator-reviewed protected region'
            if element.kind == 'text' and score.hold_start <= progress <= score.hold_end and transform.opacity < .98:
                reason = 'complete-message hold has a missing or faded text element'
            if reason and len(errors) < 40:
                errors.append({'element_id': element.element_id, 'output_us': stamp, 'reason': reason})
    return {'pass': not errors, 'states_checked': len(stamps), 'native_dimensions': [width, height],
            'swept_bounds': extents, 'errors': errors,
            'limitation': 'Conservative real raster bounding boxes; regions are operator-reviewed, not tracked.'}


def _luminance(rgb):
    rgb = rgb.astype(float) / 255
    return np.where(rgb <= .04045, rgb / 12.92, ((rgb + .055) / 1.055) ** 2.4) @ np.array([.2126, .7152, .0722])


def _publish(staging, target):
    # Windows private TemporaryDirectory ACLs must not become the public review
    # directory's ACLs. Copy bytes to an ordinary normally inherited sibling,
    # then atomically publish; never change permissions or copy private ACLs.
    public = target.with_name('.motion_public_' + uuid.uuid4().hex)
    public.mkdir()
    try:
        for path in staging.iterdir():
            if not path.is_file() or path.parent.resolve() != staging.resolve():
                raise ValueError('Unexpected motion review publication file')
            shutil.copyfile(path, public / path.name)
        try:
            os.rename(public, target)
        except FileExistsError as exc:
            raise ValueError('Motion preflight concurrently published; retry exact preparation') from exc
    finally:
        if public.exists():
            if public.resolve().parent != target.resolve().parent or not public.name.startswith('.motion_public_'):
                raise ValueError('Unsafe motion staging cleanup path')
            shutil.rmtree(public)


def preflight_score(score, snapshot, runtime_root, directory, *, runtime=None, max_side=640):
    """Prepare source-bound all-frame technical evidence and real PNG diagnostics.

    snapshot is an existing Runtime.snapshot result. Only this active graphic
    window is decoded. The returned technical pass is NOT an operator/model
    critique, reviewed subject track, human selection or automatic acceptance.
    A provided Runtime reuses the parent's exact source/base-picture caches.
    """
    score = _score(score)
    if not isinstance(max_side, int) or not 160 <= max_side <= 640:
        raise ValueError('Motion preflight uses bounded 160–640 pixel review dimensions')
    if not score.semantic_interval_reviewed:
        raise ValueError('Missing semantic evidence: the operator must review source content throughout the motion window')
    own_runtime = runtime is None
    runtime = runtime or Runtime(root=runtime_root)
    reader = None
    try:
        timeline = snapshot['timeline']
        width, height = output_dimensions(timeline, snapshot['state'])
        frames = _frame_times(score, timeline.fps_num, timeline.fps_den)
        citations = _sources(score, timeline, runtime, snapshot)
        # Existing/manual typography remains authoritative, including unrelated
        # simultaneous text. Only the exact unmodified same group can be replaced.
        replacement_actions(score, timeline, width, height, timeline.fps_num, timeline.fps_den)
        for layer in timeline.composition.layers:
            if layer.enabled and layer.timeline_start_us < score.end_us and score.start_us < layer.timeline_end_us and layer.layer_type.value == 'TEXT_LAYER' and layer.content.get(TAG, {}).get('group_id') != score.group_id:
                raise ValueError('Existing text occupies this interval; preserve or explicitly review its removal')
        binding = {'policy': POLICY, 'score_sha256': object_sha256(score.model_dump(mode='json')),
                   'revision': snapshot['revision'], 'timeline_sha256': object_sha256(timeline.model_dump(mode='json')),
                   'source_sha256': snapshot['media'], 'implementation_sha256': object_sha256([runtime.implementation, content_sha256(__file__), content_sha256(text_readability.__file__)]),
                   'native_dimensions': [width, height], 'max_side': max_side,
                   'fps_num': timeline.fps_num, 'fps_den': timeline.fps_den}
        preparation_id = object_sha256(binding)
        target = Path(directory) / preparation_id
        if (target / 'preflight.json').is_file():
            saved = json.loads((target / 'preflight.json').read_text(encoding='utf8'))
            record = saved['record']
            if saved['sha256'] != object_sha256(record) or record['binding'] != binding:
                raise ValueError('Motion preflight receipt changed')
            for image in record['images']:
                if Path(image['file']).name != image['file'] or content_sha256(target / image['file']) != image['sha256']:
                    raise ValueError('Motion diagnostic image changed')
            if not runtime.valid_media(snapshot):
                raise ValueError('Motion source changed during cached preparation')
            return {**record, 'cache_hit': True, 'directory': str(target.resolve())}
        native_layers = compile_score(score, width, height, timeline.fps_num, timeline.fps_den)
        native_rasters = _source_rasters(score, native_layers, width, height)
        geometry = _geometry(score, native_layers, native_rasters, width, height, frames)
        scale = min(1, max_side / max(width, height))
        w, h = max(1, round(width * scale)), max(1, round(height * scale))
        layers = compile_score(score, w, h, timeline.fps_num, timeline.fps_den)
        rasters = _source_rasters(score, layers, w, h)
        composition = CompositionState(layers=layers)
        renderer = CompositionRenderer(w, h)
        shapes = CompositionState(layers=[l for l, e in zip(layers, score.elements) if e.kind != 'text'])
        base = dict(snapshot)
        base['timeline'] = timeline.model_copy(deep=True)
        base['timeline'].composition.layers = [l for l in base['timeline'].composition.layers if l.content.get(TAG, {}).get('group_id') != score.group_id]
        reader = runtime.reader(base, w, h)
        diagnostic_indices = {min(frames, key=lambda it: abs(it[1] - (score.start_us + f * (score.end_us - score.start_us))))[0]
                              for f in (0, .12, score.hold_start, .5, score.hold_end, .92, 1)}
        rows = []; fractions = []; legacy_fractions = []; errors = []; image_rows = []
        Path(directory).mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=directory, prefix='.motion_score_') as temporary:
            staging = Path(temporary)
            for index, stamp in frames:
                picture = reader.read(stamp)
                support = renderer.render(shapes, stamp, {})
                rgba = cv2.cvtColor(picture, cv2.COLOR_BGR2RGBA)
                background = _luminance(alpha_over(rgba, support)[..., :3])
                state_masks = []
                for element, layer, raster in zip(score.elements, layers, rasters):
                    if element.kind != 'text':
                        continue
                    transform = resolved_transform(score, element, w, h, (stamp - score.start_us) / (score.end_us - score.start_us))
                    glyph = renderer._transform(raster, transform)
                    covered = glyph[..., 3] > 200
                    # No fade/reveal opacity is credited for contrast, exactly
                    # as in V1's fully-visible moving glyph qualification.
                    if not covered.any():
                        fractions.append(0.); legacy_fractions.append(0.)
                        errors.append({'element_id': element.element_id, 'output_us': stamp, 'reason': 'no legible transformed glyph coverage'})
                        continue
                    palette = np.unique(np.array([element.typography.color] + [p.color for p in element.typography.paragraph_styles if p.color is not None]), axis=0)
                    colors = glyph[covered, :3]
                    groups = np.argmin(np.sum((colors[:, None, :].astype(float) - palette[None, :, :]) ** 2, axis=2), axis=1)
                    text = _luminance(colors); back = background[covered]
                    contrast = (np.maximum(text, back) + .05) / (np.minimum(text, back) + .05)
                    fraction = min(float(np.mean(contrast[groups == group] >= text_readability.CONTRAST_RATIO)) for group in np.unique(groups))
                    legacy_fraction = min(float(np.mean(contrast[groups == group] >= 3)) for group in np.unique(groups))
                    fractions.append(fraction); legacy_fractions.append(legacy_fraction)
                    if fraction < text_readability.GLYPH_FRACTION and len(errors) < 40:
                        errors.append({'element_id': element.element_id, 'output_us': stamp, 'reason': 'moving background/support loses text contrast (4.5:1 target)', 'glyph_fraction_contrast_4_5': fraction, 'glyph_fraction_contrast_3': legacy_fraction})
                    if transform.opacity > .02:
                        for other_id, mask in state_masks:
                            if np.count_nonzero(mask & covered) / min(np.count_nonzero(mask), np.count_nonzero(covered)) > .05 and len(errors) < 40:
                                errors.append({'element_id': element.element_id, 'other_element_id': other_id, 'output_us': stamp, 'reason': 'simultaneously visible text elements overlap their actual glyph coverage'})
                        state_masks.append((element.element_id, covered))
                mapping = timeline.map_output_to_source(stamp)
                rows.append({'frame_index': index, 'output_us': stamp, 'source_mapping': mapping,
                             'picture_sha256': hashlib.sha256(picture.tobytes()).hexdigest()})
                if index in diagnostic_indices:
                    final = alpha_over(rgba, renderer.render(composition, stamp, {}))
                    filename = f'frame_{index:08d}.png'
                    if not cv2.imwrite(str(staging / filename), final[..., :3][..., ::-1]):
                        raise OSError('Cannot save actual motion-score diagnostic')
                    image_rows.append({'id': 'motion_' + object_sha256([preparation_id, index])[:24],
                                       'file': filename, 'sha256': content_sha256(staging / filename),
                                       'path': str((target / filename).resolve()),
                                       'frame_index': index, 'output_us': stamp, 'width': w, 'height': h,
                                       'kind': 'actual_canonical_motion_diagnostic'})
            reader.release(); reader = None
            if not runtime.valid_media(snapshot):
                raise ValueError('Motion source changed during preparation')
            readability = {'pass': bool(fractions) and min(fractions) >= text_readability.GLYPH_FRACTION and not errors,
                           'frames_checked': len(rows), **text_readability.contrast_report(fractions or [0.], legacy_fractions or [0.]),
                           'errors': errors[:40], 'review_dimensions': [w, h],
                           'limitation': 'Ordinary-text 4.5:1 / .85 diagnostic glyph gate, not certification or creative judgment; actual moving supports and full-opacity transformed glyphs.'}
            record = {'policy': POLICY, 'preparation_id': preparation_id, 'binding': binding,
                      'source_citations': citations, 'geometry': geometry, 'readability': readability,
                      'passed': geometry['pass'] and readability['pass'],
                      'accepted': geometry['pass'] and readability['pass'],
                      'acceptance_scope': 'technical_preflight_only; actual operator motion and human creative review still required',
                      'images': image_rows,
                      'frames_sha256': object_sha256(rows), 'frame_count': len(rows),
                      'semantic_interval_reviewed': score.semantic_interval_reviewed,
                      'requires_actual_motion_review': True, 'human_acceptance': False,
                      'provider_calls': 0, 'compiled_layers': len(layers),
                      'animation_clock': 'canonical output grid plus authored knots; subframe linear approximation'}
            (staging / 'preflight.json').write_text(json.dumps({'record': record, 'sha256': object_sha256(record)}, ensure_ascii=True, allow_nan=False), encoding='utf8')
            _publish(staging, target)
        return {**record, 'cache_hit': False, 'directory': str(target.resolve())}
    finally:
        if reader is not None:
            reader.release()
        if own_runtime:
            runtime.close()
