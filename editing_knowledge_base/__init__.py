"""Aura Studio Reel Editing Knowledge Base & Planner.
Provides research-backed, contextual editing rules, style classifications,
conflict resolution, and dry-run editing plan generation.
"""

__version__ = "1.0.0"

# The self-edit protection layer extends the existing editorial-rule package.
from .protection_rules import (
    CandidateDecision, Observation, ObservationState, ProtectionPipeline,
    ProtectionReport, ProtectionRuleMetadata, ProtectionRuleRegistry,
    RuleOutcome, RuleResult, protection_rule_registry,
)

# The self-edit story intelligence layer extends the editorial-rule package.
from .story_rules import (
    EditorialSignal, SignalType, StoryObservation, StorySentence,
    StoryContext, StoryRuleMetadata, StoryRuleRegistry, StoryPipeline, StoryReport,
)

# The self-edit pacing intelligence layer extends the editorial-rule package.
from .pacing_rules import (
    PacingObservation, PacingContext, PacingReport,
    PacingRuleMetadata, PacingRuleRegistry, PacingPipeline,
)
from .global_scoring import GlobalScoringEngine
from .conflict_resolver import GlobalConflictResolver
from .editing_budgets import EditingBudgetEngine
from .decision_models import SelfEditDecisionReport, SelfEditResult
from .self_edit_orchestrator import (
    CandidateGenerationContext, CandidateGeneratorRegistry, SelfEditOrchestrator,
)
from .camera_generator import CameraCandidateGenerator

__all__ = [
    "CandidateDecision", "Observation", "ObservationState", "ProtectionPipeline",
    "ProtectionReport", "ProtectionRuleMetadata", "ProtectionRuleRegistry",
    "RuleOutcome", "RuleResult", "protection_rule_registry",
    "EditorialSignal", "SignalType", "StoryObservation", "StorySentence",
    "StoryContext", "StoryRuleMetadata", "StoryRuleRegistry", "StoryPipeline", "StoryReport",
    "PacingObservation", "PacingContext", "PacingReport",
    "PacingRuleMetadata", "PacingRuleRegistry", "PacingPipeline",
    "GlobalScoringEngine", "GlobalConflictResolver", "EditingBudgetEngine",
    "CandidateGenerationContext", "CandidateGeneratorRegistry", "SelfEditOrchestrator",
    "SelfEditDecisionReport", "SelfEditResult",
    "CameraCandidateGenerator",
]
