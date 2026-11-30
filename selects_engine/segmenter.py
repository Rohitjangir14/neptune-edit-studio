"""Deterministic source segmentation for Neptune Multi-Source Selects Engine V1.

Generates candidate SourceMoment intervals from media assets using bounded time windows
and optional speech/transcript boundary cues.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from core_contracts import ObservationState
from editing_core.models import MediaAsset
from .models import QualitySignals, SelectStatus, SourceMoment


class SourceSegmenter:
    """Segments MediaAssets into candidate SourceMoments with deterministic bounds."""

    def __init__(
        self,
        *,
        nominal_window_us: int = 3_000_000,
        min_duration_us: int = 1_500_000,
        max_duration_us: int = 5_000_000,
    ):
        if min_duration_us <= 0 or max_duration_us < min_duration_us:
            raise ValueError("Invalid duration bounds")
        self.nominal_window_us = nominal_window_us
        self.min_duration_us = min_duration_us
        self.max_duration_us = max_duration_us

    def segment_asset(
        self,
        asset: MediaAsset,
        transcript_cues: Optional[List[Dict[str, Any]]] = None,
    ) -> List[SourceMoment]:
        """Segments a single MediaAsset into candidate moments."""
        total_duration_us = asset.duration_us
        if total_duration_us <= 0:
            return []

        # If clip is short enough, return as single moment
        if total_duration_us <= self.max_duration_us:
            return [self._create_moment(asset, 0, total_duration_us)]

        intervals: List[tuple[int, int]] = []
        cursor = 0

        # Optional alignment to speech pause cues if available
        pause_points = set()
        if transcript_cues:
            for cue in transcript_cues:
                end_us = int(round(float(cue.get("end", 0)) * 1_000_000))
                if 0 < end_us < total_duration_us:
                    pause_points.add(end_us)

        while cursor < total_duration_us:
            target_end = cursor + self.nominal_window_us
            remaining_after_target = total_duration_us - target_end

            # Look for a speech pause near target_end (+- 600ms)
            aligned_end = target_end
            if pause_points:
                candidates = [p for p in pause_points if abs(p - target_end) <= 600_000 and p > cursor + self.min_duration_us]
                if candidates:
                    candidates.sort(key=lambda p: abs(p - target_end))
                    aligned_end = candidates[0]
                    remaining_after_target = total_duration_us - aligned_end

            # If remaining tail would be smaller than min_duration, absorb into this slice
            if remaining_after_target < self.min_duration_us:
                intervals.append((cursor, total_duration_us))
                break
            else:
                intervals.append((cursor, aligned_end))
                cursor = aligned_end

        return [self._create_moment(asset, s, e) for s, e in intervals]

    def segment_assets(
        self,
        assets: List[MediaAsset],
        transcripts_by_media_id: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ) -> List[SourceMoment]:
        """Segments multiple MediaAssets deterministically."""
        all_moments: List[SourceMoment] = []
        transcripts = transcripts_by_media_id or {}
        for asset in assets:
            cues = transcripts.get(asset.media_id)
            all_moments.extend(self.segment_asset(asset, cues))
        return all_moments

    def _create_moment(self, asset: MediaAsset, start_us: int, end_us: int) -> SourceMoment:
        duration_us = end_us - start_us
        # media IDs include a 'media_' prefix; slicing to eight characters
        # retained only two hexadecimal identity characters and could collide.
        moment_id = f"mom_{asset.media_id}_{start_us}_{end_us}"

        speech_state = ObservationState.NOT_ANALYZED
        if asset.has_audio is False:
            speech_state = ObservationState.UNSUPPORTED
        elif asset.has_audio is True:
            speech_state = ObservationState.AVAILABLE

        analysis_states = {
            "technical_quality": ObservationState.NOT_ANALYZED,
            "motion": ObservationState.NOT_ANALYZED,
            "face_presence": ObservationState.NOT_ANALYZED,
            "speech_story": speech_state,
            "duplicate_detection": ObservationState.NOT_ANALYZED,
        }

        signals = QualitySignals(
            audio_available=bool(asset.has_audio),
            face_presence=None,
            speech_presence=None,
        )

        return SourceMoment(
            moment_id=moment_id,
            media_id=asset.media_id,
            source_start_us=start_us,
            source_end_us=end_us,
            duration_us=duration_us,
            analysis_states=analysis_states,
            quality_signals=signals,
            confidence=1.0,
            status=SelectStatus.CANDIDATE,
            provenance={
                "segmenter": "SourceSegmenter_v1",
                "media_resolver_uri": asset.resolver_uri,
            },
        )
