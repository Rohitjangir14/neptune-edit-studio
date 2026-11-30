"""Conservative protection validation between candidate actions and EditPlan.

This extends the editorial-rule layer.  It never mutates a timeline or project
file; the frozen EditEngine remains the only component that applies a plan.
"""
from __future__ import annotations

import enum
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from editing_core.actions import ActionInterval, ActionType, EditAction, EditPlan, PlanOrigin
from editing_core.models import CanonicalTimeline


class ObservationState(str, enum.Enum):
    AVAILABLE = "AVAILABLE"
    NOT_ANALYZED = "NOT_ANALYZED"
    UNSUPPORTED = "UNSUPPORTED"
    FAILED = "FAILED"


class RuleOutcome(str, enum.Enum):
    ALLOW = "ALLOW"
    REJECT = "REJECT"
    ADJUST = "ADJUST"
    ABSTAIN = "ABSTAIN"


class Observation(BaseModel):
    observation_type: str
    state: ObservationState
    data: Dict[str, Any] = Field(default_factory=dict)
    evidence: List[Dict[str, Any]] = Field(default_factory=list)


class ProtectionRuleMetadata(BaseModel):
    rule_id: str
    version: str
    category: str
    protection_level: str
    priority: int
    required_observations: List[str]
    applicable_actions: List[str]
    unknown_policy: RuleOutcome
    tunable_parameters: Dict[str, Any]
    explanation: str
    supported_capabilities: List[str]


class RuleResult(BaseModel):
    rule_id: str
    rule_version: str
    action_id: str
    outcome: RuleOutcome
    explanation: str
    adjusted_action: Optional[EditAction] = None
    evidence: List[Dict[str, Any]] = Field(default_factory=list)


class CandidateDecision(BaseModel):
    original_action: EditAction
    resolved_action: Optional[EditAction] = None
    outcome: RuleOutcome
    results: List[RuleResult]


class ProtectionReport(BaseModel):
    decisions: List[CandidateDecision]

    @property
    def accepted_actions(self) -> List[EditAction]:
        return [d.resolved_action for d in self.decisions if d.outcome in (RuleOutcome.ALLOW, RuleOutcome.ADJUST) and d.resolved_action]

    def to_edit_plan(self, *, project_id: str, expected_revision: int,
                     origin: PlanOrigin = PlanOrigin.RULE, summary: str = "Protected edit plan") -> EditPlan:
        """The explicit boundary for future scoring, immediately before EditPlan."""
        return EditPlan(project_id=project_id, expected_revision=expected_revision,
                        actions=self.accepted_actions, origin=origin, summary=summary,
                        warnings=[r.explanation for d in self.decisions for r in d.results
                                  if r.outcome in (RuleOutcome.REJECT, RuleOutcome.ABSTAIN)])


class ProtectionRuleRegistry:
    """Loads protection metadata and thresholds beside the existing rule catalogs."""
    def __init__(self, path: Optional[Path] = None):
        raw = json.loads((path or Path(__file__).with_name("protection_rules.json")).read_text(encoding="utf-8"))
        self.schema_version = raw["schema_version"]
        self.parameters = raw["parameters"]
        self.rules = {r["rule_id"]: ProtectionRuleMetadata.model_validate(r) for r in raw["rules"]}


