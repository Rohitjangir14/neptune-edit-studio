"""Deterministic select ordering for Neptune Multi-Source Selects Engine V1.

Arranges accepted selects into a compelling narrative arc:
Opener (hook/visual punch) -> Dynamic Varied Middle (source alternation) -> Strong Closer.
"""
from __future__ import annotations

from typing import Iterable, List, Optional

from core_contracts import EditorialSignal, SignalType
from .models import OrderedSelectSequence, SourceMoment, source_signals


def _has_signal(moment: SourceMoment, signals: List[EditorialSignal], target_type: SignalType) -> bool:
    for s in source_signals(moment, signals):
        if s.signal_type == target_type and moment.source_start_us < s.end_us and s.start_us < moment.source_end_us:
            return True
    return False


class SelectOrderer:
    """Arranges accepted moments into a coherent, high-engagement sequence."""

    def __init__(self, strategy_name: str = "opener_dynamic_closer_v1"):
        self.strategy_name = strategy_name

    def order(
        self,
        accepted_selects: List[SourceMoment],
        signals: Optional[Iterable[EditorialSignal]] = None,
    ) -> OrderedSelectSequence:
        """Determines the playback sequence of accepted moments."""
        if not accepted_selects:
            return OrderedSelectSequence(items=[], total_duration_us=0, ordering_strategy=self.strategy_name)

        if len(accepted_selects) == 1:
            return OrderedSelectSequence(
                items=accepted_selects,
                total_duration_us=accepted_selects[0].duration_us,
                ordering_strategy=self.strategy_name,
            )

        signals_list = list(signals or [])
        pool = list(accepted_selects)

        # 1. Select Opener
        # Prefer story HOOK if present; otherwise moment with highest visual interest & motion
        hook_candidates = [m for m in pool if _has_signal(m, signals_list, SignalType.HOOK)]
        if hook_candidates:
            hook_candidates.sort(key=lambda m: m.final_score, reverse=True)
            opener = hook_candidates[0]
        else:
            pool.sort(
                key=lambda m: (
                    m.quality_signals.exposure_score * 0.4 +
                    m.quality_signals.motion_score * 0.3 +
                    m.final_score * 0.3
                ),
                reverse=True,
            )
            opener = pool[0]

        pool.remove(opener)

        # 2. Select Closer (if at least 1 remaining)
        closer = None
        if pool:
            cta_candidates = [
                m for m in pool
                if _has_signal(m, signals_list, SignalType.CTA) or _has_signal(m, signals_list, SignalType.ENDING)
            ]
            if cta_candidates:
                cta_candidates.sort(key=lambda m: m.final_score, reverse=True)
                closer = cta_candidates[0]
            else:
                # Pick highest quality remaining moment with stable framing
                pool.sort(
                    key=lambda m: (
                        m.quality_signals.visual_stability * 0.5 +
                        m.final_score * 0.5
                    ),
                    reverse=True,
                )
                closer = pool[0]
            pool.remove(closer)

        # 3. Order Middle (maximize source alternation & motion variety)
        middle: List[SourceMoment] = []
        last_media_id = opener.media_id

        while pool:
            # Prefer moments from a different source video than the preceding shot
            different_source = [m for m in pool if m.media_id != last_media_id]
            candidates = different_source if different_source else pool

            # Pick the top scoring among candidates
            candidates.sort(key=lambda m: m.final_score, reverse=True)
            chosen = candidates[0]

            middle.append(chosen)
            pool.remove(chosen)
            last_media_id = chosen.media_id

        # Assemble full sequence
        ordered = [opener] + middle
        if closer:
            ordered.append(closer)

        total_duration_us = sum(m.duration_us for m in ordered)
        return OrderedSelectSequence(
            items=ordered,
            total_duration_us=total_duration_us,
            ordering_strategy=self.strategy_name,
        )
