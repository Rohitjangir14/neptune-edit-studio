"""Central deterministic conflict classification and candidate resolution."""
from __future__ import annotations

from typing import List, Optional, Tuple

from editing_core.actions import ActionType, PlanOrigin
from .decision_models import ConflictKind, ConflictRecord, ScoredCandidate


def action_span(action) -> Optional[Tuple[int, int]]:
    if action.interval:
        return action.interval.start_us, action.interval.end_us
    if action.time_us is not None:
        return action.time_us, action.time_us
    return None


def spans_overlap(left: Optional[Tuple[int, int]], right: Optional[Tuple[int, int]]) -> bool:
    if not left or not right:
        return False
    if left[0] == left[1]:
        return right[0] <= left[0] <= right[1]
    if right[0] == right[1]:
        return left[0] <= right[0] <= left[1]
    return left[0] < right[1] and right[0] < left[1]


class GlobalConflictResolver:
    version = "global_conflicts_v1"
    DESTRUCTIVE = {ActionType.REMOVE_RANGE, ActionType.TRIM_CLIP_START, ActionType.TRIM_CLIP_END, ActionType.REMOVE_ITEM}

    @staticmethod
    def precedence(candidate: ScoredCandidate):
        action = candidate.safe_action
        start = action_span(action)[0] if action_span(action) else 0
        manual = 1 if action.origin == PlanOrigin.USER else 0
        evidence_quality = candidate.score.positive.get("evidence", 0.0)
        return (-manual, -candidate.score.final_score, -action.priority, -evidence_quality,
                -candidate.candidate.confidence, start, candidate.candidate.candidate_id)

    def classify(self, left: ScoredCandidate, right: ScoredCandidate) -> ConflictKind:
        a, b = left.safe_action, right.safe_action
        overlap = spans_overlap(action_span(a), action_span(b))
        same_target = bool(set(a.target_ids) & set(b.target_ids))
        if not overlap and not same_target:
            return ConflictKind.COMPATIBLE
        if overlap and (a.action_type in self.DESTRUCTIVE or b.action_type in self.DESTRUCTIVE):
            return ConflictKind.HARD_CONFLICT
        same_family = self.family(a) == self.family(b)
        if overlap and same_family and (same_target or not a.target_ids or not b.target_ids or
                                        self.family(a) != "camera"):
            return ConflictKind.SOFT_CONFLICT
        if same_target and a.action_type == b.action_type and (not action_span(a) or not action_span(b)):
            return ConflictKind.SOFT_CONFLICT
        return ConflictKind.COMPATIBLE

    @staticmethod
    def family(action_or_type) -> str:
        action = action_or_type if hasattr(action_or_type, "action_type") else None
        action_type = action.action_type if action else action_or_type
        if action_type in {ActionType.SPLIT_CLIP, ActionType.TRIM_CLIP_START, ActionType.TRIM_CLIP_END, ActionType.REMOVE_RANGE, ActionType.REMOVE_ITEM}:
            return "cuts"
        if action_type == ActionType.SET_TRANSFORM:
            return "camera"
        if action_type == ActionType.UPDATE_COMPOSITION_LAYER:
            parameters = action.parameters if action else {}
            changes = parameters.get("changes", parameters)
            if parameters.get("camera_intent") or (action and action.metadata.get("camera_intent")):
                return "camera"
            if "masks" in changes:
                return "mask"
            if "content" in changes:
                return "graphics"
            return "visual"
        if action_type == ActionType.ADD_COMPOSITION_LAYER:
            parameters = action.parameters if action else {}
            layer = parameters.get("layer", parameters)
            layer_type = str(layer.get("layer_type", ""))
            if layer_type == "GRAPHIC_LAYER":
                return "graphics"
            if layer_type == "IMAGE_LAYER":
                return "overlay"
            return "visual"
        if action_type == ActionType.REMOVE_COMPOSITION_LAYER:
            return str(action.metadata.get("composition_category", "visual")) if action else "visual"
        if action_type in {ActionType.ADD_BROLL, ActionType.UPDATE_OVERLAY}:
            return "broll"
        if action_type in {ActionType.ADD_CAPTION, ActionType.UPDATE_CAPTION_STYLE}:
            return "captions"
        if action_type == ActionType.SET_AUDIO_LEVEL:
            return "audio"
        return action_type.value.lower()

    def resolve(self, candidates: List[ScoredCandidate]) -> tuple[List[ScoredCandidate], List[ConflictRecord], List[str]]:
        ordered = sorted(candidates, key=self.precedence)
        selected: List[ScoredCandidate] = []
        records: List[ConflictRecord] = []
        rejected: List[str] = []
        for candidate in ordered:
            blocker = None
            blocker_kind = ConflictKind.COMPATIBLE
            for existing in selected:
                kind = self.classify(candidate, existing)
                if kind != ConflictKind.COMPATIBLE:
                    blocker, blocker_kind = existing, kind
                    break
            if blocker:
                records.append(ConflictRecord(
                    left_candidate_id=blocker.candidate.candidate_id,
                    right_candidate_id=candidate.candidate.candidate_id,
                    kind=blocker_kind, winner_candidate_id=blocker.candidate.candidate_id,
                    loser_candidate_id=candidate.candidate.candidate_id,
                    reason=("Overlapping destructive actions cannot both execute." if blocker_kind == ConflictKind.HARD_CONFLICT
                            else "The higher-precedence candidate represents the overlapping action family."),
                ))
                rejected.append(candidate.candidate.candidate_id)
            else:
                selected.append(candidate)
        return selected, records, rejected
