"""Reviewed outgoing-source alpha for a concealed two-source reveal.

The picture is supplied by the existing graded canonical reader. This adapter
only verifies and projects immutable source alpha; it never runs perception,
retimes masks, paints a wipe, or invents foreground motion.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import Field, model_validator
from .contracts import Contract


class TransitionMaskReviewer(Contract):
    actor: Literal['human', 'attached_agent']
    name: str = Field(min_length=1, max_length=200)
    edge_assessment: str = Field(min_length=20, max_length=2000)


class TransitionMaskBinding(Contract):
    owner_clip_id: str = Field(min_length=1, max_length=200)
    source_media_id: str = Field(min_length=1, max_length=200)
    source_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    evidence_id: str = Field(pattern=r'^[0-9a-f]{64}$')
    evidence_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    manifest_uri: str = Field(min_length=1, max_length=1000)
    identity_id: str = Field(min_length=1, max_length=200)
    projection_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    inspected_source_frame_indices: list[int] = Field(min_length=1, max_length=1200)
    reviewed_adjustment: bool = False
    reviewer: TransitionMaskReviewer

    @model_validator(mode='after')
    def valid(self):
        uri = PurePosixPath(self.manifest_uri)
        if uri.is_absolute() or '..' in uri.parts or '\\' in self.manifest_uri or ':' in self.manifest_uri or uri.suffix != '.json':
            raise ValueError('Transition mask manifest must be a managed relative JSON URI')
        indices = self.inspected_source_frame_indices
        if any(i < 0 for i in indices) or len(set(indices)) != len(indices):
            raise ValueError('Invalid or duplicate inspected source frame references')
        return self


def _sha(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _canvas(timeline):
    settings = timeline.output_settings
    width, height = int(settings.get('width') or 0), int(settings.get('height') or 0)
    if width <= 0 or height <= 0:
        raise ValueError('Transition mask requires a positive saved canvas')
    return width, height


def owner_projection_hash(timeline, owner):
    """Color, text, audio and transition duration do not invalidate perception.

    Source in/out and speed remain protected. A moved intact boundary can reuse
    evidence after its actual output samples and source handles are revalidated.
    """
    width, height = _canvas(timeline)
    from math import gcd
    common = gcd(width, height)
    return _sha({'format': 'transition-mask-projection-v1', 'owner_clip_id': owner.item_id,
                 'source_media_id': owner.media_id, 'source_in_us': owner.source_in_us,
                 'source_out_us': owner.source_out_us, 'speed_num': owner.speed_num,
                 'speed_den': owner.speed_den, 'transform': owner.transform.model_dump(mode='json'),
                 'framing_mode': owner.properties.get('framing_mode', 'COVER'),
                 'canvas_aspect': [width // common, height // common]})


def _parts(timeline, effect):
    owner = timeline.item(effect.from_item_id)[1]
    incoming = timeline.item(effect.to_item_id)[1]
    cut = incoming.timeline_start_us
    start = cut - effect.duration_us // 2
    end = cut + effect.duration_us - effect.duration_us // 2
    return owner, incoming, start, cut, end


def validate_transition_binding(timeline, effect, resolve=None):
    """Pure structural gate, optionally followed by complete on-disk validation."""
    binding = effect.mask_binding
    if effect.family != 'occlusion_reveal':
        if binding is not None:
            raise ValueError('Only occlusion reveal accepts transition mask evidence')
        return {}
    if binding is None:
        raise ValueError('Occlusion reveal requires source-bound mask evidence')
    binding = TransitionMaskBinding.model_validate(binding)
    owner, incoming, _, _, _ = _parts(timeline, effect)
    primary = timeline.track('video').items
    if owner not in primary or incoming not in primary or not owner.enabled or not incoming.enabled or owner.timeline_end_us != incoming.timeline_start_us:
        raise ValueError('Transition mask requires two enabled adjacent primary video clips')
    if binding.owner_clip_id != effect.from_item_id or binding.source_media_id != owner.media_id:
        raise ValueError('Transition mask owner/source mapping differs from outgoing clip')
    if owner.media_id == incoming.media_id:
        raise ValueError('Occlusion reveal requires two different source media')
    if owner_projection_hash(timeline, owner) != binding.projection_sha256:
        raise ValueError('Transition mask source mapping or projection changed; review again')
    if resolve is not None:
        width, height = _canvas(timeline)
        scale = min(1., 512 / max(width, height))
        resolver = TransitionMaskResolver(timeline, resolve, max(1, round(width * scale)), max(1, round(height * scale)), effects=[effect])
        return resolver.reports[effect.transition_id]
    return {'owner_clip_id': owner.item_id, 'projection_sha256': binding.projection_sha256}


def _reveal_samples(timeline, effect):
    from editing_core.timebase import output_frame_count, output_frame_time_us, us_to_frames
    from fractions import Fraction
    _, _, _, cut, end = _parts(timeline, effect)
    fps = Fraction(timeline.fps_num, timeline.fps_den)
    first = max(0, us_to_frames(cut, fps) - 2)
    stop = min(output_frame_count(timeline.duration_us, timeline.fps_num, timeline.fps_den), us_to_frames(end, fps) + 3)
    if stop - first > 1205:
        raise ValueError('Transition mask review exceeds bounded output frame coverage')
    samples = [output_frame_time_us(i, timeline.fps_num, timeline.fps_den) for i in range(first, stop)]
    samples = [t for t in samples if cut <= t < end]
    if not samples:
        raise ValueError('Occlusion reveal has no active post-cut output frames')
    return samples


class TransitionMaskResolver:
    def __init__(self, timeline, resolve, width, height, *, effects=None):
        self.timeline, self.resolve, self.width, self.height = timeline, resolve, int(width), int(height)
        canvas_w, canvas_h = _canvas(timeline)
        if self.width <= 0 or self.height <= 0 or abs(self.width * canvas_h - self.height * canvas_w) > max(canvas_w, canvas_h):
            raise ValueError('Transition mask output aspect differs from reviewed canvas')
        self.readers, self.sources, self.reports = {}, {}, {}
        selected = effects if effects is not None else [e for e in timeline.composition.transitions if e.enabled and e.family == 'occlusion_reveal']
        for effect in selected:
            self._load(effect)

    def _source(self, path, digest):
        from editing_core.provenance import content_sha256
        path = Path(path)
        stat = path.stat()
        stamp = (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        if self.sources.get(str(path)) != (stamp, digest):
            if content_sha256(path) != digest:
                raise ValueError('Transition mask source bytes changed')
            self.sources[str(path)] = (stamp, digest)

    def _load(self, effect):
        from .store import EvidenceReader
        from editing_core.source_clock import presentation_index
        validate_transition_binding(self.timeline, effect)
        binding = effect.mask_binding
        owner, incoming, _, _, _ = _parts(self.timeline, effect)
        path = self.resolve(binding.manifest_uri)
        reader = EvidenceReader(path).validate()
        evidence = reader.evidence
        if reader.manifest_sha != binding.evidence_sha256 or evidence.evidence_id != binding.evidence_id:
            raise ValueError('Transition mask evidence binding changed')
        if evidence.still:
            raise ValueError('A still alpha cannot demonstrate a moving foreground reveal')
        if evidence.request.source_media_id != binding.source_media_id or evidence.request.source_sha256 != binding.source_sha256:
            raise ValueError('Transition mask evidence belongs to another source')
        source_path = self.resolve(self.timeline.media[owner.media_id].resolver_uri)
        self._source(source_path, binding.source_sha256)
        from editing_core.provenance import content_sha256
        incoming_path = self.resolve(self.timeline.media[incoming.media_id].resolver_uri)
        incoming_sha = content_sha256(incoming_path)
        if incoming_sha == binding.source_sha256:
            raise ValueError('Occlusion reveal requires genuinely different source bytes, not media-ID aliases')
        self._source(incoming_path, incoming_sha)
        media = self.timeline.media[owner.media_id]
        if media.width and media.height and (media.width, media.height) != (evidence.source_width, evidence.source_height):
            raise ValueError('Transition mask source dimensions differ from registration')
        obj = next((o for o in evidence.objects if o.identity_id == binding.identity_id), None)
        if obj is None:
            raise ValueError('Transition mask target identity is missing')
        inspected = set(binding.inspected_source_frame_indices)
        available = {f.index for f in obj.frames}
        if not inspected <= available:
            raise ValueError('Transition mask inspection names unavailable source frames')
        stamps = presentation_index(source_path)
        if evidence.request.last_frame >= len(stamps):
            raise ValueError('Transition mask evidence exceeds actual source presentation frames')
        self.readers[effect.transition_id] = (reader, obj, source_path, stamps, incoming_path, incoming_sha)
        samples = _reveal_samples(self.timeline, effect)
        used = []
        for timestamp in samples:
            _, row = self._raw(effect, timestamp)
            if row.index not in inspected:
                raise ValueError('Transition mask used source frame lacks explicit inspection')
            used.append(row.index)
        start_alpha = self._project(effect, samples[0])
        end_alpha = self._project(effect, samples[-1])
        # Average alpha is effective opacity, not occupancy or a probability.
        import cv2
        coverage = float(cv2.mean(start_alpha)[0] / 255)
        residual = float(cv2.mean(end_alpha)[0] / 255)
        if coverage < .92:
            raise ValueError('Foreground does not conceal the cut: projected opacity below 0.92')
        if residual > .03:
            raise ValueError('Foreground has not exited at the last active frame: projected opacity above 0.03')
        report = {'source_frame_indices': sorted(set(used)), 'first_output_us': samples[0], 'last_output_us': samples[-1],
                  'cut_effective_opacity': coverage, 'end_effective_opacity': residual,
                  'quality_gate': 'concealed-reveal-v1', 'review_actor': binding.reviewer.actor, 'incoming_source_sha256': incoming_sha,
                  'motion_acceptance': 'Separate human full-motion acceptance required'}
        self.reports[effect.transition_id] = report

    def _raw(self, effect, output_us):
        from editing_core.source_clock import frame_at
        from editing_core.provenance import content_sha256
        reader, obj, source_path, stamps, incoming_path, incoming_sha = self.readers[effect.transition_id]
        binding = effect.mask_binding
        owner, _, _, cut, end = _parts(self.timeline, effect)
        if not cut <= output_us < end:
            raise ValueError('Transition alpha requested outside active reveal interval')
        validate_transition_binding(self.timeline, effect)
        if content_sha256(reader.path) != reader.manifest_sha:
            raise ValueError('Transition mask manifest changed during render')
        self._source(source_path, binding.source_sha256)
        self._source(incoming_path, incoming_sha)
        source_us = owner.source_in_us + round((output_us - owner.timeline_start_us) * owner.speed_num / owner.speed_den)
        if not 0 <= source_us < self.timeline.media[owner.media_id].duration_us:
            raise ValueError('Transition mask source handle is outside real media')
        index = frame_at(stamps, source_us)
        alpha, row = reader.alpha(binding.identity_id, index)
        if row.pts != stamps[index]:
            raise ValueError('Transition mask/source presentation timestamp mismatch')
        if row.index not in binding.inspected_source_frame_indices:
            raise ValueError('Transition mask used source frame lacks explicit inspection')
        if row.quality.decision == 'ABSTAIN' or row.quality.identity == 'lost':
            raise ValueError('Unreliable transition mask identity cannot drive a reveal')
        if row.quality.identity == 'uncertain' and row.quality.decision != 'ADJUST':
            raise ValueError('Contradictory transition identity evidence cannot drive a reveal')
        if row.quality.decision == 'ADJUST' and not binding.reviewed_adjustment:
            raise ValueError('Transition mask requires explicit edge-adjustment review')
        return alpha, row

    def _project(self, effect, output_us):
        import cv2
        from editing_core.rendering import apply_transform
        alpha, _ = self._raw(effect, output_us)
        evidence = self.readers[effect.transition_id][0].evidence
        if alpha.shape != (evidence.source_height, evidence.source_width):
            alpha = cv2.resize(alpha, (evidence.source_width, evidence.source_height), interpolation=cv2.INTER_LINEAR)
        owner = self.timeline.item(effect.from_item_id)[1]
        return apply_transform(cv2.cvtColor(alpha, cv2.COLOR_GRAY2BGR), owner.transform, self.width, self.height,
                               owner.properties.get('framing_mode', 'COVER'), mask_plane=True)[..., 0]

    def alpha(self, effect, output_us):
        if effect.transition_id not in self.readers:
            self._load(effect)
        return self._project(effect, output_us)


def transition_dependencies(timeline, resolve):
    """Full manifest/PNG dependencies for canonical cache and replay validation."""
    from editing_core.provenance import content_sha256
    effects = [e for e in timeline.composition.transitions if e.enabled and e.family == 'occlusion_reveal']
    if not effects:
        return {}
    width, height = _canvas(timeline)
    scale = min(1., 512 / max(width, height))
    resolver = TransitionMaskResolver(timeline, resolve, max(1, round(width * scale)), max(1, round(height * scale)), effects=effects)
    dependencies = {}
    for reader, _, source_path, _, incoming_path, incoming_sha in resolver.readers.values():
        dependencies[str(reader.path)] = reader.manifest_sha
        dependencies[str(source_path)] = content_sha256(source_path)
        dependencies[str(incoming_path)] = incoming_sha
        dependencies.update({str(path): digest for path, digest in reader.files()})
    return dependencies
