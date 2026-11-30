"""Selects budget and diversity manager for Neptune Multi-Source Selects Engine V1.

Selects moments to achieve a target reel duration budget (e.g. 30s) while encouraging
source media diversity and avoiding duplicate takes.
"""
from __future__ import annotations

from typing import Dict, List, Set, Tuple

from .models import SelectsBudget, SelectStatus, SourceMoment


class SelectBudgetSelector:
    """Selects high-scoring candidate moments within a target duration and diversity budget."""

    def __init__(self, budget: Optional[SelectsBudget] = None):
        self.budget = budget or SelectsBudget()

    def select(
        self,
        candidate_moments: List[SourceMoment],
    ) -> Tuple[List[SourceMoment], Dict[str, int], List[str]]:
        """Selects a subset of candidate moments satisfying budget and diversity constraints.
        
        Returns:
            (accepted_selects, source_coverage, warnings)
        """
        warnings: List[str] = []
        target_us = self.budget.target_duration_us

        # Filter to candidate moments (exclude already rejected)
        eligible = [m for m in candidate_moments if m.status != SelectStatus.REJECTED]
        if not eligible:
            warnings.append("No eligible candidate moments available to fulfill budget.")
            return [], {}, warnings

        total_available_us = sum(m.duration_us for m in eligible)
        if total_available_us < target_us:
            warnings.append(
                f"Total available footage ({total_available_us / 1e6:.1f}s) is less than target budget ({target_us / 1e6:.1f}s)."
            )

        # Greedy selection with dynamic source-diversity and duplicate-suppression penalties
        selected: List[SourceMoment] = []
        selected_ids: Set[str] = set()
        chosen_dup_groups: Set[str] = set()
        source_counts: Dict[str, int] = {}
        source_coverage: Dict[str, int] = {}
        current_duration_us = 0

        # Run selection rounds
        while current_duration_us < target_us:
            remaining_budget_us = target_us - current_duration_us
            best_candidate = None
            best_effective_score = -999.0

            for m in eligible:
                if m.moment_id in selected_ids:
                    continue

                # Duplicate penalty if another moment from this duplicate group is already chosen
                dup_penalty = 0.0
                if m.duplicate_group_id and m.duplicate_group_id in chosen_dup_groups:
                    dup_penalty = 0.30

                # Diversity penalty: penalize repeated use of the same source video
                times_source_used = source_counts.get(m.media_id, 0)
                div_penalty = times_source_used * self.budget.source_diversity_preference

                # Duration fit factor: prefer moments that fit nicely within remaining budget
                overflow = max(0, (current_duration_us + m.duration_us) - (target_us + 1_000_000))
                fit_penalty = 0.25 if overflow > 0 else 0.0

                effective_score = m.final_score - dup_penalty - div_penalty - fit_penalty

                if effective_score > best_effective_score:
                    best_effective_score = effective_score
                    best_candidate = m

            if not best_candidate or best_effective_score < -10.0:
                # No more candidates
                break

            # If adding this candidate would massively overshoot target (> 4.0s overshoot)
            if current_duration_us > 0 and (current_duration_us + best_candidate.duration_us) > (target_us + 3_000_000):
                # Check if there is a shorter candidate that fits better
                shorter = [
                    m for m in eligible
                    if m.moment_id not in selected_ids and m.duration_us <= remaining_budget_us + 1_000_000
                ]
                if shorter:
                    shorter.sort(key=lambda x: x.final_score, reverse=True)
                    best_candidate = shorter[0]
                else:
                    # Target sufficiently met
                    break

            # Accept candidate
            best_candidate.status = SelectStatus.ACCEPTED
            selected.append(best_candidate)
            selected_ids.add(best_candidate.moment_id)

            if best_candidate.duplicate_group_id:
                chosen_dup_groups.add(best_candidate.duplicate_group_id)

            source_counts[best_candidate.media_id] = source_counts.get(best_candidate.media_id, 0) + 1
            source_coverage[best_candidate.media_id] = (
                source_coverage.get(best_candidate.media_id, 0) + best_candidate.duration_us
            )
            current_duration_us += best_candidate.duration_us

        return selected, source_coverage, warnings
