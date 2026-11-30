"""Contracts shared by Neptune's deterministic self-edit decision stages."""
from __future__ import annotations

import enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from core_contracts import EditorialSignal
from editing_core.actions import CandidateEditAction, EditAction, EditPlan
from .protection_rules import RuleOutcome, RuleResult


class ConflictKind(str, enum.Enum):
    HARD_CONFLICT = "HARD_CONFLICT"
    SOFT_CONFLICT = "SOFT_CONFLICT"
    COMPATIBLE = "COMPATIBLE"


class DecisionReason(str, enum.Enum):
    ACCEPTED = "ACCEPTED"
    PROTECTION_REJECTED = "PROTECTION_REJECTED"
    PROTECTION_ABSTAINED = "PROTECTION_ABSTAINED"
    BELOW_SCORE_THRESHOLD = "BELOW_SCORE_THRESHOLD"
    CONFLICT_WITH_HIGHER_VALUE = "CONFLICT_WITH_HIGHER_VALUE"
    REDUNDANT = "REDUNDANT"
    BUDGET_SOFT_LIMIT = "BUDGET_SOFT_LIMIT"
    BUDGET_HARD_LIMIT = "BUDGET_HARD_LIMIT"
    DENSITY_LIMIT = "DENSITY_LIMIT"
    UNSUPPORTED_CAPABILITY = "UNSUPPORTED_CAPABILITY"


class ScoreBreakdown(BaseModel):
    candidate_id: str
    policy_version: str
    final_score: float = Field(ge=0.0, le=1.0)
    positive: Dict[str, float]
    penalties: Dict[str, float]
    explanation: str


class ScoredCandidate(BaseModel):
    candidate: CandidateEditAction
    safe_action: EditAction
    protection_outcome: RuleOutcome
    protection_results: List[RuleResult]
    score: ScoreBreakdown


class ConflictRecord(BaseModel):
    left_candidate_id: str
    right_candidate_id: str
    kind: ConflictKind
    winner_candidate_id: Optional[str] = None
    loser_candidate_id: Optional[str] = None
    reason: str


class BudgetLimit(BaseModel):
    soft_allowed: int
    hard_allowed: int
    used_before: int
    used_after: int


class BudgetUsage(BaseModel):
    profile_id: str
    policy_version: str
    duration_us: int
    limits: Dict[str, BudgetLimit] = Field(default_factory=dict)


class CandidateDecision(BaseModel):
    candidate_id: str
    original_candidate: CandidateEditAction
    safe_action: Optional[EditAction] = None
    protection_outcome: Optional[RuleOutcome] = None
    protection_results: List[RuleResult] = Field(default_factory=list)
    score: Optional[ScoreBreakdown] = None
    decision: DecisionReason
    explanation: str


class SelfEditDecisionReport(BaseModel):
    candidate_decisions: List[CandidateDecision]
    conflict_records: List[ConflictRecord]
    budget_usage: BudgetUsage
    policy_versions: Dict[str, str]


class SelfEditResult(BaseModel):
    project_id: str
    project_revision: int
    observations: Dict[str, Any]
    editorial_signals: List[EditorialSignal]
    candidates: List[CandidateEditAction]
    score_breakdowns: List[ScoreBreakdown]
    conflict_records: List[ConflictRecord]
    budget_usage: BudgetUsage
    candidate_decisions: List[CandidateDecision]
    edit_plan: EditPlan
    warnings: List[str] = Field(default_factory=list)
    policy_versions: Dict[str, str]

    @property
    def decision_report(self) -> SelfEditDecisionReport:
        """Materialize the audit view without duplicating stored result data."""
        return SelfEditDecisionReport(
            candidate_decisions=self.candidate_decisions,
            conflict_records=self.conflict_records,
            budget_usage=self.budget_usage,
            policy_versions=self.policy_versions,
        )
