"""General soft/hard editing budgets with short-form minimum allowances."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from core_contracts import EditorialSignal, SignalType
from editing_core.actions import ActionType, PlanOrigin
from .conflict_resolver import GlobalConflictResolver, action_span
from .decision_models import BudgetLimit, BudgetUsage, DecisionReason, ScoredCandidate


class EditingBudgetEngine:
    def __init__(self, config_path: Optional[Path] = None, profile_id: Optional[str] = None):
        raw = json.loads((config_path or Path(__file__).with_name("self_edit_policy.json")).read_text(encoding="utf-8"))
        config = raw["budgets"]
        self.version = config["version"]
        self.profile_id = profile_id or config["default_profile"]
        self.profile = config["profiles"][self.profile_id]
        self.soft_override_score = float(raw["scoring"]["soft_limit_override_score"])

    @staticmethod
    def category(candidate: ScoredCandidate) -> str:
        return GlobalConflictResolver.family(candidate.safe_action)

    @staticmethod
    def _allowance(config: Dict, duration_us: int, kind: str) -> int:
        per_minute = float(config[f"{kind}_per_minute"])
        minimum = int(config[f"minimum_{kind}"])
        return max(minimum, int(math.floor(per_minute * duration_us / 60_000_000)))

    def enforce(self, candidates: List[ScoredCandidate], duration_us: int,
                signals: Iterable[EditorialSignal],
                existing_automatic_times_us: Optional[List[int]] = None) -> tuple[List[ScoredCandidate], Dict[str, DecisionReason], BudgetUsage]:
        ordered = sorted(candidates, key=GlobalConflictResolver.precedence)
        selected: List[ScoredCandidate] = []
        rejected: Dict[str, DecisionReason] = {}
        existing_cut_times = sorted(existing_automatic_times_us or [])
        counts = {key: 0 for key in self.profile}
        counts["cuts"] = len(existing_cut_times)
        counts["global"] = len(existing_cut_times)
        initial = dict(counts)
        signal_list = list(signals)
        for candidate in ordered:
            cid = candidate.candidate.candidate_id
            if candidate.safe_action.origin == PlanOrigin.USER:
                selected.append(candidate)
                continue
            category = self.category(candidate)
            cfg = self.profile.get(category, self.profile["global"])
            global_cfg = self.profile["global"]
            hard_category = self._allowance(cfg, duration_us, "hard")
            hard_global = self._allowance(global_cfg, duration_us, "hard")
            if counts.get(category, 0) >= hard_category or counts["global"] >= hard_global:
                rejected[cid] = DecisionReason.BUDGET_HARD_LIMIT
                continue
            if category == "cuts":
                span = action_span(candidate.safe_action)
                start = span[0] if span else 0
                min_spacing = int(cfg["minimum_spacing_us"])
                prior_cuts = [x for x in selected if self.category(x) == "cuts" and x.safe_action.origin != PlanOrigin.USER]
                prior_times = [*existing_cut_times, *((action_span(x.safe_action) or (0, 0))[0] for x in prior_cuts)]
                if any(abs(t - start) < min_spacing for t in prior_times):
                    rejected[cid] = DecisionReason.DENSITY_LIMIT
                    continue
                window_us = int(cfg["rolling_window_us"])
                fast = any(s.signal_type == SignalType.PACING_FAST and s.start_us <= start <= s.end_us for s in signal_list)
                window_max = int(cfg["max_in_window"]) + (int(cfg.get("fast_pacing_window_bonus", 0)) if fast else 0)
                in_window_count = sum(1 for t in prior_times if abs(t - start) < window_us)
                if in_window_count >= window_max:
                    rejected[cid] = DecisionReason.DENSITY_LIMIT
                    continue
            if category == "camera":
                span = action_span(candidate.safe_action)
                start = span[0] if span else 0
                prior_camera = [x for x in selected if self.category(x) == "camera" and x.safe_action.origin != PlanOrigin.USER]
                prior_times = [(action_span(x.safe_action) or (0, 0))[0] for x in prior_camera]
                if any(abs(t-start) < int(cfg["minimum_spacing_us"]) for t in prior_times):
                    rejected[cid] = DecisionReason.DENSITY_LIMIT
                    continue
                if sum(1 for t in prior_times if abs(t-start) < int(cfg["rolling_window_us"])) >= int(cfg["max_in_window"]):
                    rejected[cid] = DecisionReason.DENSITY_LIMIT
                    continue
            soft_category = self._allowance(cfg, duration_us, "soft")
            soft_global = self._allowance(global_cfg, duration_us, "soft")
            at_soft = counts.get(category, 0) >= soft_category or counts["global"] >= soft_global
            if at_soft and candidate.score.final_score < self.soft_override_score:
                rejected[cid] = DecisionReason.BUDGET_SOFT_LIMIT
                continue
            selected.append(candidate)
            counts[category] = counts.get(category, 0) + 1
            counts["global"] += 1
        limits = {}
        for category, cfg in self.profile.items():
            limits[category] = BudgetLimit(
                soft_allowed=self._allowance(cfg, duration_us, "soft"),
                hard_allowed=self._allowance(cfg, duration_us, "hard"),
                used_before=initial.get(category, 0), used_after=counts.get(category, 0),
            )
        usage = BudgetUsage(profile_id=self.profile_id, policy_version=self.version,
                            duration_us=duration_us, limits=limits)
        return selected, rejected, usage
