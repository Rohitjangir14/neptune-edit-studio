"""Neptune's canonical, deterministic timeline editing core."""

from .actions import ActionInterval, ActionType, CandidateEditAction, EditAction, EditPlan, PlanOrigin
from .adapters import legacy_state_to_timeline, timeline_to_legacy_state
from .engine import EditEngine, PlanApplyError, PlanConflictError
from .models import CanonicalTimeline, TimelineItem, TimelineTrack
from .composition import CompositionState, CompositionLayer, CompositionEvaluator, CompositionRenderer

__all__ = [
    "ActionInterval", "ActionType", "CandidateEditAction", "EditAction", "EditPlan", "PlanOrigin",
    "CanonicalTimeline", "TimelineItem", "TimelineTrack",
    "EditEngine", "PlanApplyError", "PlanConflictError",
    "legacy_state_to_timeline", "timeline_to_legacy_state",
    "CompositionState", "CompositionLayer", "CompositionEvaluator", "CompositionRenderer",
]
