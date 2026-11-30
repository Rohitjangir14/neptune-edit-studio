"""Explicit source-bound HLG interpretation for the existing decoded-RGB path.

This adapter reuses UniversalColorEngine's reference transform. BGR24 decoding
has already discarded source precision; this is not a high-depth HDR pipeline.
Old projects have no binding and retain their established decoder/color path.
"""
from typing import Literal
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from core_contracts import (ColorGradeProfile, ColorMatrix, ColorPrimaries,
                            ColorRange, ColorSourceProfile, ColorTransfer,
                            HDRClassification, OutputColorProfile, ProfileStatus)


class SourceNormalization(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    version: Literal['decoded-hlg-rec709-v1'] = 'decoded-hlg-rec709-v1'
    source_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    profile: ColorSourceProfile

    @model_validator(mode='before')
    @classmethod
    def known_profile_fields(cls, data):
        if isinstance(data, dict) and isinstance(data.get('profile'), dict):
            if set(data['profile']) - set(ColorSourceProfile.model_fields) - {'range'}:
                raise ValueError('Unknown source normalization profile fields')
        return data

    @model_validator(mode='after')
    def tagged_hlg_only(self):
        p = self.profile
        if (p.status != ProfileStatus.TAGGED or p.detection_confidence < .75 or
                p.user_override or p.camera_log_profile or p.bit_depth < 10 or
                p.transfer != ColorTransfer.HLG or p.primaries != ColorPrimaries.BT2020 or
                p.matrix != ColorMatrix.BT2020_NC or p.color_range not in (ColorRange.LIMITED,ColorRange.FULL) or
                p.hdr_classification != HDRClassification.HDR_HLG):
            raise ValueError('Source normalization requires verified tagged 10-bit BT.2020 HLG, without an override')
        return self


def derived_profile():
    """Declared full-range BGR result, while source metadata stays unmodified."""
    return ColorSourceProfile(primaries=ColorPrimaries.BT709,
                              transfer=ColorTransfer.BT709,
                              matrix=ColorMatrix.BT709,
                              color_range=ColorRange.FULL,
                              bit_depth=8, pixel_format='bgr24',
                              hdr_classification=HDRClassification.SDR,
                              metadata_source='decoded-hlg-rec709-v1',
                              detection_confidence=1., status=ProfileStatus.TAGGED)


def implementation_identity():
    from .provenance import content_sha256, object_sha256
    root=Path(__file__).resolve().parents[1]
    files=('editing_core/source_normalization.py','editing_core/pts_decoder.py',
           'editing_knowledge_base/color_grading/color_engine.py','core_contracts.py')
    return object_sha256({name:content_sha256(root/name) for name in files})


def validate_timeline(timeline):
    for track in timeline.tracks:
        for clip in track.items:
            raw = clip.properties.get('source_normalization')
            if raw is None:
                continue
            if clip.item_type != 'video' or track.kind != 'video':
                raise ValueError('Source normalization requires a primary video clip')
            binding = SourceNormalization.model_validate(raw)
            if timeline.media[clip.media_id].fingerprint != binding.source_sha256:
                raise ValueError('Source normalization fingerprint does not match registered media')
            grade_raw = clip.properties.get('sequence_color')
            if grade_raw:
                from sequence_color.contracts import Grade
                grade = Grade.model_validate(grade_raw)
                expected = derived_profile()
                fields = ('primaries', 'transfer', 'matrix', 'color_range', 'bit_depth', 'hdr_classification')
                if (grade.vnext is not None or grade.source_sha256 != binding.source_sha256 or
                        any(getattr(grade.profile, f) != getattr(expected, f) for f in fields)):
                    raise ValueError('Normalized HLG requires a source-bound derived Rec.709 Sequence Color V1 grade')
            for layer in timeline.composition.layers:
                if (layer.enabled and layer.layer_type.value == 'VIDEO_LAYER' and
                        layer.timeline_start_us < clip.timeline_end_us and
                        layer.timeline_end_us > clip.timeline_start_us and
                        layer.source_media_id != clip.media_id):
                    raise ValueError('Source normalization cannot cover a different primary composition source')


def validate_media(timeline, resolve, media_hashes=None):
    """Verify actual immutable source bytes and tags before cached publication."""
    validate_timeline(timeline)
    result = {}
    verified = {}
    for track in timeline.tracks:
        for clip in track.items:
            raw = clip.properties.get('source_normalization')
            if raw is None:
                continue
            binding = SourceNormalization.model_validate(raw)
            path = resolve(timeline.media[clip.media_id].resolver_uri)
            if path not in verified:
                from .provenance import content_sha256
                digest = media_hashes.get(clip.media_id) if media_hashes is not None else None
                digest = digest or content_sha256(path)
                verified[path] = (digest, _profile_for_content(path,digest))
            digest, actual = verified[path]
            fields = ('primaries', 'transfer', 'matrix', 'color_range', 'bit_depth', 'hdr_classification')
            if digest != binding.source_sha256:
                raise ValueError('Source normalization source bytes changed; re-inspect media')
            SourceNormalization(source_sha256=digest, profile=actual)
            if any(getattr(binding.profile, f) != getattr(actual, f) for f in fields):
                raise ValueError('Source normalization profile does not match actual source metadata')
            result[clip.item_id] = binding
    return result


@lru_cache(maxsize=64)
def _profile_for_content(path,digest):
    # The existing general probe cache keys only path/mtime. A source binding
    # must also distinguish replacement bytes whose timestamps were preserved.
    from media_probe import _run_ffprobe, _parse_probe_data
    return _parse_probe_data(_run_ffprobe(path),path)


def normalize(frame, binding):
    """Reuse unchanged transfer/gamut/reference math, with decoded range FULL."""
    from editing_knowledge_base.color_grading.color_engine import get_color_engine
    binding = binding if isinstance(binding, SourceNormalization) else SourceNormalization.model_validate(binding)
    source = binding.profile.model_copy(update={'color_range': ColorRange.FULL}, deep=True)
    profile = ColorGradeProfile(input_profile=source,
                                output_profile=OutputColorProfile(color_range=ColorRange.FULL),
                                creative_look='identity', look_strength=0., skin_protection=False)
    # This binding fixes identity look, disables skin/spatial effects and uses
    # exclusively point-local reference transforms. No colour math is replaced.
    from performance_pipeline.cpu_tiles import point_rows
    engine=get_color_engine()
    return point_rows(frame,lambda rows:engine.grade_frame_full(rows,profile))
