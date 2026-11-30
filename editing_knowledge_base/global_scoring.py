"""Transparent deterministic scoring for protected CandidateEditAction items."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from core_contracts import EditorialSignal, SignalType
from editing_core.actions import ActionType, CandidateEditAction, EditAction
from .decision_models import ScoreBreakdown


def _span(action) -> Optional[Tuple[int, int]]:
    if action.interval:
        return action.interval.start_us, action.interval.end_us
    if action.time_us is not None:
        return action.time_us, action.time_us
    return None


def _overlap(a: Optional[Tuple[int, int]], b: Tuple[int, int]) -> bool:
    if not a:
        return False
    if a[0] == a[1]:
        return b[0] <= a[0] <= b[1]
    return a[0] < b[1] and b[0] < a[1]


def _iou(a: Optional[Tuple[int, int]], b: Optional[Tuple[int, int]]) -> float:
    if not a or not b or a[0] == a[1] or b[0] == b[1]:
        return 0.0
    intersection = max(0, min(a[1], b[1]) - max(a[0], b[0]))
    union = max(a[1], b[1]) - min(a[0], b[0])
    return intersection / union if union else 0.0


class GlobalScoringEngine:
    def __init__(self, config_path: Optional[Path] = None):
        raw = json.loads((config_path or Path(__file__).with_name("self_edit_policy.json")).read_text(encoding="utf-8"))
        self.config = raw["scoring"]
        self.version = self.config["version"]
        self.minimum_score = float(self.config["minimum_automatic_score"])

    def score(self, candidate: CandidateEditAction, safe_action: EditAction,
              signals: Iterable[EditorialSignal], all_candidates: Iterable[CandidateEditAction],
              existing_automatic_times_us: Optional[List[int]] = None) -> ScoreBreakdown:
        signals = list(signals)
        peers = list(all_candidates)
        span = _span(safe_action)
        relevant = [s for s in signals if _overlap(span, (s.start_us, s.end_us))]
        destructive = safe_action.action_type in {
            ActionType.REMOVE_RANGE, ActionType.TRIM_CLIP_START, ActionType.TRIM_CLIP_END, ActionType.REMOVE_ITEM,
        }
        camera = safe_action.action_type in {ActionType.SET_TRANSFORM, ActionType.UPDATE_COMPOSITION_LAYER}
        evidence_quality = min(1.0, len(candidate.evidence) / 2.0)
        story_alignment = 0.55
        if any(s.signal_type == SignalType.HOOK for s in relevant):
            story_alignment = 0.72
        if destructive and any(s.signal_type in (SignalType.KEY_STATEMENT, SignalType.CTA, SignalType.ENDING) for s in relevant):
            story_alignment = 0.15
        if destructive and any(s.signal_type == SignalType.EMOTIONAL_MOMENT for s in relevant):
            story_alignment = min(story_alignment, 0.25)
        if camera and any(s.signal_type == SignalType.HOOK for s in relevant):
            story_alignment = 0.82
        if camera and any(s.signal_type == SignalType.KEY_STATEMENT for s in relevant):
            story_alignment = 0.88
        if camera and any(s.signal_type in (SignalType.EMOTIONAL_MOMENT, SignalType.CTA, SignalType.ENDING) for s in relevant):
            story_alignment = min(story_alignment, 0.28)
        pacing_alignment = 0.55
        if destructive and any(s.signal_type == SignalType.PACING_FAST for s in relevant):
            pacing_alignment = 0.75
        if destructive and any(s.signal_type == SignalType.PACING_SLOW for s in relevant):
            pacing_alignment = 0.20
        if any(s.signal_type in (SignalType.DEAD_AIR, SignalType.HESITATION) for s in relevant):
            pacing_alignment = max(pacing_alignment, 0.88)
        if camera and any(s.signal_type == SignalType.STATIC_SECTION for s in relevant):
            pacing_alignment = 0.92
        if camera and any(s.signal_type == SignalType.PACING_SLOW for s in relevant):
            pacing_alignment = min(pacing_alignment, 0.25)
        timing_quality = float(candidate.metadata.get("timing_quality", 0.85 if span else 0.65))
        same_type = [p for p in peers if p.candidate_id != candidate.candidate_id and p.action_type == candidate.action_type]
        redundancy = max((_iou(span, _span(p)) for p in same_type), default=0.0)
        novelty = 1.0 - redundancy
        center = span[0] if span else 0
        nearby_window = int(self.config["nearby_window_us"])
        nearby_count = sum(1 for p in peers if p.candidate_id != candidate.candidate_id and _span(p)
                           and abs(_span(p)[0] - center) < nearby_window)
        density = min(1.0, nearby_count / 4.0)
        repeated = sum(1 for p in peers if p.candidate_id != candidate.candidate_id and p.source_rule == candidate.source_rule)
        repetition = min(1.0, repeated / 5.0)
        uncertainty = max(1.0 - candidate.confidence, float(candidate.metadata.get("uncertainty", 0.0)))
        nearby_auto = min(1.0, sum(1 for t in (existing_automatic_times_us or []) if abs(t - center) < nearby_window) / 2.0)
        over_editing = 0.0
        if destructive and any(s.signal_type in (SignalType.KEY_STATEMENT, SignalType.EMOTIONAL_MOMENT, SignalType.CTA, SignalType.ENDING) for s in relevant):
            over_editing = max((s.importance for s in relevant if s.signal_type in
                                (SignalType.KEY_STATEMENT, SignalType.EMOTIONAL_MOMENT, SignalType.CTA, SignalType.ENDING)), default=0.0)
        if camera and any(s.signal_type in (SignalType.EMOTIONAL_MOMENT, SignalType.CTA, SignalType.ENDING) for s in relevant):
            over_editing = max((s.importance * 0.75 for s in relevant if s.signal_type in
                                (SignalType.EMOTIONAL_MOMENT, SignalType.CTA, SignalType.ENDING)), default=0.0)

        positive = {
            "confidence": candidate.confidence, "benefit": candidate.estimated_editorial_benefit,
            "evidence": evidence_quality, "story_alignment": story_alignment,
            "pacing_alignment": pacing_alignment, "timing_quality": timing_quality, "novelty": novelty,
        }
        penalties = {
            "uncertainty": uncertainty, "weak_evidence": 1.0 - evidence_quality,
            "redundancy": redundancy, "nearby_automatic_edits": nearby_auto,
            "excessive_density": density, "repetition": repetition, "over_editing_risk": over_editing,
        }
        raw_positive = sum(positive[k] * float(self.config["weights"][k]) for k in positive)
        raw_penalty = sum(penalties[k] * float(self.config["penalty_weights"][k]) for k in penalties)
        final = round(max(0.0, min(1.0, raw_positive - raw_penalty)), 6)
        return ScoreBreakdown(
            candidate_id=candidate.candidate_id, policy_version=self.version, final_score=final,
            positive={k: round(v, 6) for k, v in positive.items()},
            penalties={k: round(v, 6) for k, v in penalties.items()},
            explanation=(f"Deterministic weighted score {final:.3f}: confidence {candidate.confidence:.2f}, "
                         f"benefit {candidate.estimated_editorial_benefit:.2f}, story {story_alignment:.2f}, "
                         f"pacing {pacing_alignment:.2f}; total penalty {raw_penalty:.3f}."),
        )
