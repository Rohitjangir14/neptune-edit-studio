"""Neptune Multi-Source Selects Engine V1.

Autonomous multi-source media analysis, candidate generation, explainable scoring,
budget/diversity selection, and canonical EditPlan compilation.
"""

from .analyzer import MomentAnalyzer
from .budget import SelectBudgetSelector
from .duplicates import DuplicateDetector
from .filter import BadFootageFilter
from .models import (
    DuplicateGroup,
    OrderedSelectSequence,
    QualitySignals,
    RejectionCode,
    SelectScoreBreakdown,
    SelectStatus,
    SelectsBudget,
    SelectsReport,
    SourceMoment,
)
from .orderer import SelectOrderer
from .plan_builder import SelectsPlanBuilder
from .segmenter import SourceSegmenter
from .session import MultiSourceSelectsSession, register_media_path

__all__ = [
    "BadFootageFilter",
    "DuplicateDetector",
    "DuplicateGroup",
    "MomentAnalyzer",
    "MultiSourceSelectsSession",
    "OrderedSelectSequence",
    "QualitySignals",
    "RejectionCode",
    "SelectBudgetSelector",
    "SelectOrderer",
    "SelectScoreBreakdown",
    "SelectStatus",
    "SelectsBudget",
    "SelectsPlanBuilder",
    "SelectsReport",
    "SourceMoment",
    "SourceSegmenter",
    "register_media_path",
]
