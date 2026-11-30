"""Conservative bad footage filter for Neptune Multi-Source Selects Engine V1.

Rejects strictly unreadable, pitch black, or severely corrupt footage while conservatively
preserving static, dark-artistic, silent, or transcript-free material.
"""
from __future__ import annotations

from typing import List, Tuple

from core_contracts import ObservationState
from .models import RejectionCode, SelectStatus, SourceMoment


class BadFootageFilter:
    """Filters out unusable footage using conservative threshold checks."""

    def __init__(
        self,
        *,
        min_usable_duration_us: int = 1_000_000,
        black_luminance_threshold: float = 5.0,
        extreme_blur_threshold: float = 5.0,
    ):
        self.min_usable_duration_us = min_usable_duration_us
        self.black_luminance_threshold = black_luminance_threshold
        self.extreme_blur_threshold = extreme_blur_threshold

    def evaluate(self, moment: SourceMoment) -> Tuple[bool, str]:
        """Checks if a moment is unusable.
        
        Returns:
            (is_usable: bool, rejection_reason: str)
        """
        # 1. Invalid bounds
        if moment.source_end_us <= moment.source_start_us:
            return False, RejectionCode.REJECTED_INVALID_DURATION.value

        # 2. Too short to be usable
        if moment.duration_us < self.min_usable_duration_us:
            return False, RejectionCode.REJECTED_TOO_SHORT.value

        # 3. Technical decoding failure
        if moment.analysis_states.get("technical_quality") == ObservationState.FAILED:
            return False, RejectionCode.REJECTED_CORRUPTED.value

        # 4. Completely black / unlit empty frames (mean luminance < 5.0)
        # Only evaluate if technical analysis actually ran
        if moment.analysis_states.get("technical_quality") == ObservationState.AVAILABLE:
            if moment.quality_signals.mean_luminance < self.black_luminance_threshold:
                return False, RejectionCode.REJECTED_BLACK_FRAME.value

            # 5. Extreme blur / unrecoverable focus loss
            if moment.quality_signals.sharpness < self.extreme_blur_threshold:
                return False, RejectionCode.REJECTED_EXTREME_BLUR.value

        # Conservative: Static footage, silent footage, or dark footage (>= 5.0) is USABLE!
        return True, ""

    def filter_moments(
        self,
        moments: List[SourceMoment],
    ) -> Tuple[List[SourceMoment], List[SourceMoment]]:
        """Partitions moments into (usable_candidates, rejected_moments)."""
        usable: List[SourceMoment] = []
        rejected: List[SourceMoment] = []

        for moment in moments:
            ok, reason = self.evaluate(moment)
            if ok:
                usable.append(moment)
            else:
                moment.status = SelectStatus.REJECTED
                moment.rejection_reason = reason
                rejected.append(moment)

        return usable, rejected
