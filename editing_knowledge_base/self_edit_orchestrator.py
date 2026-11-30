"""Authoritative planning-only orchestration for Neptune Self Edit."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Protocol

from pydantic import BaseModel

from core_contracts import EditorialSignal, ObservationState
from editing_core.actions import CandidateEditAction, EditAction, EditPlan, PlanOrigin
from editing_core.models import CanonicalTimeline
from .conflict_resolver import GlobalConflictResolver, action_span
from .decision_models import CandidateDecision, DecisionReason, ScoredCandidate, SelfEditResult
from .editing_budgets import EditingBudgetEngine
from .global_scoring import GlobalScoringEngine
from .pacing_rules import PacingContext, PacingPipeline
from .protection_rules import (
    Observation as ProtectionObservation, ObservationState as ProtectionObservationState,
    ProtectionPipeline, RuleOutcome,
)
from .story_rules import StoryContext, StoryObservation, StoryPipeline


class CandidateGenerationContext(BaseModel):
    project_id: str
    expected_revision: int
    timeline: CanonicalTimeline
    observations: Dict[str, Any]
    editorial_signals: List[EditorialSignal]


class CandidateGenerator(Protocol):
    def generate(self, context: CandidateGenerationContext) -> Iterable[CandidateEditAction]: ...


class CandidateGeneratorRegistry:
    def __init__(self):
        self._generators: Dict[str, Any] = {}

    def register(self, name: str, generator: Any) -> None:
        if not name or name in self._generators:
            raise ValueError(f"Candidate generator name must be unique: {name!r}")
        self._generators[name] = generator

    def generate(self, context: CandidateGenerationContext) -> List[CandidateEditAction]:
        results: List[CandidateEditAction] = []
        for name in sorted(self._generators):
            generator = self._generators[name]
            produced = generator.generate(context) if hasattr(generator, "generate") else generator(context)
            for candidate in produced:
                item = CandidateEditAction.model_validate(candidate)
                results.append(item.model_copy(update={"metadata": {**item.metadata, "generator": name}}))
        return results


class SelfEditOrchestrator:
    """Runs story, pacing, protection, scoring, conflicts, budgets and plan assembly."""
    version = "self_edit_orchestrator_v1"

    def __init__(self, *, story: Optional[StoryPipeline] = None,
                 pacing: Optional[PacingPipeline] = None,
                 protection: Optional[ProtectionPipeline] = None,
                 scoring: Optional[GlobalScoringEngine] = None,
                 conflicts: Optional[GlobalConflictResolver] = None,
                 budgets: Optional[EditingBudgetEngine] = None):
        self.story = story or StoryPipeline()
        self.pacing = pacing or PacingPipeline()
        self.protection = protection or ProtectionPipeline()
        self.scoring = scoring or GlobalScoringEngine()
        self.conflicts = conflicts or GlobalConflictResolver()
        self.budgets = budgets or EditingBudgetEngine()
        self.generators = CandidateGeneratorRegistry()
        raw = json.loads(Path(__file__).with_name("self_edit_policy.json").read_text(encoding="utf-8"))
        self.supported_capabilities = set(raw["supported_candidate_capabilities"])
        self.rule_priorities = raw.get("rule_priorities", {})

    def register_candidate_generator(self, name: str, generator: Any) -> None:
        self.generators.register(name, generator)

    def plan_color(self, *, source_path, project_state, intent="", director=None):
        """Opt-in clip color stage; returns an editable proposal without mutating state.

        Color is not a temporal edit or a camera candidate. The caller applies its
        proposal through ProjectManager with the same expected revision.
        """
        if director is None:
            from .color_grading.curated_director import PresetDirector
            if not hasattr(self, '_color_director'):
                self._color_director = PresetDirector()
            director = self._color_director
        return director.plan(source_path, project_state, intent)

    @staticmethod
    def _state_value(value: Any) -> str:
        if isinstance(value, dict):
            state = value.get("state", "AVAILABLE")
            return str(getattr(state, "value", state))
        state = getattr(value, "state", None)
        return str(getattr(state, "value", state) or "AVAILABLE")

    @staticmethod
    def _observation_parts(name: str, value: Any):
        if isinstance(value, dict):
            return (value.get("observation_type", name),
                    dict(value.get("data", value)), list(value.get("evidence", [])))
        return (getattr(value, "observation_type", name),
                dict(getattr(value, "data", {})), list(getattr(value, "evidence", [])))

    def _story_context(self, timeline: CanonicalTimeline, observations: Dict[str, Any]) -> StoryContext:
        transcript = observations.get("transcript_words")
        transcript_data = self._observation_parts("transcript_words", transcript)[1] if transcript else {}
        words = transcript_data.get("words", [])
        story_obs = {}
        for name, value in observations.items():
            try:
                observation_type, data, evidence = self._observation_parts(name, value)
                story_obs[name] = StoryObservation(
                    observation_type=observation_type,
                    state=ObservationState(self._state_value(value)),
                    data=data, evidence=evidence,
                )
            except ValueError:
                continue
        return StoryContext(transcript_words=words, observations=story_obs, duration_us=timeline.duration_us)

    def _protection_observations(self, observations: Dict[str, Any]) -> Dict[str, ProtectionObservation]:
        normalized = {}
        for name, value in observations.items():
            try:
                observation_type, data, evidence = self._observation_parts(name, value)
                normalized[name] = ProtectionObservation(
                    observation_type=observation_type,
                    state=ProtectionObservationState(self._state_value(value)),
                    data=data, evidence=evidence,
                )
            except ValueError:
                continue
        return normalized

    @staticmethod
    def _plan_order(scored: List[ScoredCandidate]) -> List[EditAction]:
        destructive = {"REMOVE_RANGE", "TRIM_CLIP_START", "TRIM_CLIP_END", "REMOVE_ITEM"}
        return [item.safe_action for item in sorted(
            scored,
            # Materialize output-time camera animation before ripple operations;
            # EditEngine then retimes it through the same canonical cut.
            key=lambda x: (0 if x.safe_action.action_type.value == "UPDATE_COMPOSITION_LAYER"
                           else 1 if x.safe_action.action_type.value in destructive else 2,
                           -(action_span(x.safe_action) or (0, 0))[0], x.candidate.candidate_id),
        )]

    def plan(self, *, project_id: str, expected_revision: int, timeline: CanonicalTimeline,
             observations: Dict[str, Any], candidates: Optional[List[CandidateEditAction]] = None,
             existing_automatic_times_us: Optional[List[int]] = None) -> SelfEditResult:
        timeline_before = timeline.model_dump()
        story_report = self.story.evaluate(self._story_context(timeline, observations))
        pacing_report = self.pacing.evaluate(PacingContext.from_inputs(
            timeline=timeline, story_signals=story_report.signals, observations=observations,
        ))
        signals = sorted([*story_report.signals, *pacing_report.signals],
                         key=lambda s: (s.start_us, s.signal_type.value, s.source_rule))
        generation_context = CandidateGenerationContext(
            project_id=project_id, expected_revision=expected_revision, timeline=timeline,
            observations=observations, editorial_signals=signals,
        )
        all_candidates = [*pacing_report.candidate_actions, *(candidates or []), *self.generators.generate(generation_context)]
        ids = [c.candidate_id for c in all_candidates]
        if len(ids) != len(set(ids)):
            raise ValueError("Candidate IDs must be unique across all generators")
        all_candidates = sorted(all_candidates,
                                key=lambda c: ((c.interval.start_us if c.interval else c.time_us or 0), c.candidate_id))
        # Attach the current revision and provenance before any decision stage.
        all_candidates = [c.model_copy(update={
            "expected_revision": expected_revision,
            "provenance": c.provenance or {"source_rule": c.source_rule},
        }) for c in all_candidates]

        decisions: Dict[str, CandidateDecision] = {}
        scored: List[ScoredCandidate] = []
        all_scores = []
        protection_obs = self._protection_observations(observations)
        for candidate in all_candidates:
            cid = candidate.candidate_id
            action = candidate.to_edit_action().model_copy(update={
                "created_at": 0.0,
                "priority": int(self.rule_priorities.get(candidate.source_rule, candidate.estimated_editorial_benefit * 1000)),
            })
            protected = self.protection.evaluate(timeline, [action], protection_obs).decisions[0]
            if protected.outcome in (RuleOutcome.REJECT, RuleOutcome.ABSTAIN):
                reason = (DecisionReason.PROTECTION_REJECTED if protected.outcome == RuleOutcome.REJECT
                          else DecisionReason.PROTECTION_ABSTAINED)
                decisions[cid] = CandidateDecision(
                    candidate_id=cid, original_candidate=candidate, protection_outcome=protected.outcome,
                    protection_results=protected.results, decision=reason,
                    explanation=protected.results[-1].explanation,
                )
                continue
            safe_action = protected.resolved_action
            unsupported = sorted(set(candidate.required_capabilities) - self.supported_capabilities)
            if unsupported:
                decisions[cid] = CandidateDecision(
                    candidate_id=cid, original_candidate=candidate, safe_action=safe_action,
                    protection_outcome=protected.outcome, protection_results=protected.results,
                    decision=DecisionReason.UNSUPPORTED_CAPABILITY,
                    explanation=f"Unsupported candidate capabilities: {', '.join(unsupported)}",
                )
                continue
            breakdown = self.scoring.score(candidate, safe_action, signals, all_candidates, existing_automatic_times_us)
            all_scores.append(breakdown)
            if candidate.origin != PlanOrigin.USER and breakdown.final_score < self.scoring.minimum_score:
                decisions[cid] = CandidateDecision(
                    candidate_id=cid, original_candidate=candidate, safe_action=safe_action,
                    protection_outcome=protected.outcome, protection_results=protected.results,
                    score=breakdown, decision=DecisionReason.BELOW_SCORE_THRESHOLD,
                    explanation=f"Score {breakdown.final_score:.3f} is below {self.scoring.minimum_score:.3f}.",
                )
                continue
            scored.append(ScoredCandidate(candidate=candidate, safe_action=safe_action,
                protection_outcome=protected.outcome, protection_results=protected.results, score=breakdown))

        conflict_survivors, conflict_records, conflict_rejected = self.conflicts.resolve(scored)
        for item in scored:
            cid = item.candidate.candidate_id
            if cid in conflict_rejected:
                decisions[cid] = CandidateDecision(
                    candidate_id=cid, original_candidate=item.candidate, safe_action=item.safe_action,
                    protection_outcome=item.protection_outcome, protection_results=item.protection_results,
                    score=item.score, decision=DecisionReason.CONFLICT_WITH_HIGHER_VALUE,
                    explanation="A higher-precedence conflicting candidate was selected.",
                )
        selected, budget_rejected, budget_usage = self.budgets.enforce(
            conflict_survivors, timeline.duration_us, signals, existing_automatic_times_us,
        )
        for item in conflict_survivors:
            cid = item.candidate.candidate_id
            if cid in budget_rejected:
                decisions[cid] = CandidateDecision(
                    candidate_id=cid, original_candidate=item.candidate, safe_action=item.safe_action,
                    protection_outcome=item.protection_outcome, protection_results=item.protection_results,
                    score=item.score, decision=budget_rejected[cid],
                    explanation=f"Rejected by {budget_rejected[cid].value} under {self.budgets.profile_id}.",
                )
        for item in selected:
            cid = item.candidate.candidate_id
            decisions[cid] = CandidateDecision(
                candidate_id=cid, original_candidate=item.candidate, safe_action=item.safe_action,
                protection_outcome=item.protection_outcome, protection_results=item.protection_results,
                score=item.score, decision=DecisionReason.ACCEPTED, explanation=item.score.explanation,
            )

        policy_versions = {
            "orchestrator": self.version, "story": self.story.registry.schema_version,
            "pacing": self.pacing.registry.schema_version, "protection": self.protection.registry.schema_version,
            "scoring": self.scoring.version, "conflicts": self.conflicts.version, "budgets": self.budgets.version,
        }
        ordered_decisions = [decisions[c.candidate_id] for c in all_candidates]
        plan_actions = self._plan_order(selected)
        identity = json.dumps({
            "project": project_id, "revision": expected_revision,
            "actions": [a.model_dump(mode="json") for a in plan_actions], "policies": policy_versions,
        }, sort_keys=True, separators=(",", ":"))
        edit_plan = EditPlan(
            plan_id="plan_self_edit_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16],
            project_id=project_id, expected_revision=expected_revision, actions=plan_actions,
            origin=PlanOrigin.RULE,
            required_capabilities=sorted({a.action_type.value for a in plan_actions}),
            summary=f"Self Edit selected {len(plan_actions)} of {len(all_candidates)} candidates.",
            evidence=[{"policy_versions": policy_versions},
                      {"candidate_decisions": [{"candidate_id": d.candidate_id, "decision": d.decision.value}
                                               for d in ordered_decisions]}],
            warnings=[d.explanation for d in ordered_decisions if d.decision != DecisionReason.ACCEPTED],
        )
        if timeline.model_dump() != timeline_before:
            raise RuntimeError("SelfEditOrchestrator mutated the canonical timeline")
        return SelfEditResult(
            project_id=project_id, project_revision=expected_revision, observations=observations,
            editorial_signals=signals, candidates=all_candidates,
            score_breakdowns=all_scores, conflict_records=conflict_records,
            budget_usage=budget_usage, candidate_decisions=ordered_decisions,
            edit_plan=edit_plan, warnings=edit_plan.warnings, policy_versions=policy_versions,
        )