class ProtectionPipeline:
    RULE_ORDER = (
        "protection.locked_edits", "protection.missing_analysis",
        "protection.spoken_word_boundary", "protection.meaningful_pause",
        "protection.semantic_meaning", "protection.important_visual_moment",
    )
    AUTOMATED_ORIGINS = {PlanOrigin.RULE, PlanOrigin.TEMPLATE, PlanOrigin.MODEL_ASSISTED, PlanOrigin.REFERENCE_TEMPLATE}

    def __init__(self, registry: Optional[ProtectionRuleRegistry] = None):
        self.registry = registry or ProtectionRuleRegistry()

    def evaluate(self, timeline: CanonicalTimeline, actions: List[EditAction],
                 observations: Dict[str, Observation]) -> ProtectionReport:
        return ProtectionReport(decisions=[self._evaluate_one(timeline, action, observations) for action in actions])

    def _evaluate_one(self, timeline: CanonicalTimeline, action: EditAction,
                      observations: Dict[str, Observation]) -> CandidateDecision:
        current = action
        results: List[RuleResult] = []
        for rule_id in self.RULE_ORDER:
            meta = self.registry.rules[rule_id]
            if action.action_type.value not in meta.applicable_actions:
                continue
            result = self._run(rule_id, meta, timeline, current, observations)
            results.append(result)
            if result.outcome == RuleOutcome.ADJUST and result.adjusted_action:
                current = result.adjusted_action
            elif result.outcome in (RuleOutcome.REJECT, RuleOutcome.ABSTAIN):
                return CandidateDecision(original_action=action, outcome=result.outcome, results=results)
        outcome = RuleOutcome.ADJUST if current != action else RuleOutcome.ALLOW
        return CandidateDecision(original_action=action, resolved_action=current, outcome=outcome, results=results)

    def _result(self, meta: ProtectionRuleMetadata, action: EditAction, outcome: RuleOutcome,
                explanation: str, *, adjusted: Optional[EditAction] = None,
                evidence: Optional[List[Dict[str, Any]]] = None) -> RuleResult:
        return RuleResult(rule_id=meta.rule_id, rule_version=meta.version, action_id=action.action_id,
                          outcome=outcome, explanation=explanation, adjusted_action=adjusted,
                          evidence=evidence or [])

    def _run(self, rule_id: str, meta: ProtectionRuleMetadata, timeline: CanonicalTimeline,
             action: EditAction, observations: Dict[str, Observation]) -> RuleResult:
        if rule_id == "protection.missing_analysis":
            required = self._required_for(action)
            unavailable = [(name, observations.get(name)) for name in required
                           if observations.get(name) is None or observations[name].state != ObservationState.AVAILABLE]
            if unavailable:
                states = [{"observation": n, "state": o.state.value if o else ObservationState.NOT_ANALYZED.value}
                          for n, o in unavailable]
                return self._result(meta, action, RuleOutcome.ABSTAIN,
                                    "Required analysis is unavailable; the candidate was not forwarded.", evidence=states)
            return self._result(meta, action, RuleOutcome.ALLOW, "All required observations are available.")
        if rule_id == "protection.locked_edits":
            return self._locked(meta, timeline, action)
        if rule_id == "protection.spoken_word_boundary":
            return self._word_boundary(meta, action, observations["transcript_words"])
        if rule_id == "protection.meaningful_pause":
            return self._pause(meta, action, observations["pause_classification"])
        if rule_id == "protection.semantic_meaning":
            return self._semantic(meta, timeline, action, observations["transcript_words"])
        observation = observations.get("visual_importance")
        if observation is None and action.action_type == ActionType.UPDATE_COMPOSITION_LAYER and not action.parameters.get("requires_visual_analysis", True):
            return self._result(meta, action, RuleOutcome.ALLOW, "Configured centered camera move does not require fabricated visual location.")
        return self._visual(meta, action, observation)

    @staticmethod
    def _required_for(action: EditAction) -> List[str]:
        required: List[str] = []
        if action.action_type in {ActionType.SPLIT_CLIP, ActionType.TRIM_CLIP_START, ActionType.TRIM_CLIP_END, ActionType.REMOVE_RANGE, ActionType.REMOVE_ITEM}:
            required.append("transcript_words")
        if action.action_type == ActionType.REMOVE_RANGE:
            required.append("pause_classification")
        if action.action_type in {ActionType.ADD_BROLL, ActionType.UPDATE_OVERLAY}:
            required.append("visual_importance")
        if action.action_type == ActionType.UPDATE_COMPOSITION_LAYER and action.parameters.get("requires_visual_analysis", True):
            required.append("visual_importance")
        return required

    @staticmethod
    def _action_span(action: EditAction, timeline: Optional[CanonicalTimeline] = None) -> Optional[Tuple[int, int]]:
        if action.interval:
            return action.interval.start_us, action.interval.end_us
        if action.time_us is not None:
            return action.time_us, action.time_us
        if timeline:
            for target in action.target_ids:
                try:
                    _, item = timeline.item(target)
                    return item.timeline_start_us, item.timeline_end_us
                except KeyError:
                    pass
        return None

    @staticmethod
    def _overlaps(a: Tuple[int, int], b: Tuple[int, int]) -> bool:
        if a[0] == a[1]:
            return b[0] < a[0] < b[1]
        return a[0] < b[1] and b[0] < a[1]

    def _locked(self, meta: ProtectionRuleMetadata, timeline: CanonicalTimeline, action: EditAction) -> RuleResult:
        if action.origin not in self.AUTOMATED_ORIGINS:
            return self._result(meta, action, RuleOutcome.ALLOW, "The candidate is an explicit user edit.")
        span = self._action_span(action, timeline)
        for track in timeline.tracks:
            target_track = track.track_id in action.target_ids
            affected = [i for i in track.items if i.item_id in action.target_ids or
                        (span is not None and self._overlaps(span, (i.timeline_start_us, i.timeline_end_us)))]
            if (target_track or affected) and (track.locked or any(i.locked for i in affected)):
                evidence = [{"track_id": track.track_id, "locked_items": [i.item_id for i in affected if i.locked]}]
                return self._result(meta, action, RuleOutcome.REJECT,
                                    "Automated candidate intersects a locked track or item.", evidence=evidence)
        for layer in timeline.composition.layers:
            layer_span = (layer.timeline_start_us, layer.timeline_end_us)
            if layer.locked and (layer.layer_id in action.target_ids or
                                 (span is not None and self._overlaps(span, layer_span))):
                return self._result(meta, action, RuleOutcome.REJECT,
                                    "Automated candidate intersects a locked composition layer.",
                                    evidence=[{"layer_id": layer.layer_id}])
        return self._result(meta, action, RuleOutcome.ALLOW, "No locked target or interval is affected.")

    def _word_boundary(self, meta: ProtectionRuleMetadata, action: EditAction, observation: Observation) -> RuleResult:
        words = observation.data.get("words", [])
        boundaries: List[Tuple[str, int]] = []
        if action.action_type == ActionType.SPLIT_CLIP and action.time_us is not None:
            boundaries = [("time", action.time_us)]
        elif action.interval:
            if action.action_type in (ActionType.REMOVE_RANGE, ActionType.TRIM_CLIP_START):
                boundaries.append(("start", action.interval.start_us))
            if action.action_type in (ActionType.REMOVE_RANGE, ActionType.TRIM_CLIP_END):
                boundaries.append(("end", action.interval.end_us))
        adjustments: Dict[str, int] = {}
        max_snap = int(self.registry.parameters["spoken_word_max_snap_us"])
        for label, value in boundaries:
            word = next((w for w in words if int(w["start_us"]) < value < int(w["end_us"])), None)
            if not word:
                continue
            edges = [int(word["start_us"]), int(word["end_us"])]
            nearest = min(edges, key=lambda edge: (abs(edge - value), edge))
            if abs(nearest - value) > max_snap:
                return self._result(meta, action, RuleOutcome.REJECT,
                                    f"{label} boundary falls inside '{word.get('word', '')}' and has no safe nearby edge.", evidence=[word])
            adjustments[label] = nearest
        if not adjustments:
            return self._result(meta, action, RuleOutcome.ALLOW, "Cut boundaries do not fall inside a spoken word.")
        if "time" in adjustments:
            adjusted = action.model_copy(update={"time_us": adjustments["time"]})
        else:
            interval = action.interval.model_copy(update={
                "start_us": adjustments.get("start", action.interval.start_us),
                "end_us": adjustments.get("end", action.interval.end_us),
            })
            if interval.end_us <= interval.start_us:
                return self._result(meta, action, RuleOutcome.REJECT, "Boundary snapping would create an invalid interval.")
            adjusted = action.model_copy(update={"interval": interval})
        return self._result(meta, action, RuleOutcome.ADJUST, "Cut boundary snapped to a spoken-word edge.", adjusted=adjusted,
                            evidence=[{"adjustments_us": adjustments}])

    def _pause(self, meta: ProtectionRuleMetadata, action: EditAction, observation: Observation) -> RuleResult:
        span = self._action_span(action)
        matches = [p for p in observation.data.get("intervals", [])
                   if span and self._overlaps(span, (int(p["start_us"]), int(p["end_us"])))]
        if not matches:
            return self._result(meta, action, RuleOutcome.ABSTAIN, "No pause classification covers the removal interval.")
        classes = {str(p.get("classification", "unknown")) for p in matches}
        if "meaningful_pause" in classes:
            return self._result(meta, action, RuleOutcome.REJECT, "Removal overlaps a meaningful pause.", evidence=matches)
        if classes == {"eligible_dead_air"}:
            return self._result(meta, action, RuleOutcome.ALLOW, "Removal is covered by explicitly eligible dead air.", evidence=matches)
        return self._result(meta, action, RuleOutcome.ABSTAIN, "Pause classification is not safely actionable.", evidence=matches)

    def _semantic(self, meta: ProtectionRuleMetadata, timeline: CanonicalTimeline, action: EditAction,
                  observation: Observation) -> RuleResult:
        span = self._action_span(action, timeline)
        if not span:
            return self._result(meta, action, RuleOutcome.ABSTAIN, "The semantic removal interval is unknown.")
        groups = self.registry.parameters["semantic_tokens"]
        guarded = {token.lower() for values in groups.values() for token in values}
        evidence = []
        for word in observation.data.get("words", []):
            word_span = (int(word["start_us"]), int(word["end_us"]))
            token = str(word.get("word", "")).lower().strip(".,!?;:\"'()[]{}")
            critical_number = bool(word.get("critical_number"))
            if self._overlaps(span, word_span) and (token in guarded or critical_number):
                evidence.append({**word, "guard": "critical_number" if critical_number else "meaning_token"})
        if evidence:
            return self._result(meta, action, RuleOutcome.REJECT, "Candidate removes a known meaning-critical token.", evidence=evidence)
        return self._result(meta, action, RuleOutcome.ALLOW, "No known meaning-critical token is removed.")

    def _visual(self, meta: ProtectionRuleMetadata, action: EditAction, observation: Observation) -> RuleResult:
        if action.action_type == ActionType.UPDATE_COMPOSITION_LAYER:
            span = self._action_span(action)
            important = [v for v in observation.data.get("intervals", [])
                         if bool(v.get("important")) and span and self._overlaps(span, (int(v["start_us"]), int(v["end_us"])))]
            if important and not action.parameters.get("preserves_important_visual", False):
                return self._result(meta, action, RuleOutcome.REJECT,
                                    "Camera transform could crop an important visual region.", evidence=important)
            return self._result(meta, action, RuleOutcome.ALLOW, "Camera transform preserves known important visual regions.")
        mode = str(action.parameters.get("display_mode", action.parameters.get("overlay_mode", "fullscreen"))).lower()
        obscures = bool(action.parameters.get("obscures_video", mode in self.registry.parameters["obscuring_overlay_modes"]))
        if not obscures:
            return self._result(meta, action, RuleOutcome.ALLOW, "Overlay is explicitly non-obscuring.")
        span = self._action_span(action)
        important = [v for v in observation.data.get("intervals", [])
                     if bool(v.get("important")) and span and self._overlaps(span, (int(v["start_us"]), int(v["end_us"])))]
        if important:
            return self._result(meta, action, RuleOutcome.REJECT, "Obscuring overlay intersects an important visual moment.", evidence=important)
        return self._result(meta, action, RuleOutcome.ALLOW, "No explicitly important visual moment is obscured.")


protection_rule_registry = ProtectionRuleRegistry()
