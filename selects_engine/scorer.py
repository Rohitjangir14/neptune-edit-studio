"""Transparent deterministic moment scoring for Neptune Multi-Source Selects Engine V1.

Computes explainable score breakdowns with positive components and explicit penalties,
ensuring visual-only clips are evaluated fairly and unanalyzed signals remain neutral.
"""
from __future__ import annotations

import math
from typing import Dict, Iterable, List, Optional

from core_contracts import EditorialSignal, ObservationState, SignalType
from .models import SelectScoreBreakdown, SourceMoment, source_signals


def _overlap(start1: int, end1: int, start2: int, end2: int) -> bool:
    return start1 < end2 and start2 < end1


class SelectScorer:
    """Computes transparent, deterministic score breakdowns for candidate moments."""

    def __init__(self):
        self.version = "select_scoring_v1"
        self.weights = {
            "technical_quality": 0.22,
            "visual_interest": 0.18,
            "motion_quality": 0.15,
            "subject_presence": 0.10,
            "story_relevance": 0.15,
            "speech_relevance": 0.10,
            "novelty": 0.05,
            "duration_fit": 0.05,
        }
        self.penalty_weights = {
            "duplicate_penalty": 0.35,
            "uncertainty_penalty": 0.05,
        }

    def score_moment(
        self,
        moment: SourceMoment,
        signals: Optional[Iterable[EditorialSignal]] = None,
        peers: Optional[List[SourceMoment]] = None,
    ) -> SelectScoreBreakdown:
        """Scores a moment and returns an explainable SelectScoreBreakdown."""
        qs = moment.quality_signals
        signals_list = source_signals(moment, signals)
        peers_list = peers or []

        # 1. Technical quality: sharpness + exposure + stability
        # Map sharpness: 0..200 -> 0..1 using smooth saturating function
        sharpness_norm = min(1.0, math.sqrt(max(0.0, qs.sharpness)) / 14.0)
        technical_quality = (
            sharpness_norm * 0.45 +
            qs.exposure_score * 0.35 +
            qs.visual_stability * 0.20
        )

        # 2. Visual interest: contrast and luminance dynamics
        # Best around medium luminance with good exposure and stability
        lum_interest = 1.0 - (abs(qs.mean_luminance - 120.0) / 160.0)
        visual_interest = max(0.2, min(1.0, lum_interest * 0.6 + qs.exposure_score * 0.4))

        # 3. Motion quality: short-form reels favor healthy active motion (0.05 to 0.45)
        m = qs.motion_score
        if m < 0.02:
            motion_quality = 0.50 # Static shot, usable but neutral
        elif 0.05 <= m <= 0.45:
            motion_quality = 0.85 + min(0.15, (m - 0.05) / 0.40)
        else:
            motion_quality = max(0.40, 1.0 - (m - 0.45))

        # 4. Subject presence: honest handling of unanalyzed vs observed
        if moment.analysis_states.get("face_presence") == ObservationState.AVAILABLE:
            subject_presence = 0.85 if qs.face_presence else 0.45
        else:
            # Unanalyzed -> completely neutral 0.50
            subject_presence = 0.50

        # 5. Story relevance: overlap with Story signals if any exist
        story_relevance = 0.50 # Neutral default
        relevant_signals = [
            s for s in signals_list
            if _overlap(moment.source_start_us, moment.source_end_us, s.start_us, s.end_us)
        ]
        if relevant_signals:
            types = {s.signal_type for s in relevant_signals}
            if SignalType.HOOK in types:
                story_relevance = 0.95
            elif SignalType.KEY_STATEMENT in types:
                story_relevance = 0.90
            elif SignalType.CTA in types or SignalType.ENDING in types:
                story_relevance = 0.85
            elif SignalType.EMOTIONAL_MOMENT in types:
                story_relevance = 0.80
            elif SignalType.SECTION_BOUNDARY in types:
                story_relevance = 0.70

        # 6. Speech relevance: if speech analyzed, award; if silent/unsupported, keep neutral
        speech_state = moment.analysis_states.get("speech_story")
        if speech_state == ObservationState.AVAILABLE and qs.speech_presence is not None:
            speech_relevance = 0.85 if qs.speech_presence else 0.45
        else:
            # Neutral 0.50: silent clips are NOT penalized
            speech_relevance = 0.50

        # 7. Novelty: uniqueness relative to peers
        same_media_peers = [p for p in peers_list if p.media_id == moment.media_id and p.moment_id != moment.moment_id]
        novelty = 1.0 if not same_media_peers else max(0.5, 1.0 - (len(same_media_peers) * 0.08))

        # 8. Duration fit: sweet spot for reels is 2.0s to 3.5s
        dur_sec = moment.duration_us / 1_000_000.0
        if 2.0 <= dur_sec <= 3.8:
            duration_fit = 1.0
        elif dur_sec < 2.0:
            duration_fit = max(0.5, dur_sec / 2.0)
        else:
            duration_fit = max(0.5, 1.0 - ((dur_sec - 3.8) / 4.0))

        # Compile positive components
        components = {
            "technical_quality": round(technical_quality, 4),
            "visual_interest": round(visual_interest, 4),
            "motion_quality": round(motion_quality, 4),
            "subject_presence": round(subject_presence, 4),
            "story_relevance": round(story_relevance, 4),
            "speech_relevance": round(speech_relevance, 4),
            "novelty": round(novelty, 4),
            "duration_fit": round(duration_fit, 4),
        }

        # Penalties
        duplicate_penalty = 0.0
        if moment.duplicate_group_id and not moment.is_duplicate_preferred:
            duplicate_penalty = 1.0

        uncertainty_penalty = max(0.0, 1.0 - moment.confidence)

        penalties = {
            "duplicate_penalty": round(duplicate_penalty, 4),
            "uncertainty_penalty": round(uncertainty_penalty, 4),
        }

        # Weighted sum
        raw_positive = sum(components[k] * self.weights[k] for k in components)
        raw_penalty = sum(penalties[k] * self.penalty_weights[k] for k in penalties)
        final_score = round(max(0.0, min(1.0, raw_positive - raw_penalty)), 4)

        explanation = (
            f"Select score {final_score:.3f}: tech {technical_quality:.2f}, visual {visual_interest:.2f}, "
            f"motion {motion_quality:.2f}, story {story_relevance:.2f}; penalty {raw_penalty:.2f}"
        )

        breakdown = SelectScoreBreakdown(
            moment_id=moment.moment_id,
            policy_version=self.version,
            final_score=final_score,
            components=components,
            penalties=penalties,
            explanation=explanation,
        )

        moment.score_breakdown = breakdown
        moment.final_score = final_score
        return breakdown

    def score_moments(
        self,
        moments: List[SourceMoment],
        signals: Optional[Iterable[EditorialSignal]] = None,
    ) -> List[SourceMoment]:
        """Scores all moments deterministically."""
        signals_list = list(signals or [])
        for moment in moments:
            self.score_moment(moment, signals_list, moments)
        return moments
