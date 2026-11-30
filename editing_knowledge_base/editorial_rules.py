"""Authoritative Editorial Rules Starter Pack for Neptune Edit Studio.

Defines 8 core short-form editing rules as pure proposal generators.
Each rule defines preconditions, hard constraints, tunable parameters with
explicit units, positive/negative synthetic fixtures, and failure behaviors
without directly mutating project JSON.
"""

from __future__ import annotations
import enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field

from core_contracts import (
    TimeDomain,
    RationalTime,
    TimeInterval,
    FeatureType,
    ActionType,
    ActionOrigin,
    EditAction,
    ObservationAvailability,
)


class OnUnavailableBehavior(str, enum.Enum):
    ABSTAIN = "abstain"               # Silently skip proposing when required signal is missing
    REQUEST_REVIEW = "request_review" # Generate a warning notice requiring editor intervention


class EditorialRuleDefinition(BaseModel):
    """Specification of an editorial rule."""
    rule_id: str
    version: str = "1.0.0"
    name: str
    purpose: str
    required_observations: List[FeatureType]
    on_observation_unavailable: OnUnavailableBehavior = OnUnavailableBehavior.ABSTAIN
    conditions: Dict[str, Any] = Field(
        description="Thresholds with explicit units: e.g. min_pause_duration_sec, max_rate_per_min"
    )
    proposed_action_type: ActionType
    hard_constraints: List[str]
    tunable_preferences: Dict[str, Any]
    explanation_template: str
    supported_dependencies: List[str]
    unsupported_dependencies: List[str] = Field(default_factory=list)
    positive_synthetic_fixture: Dict[str, Any]
    negative_synthetic_fixture: Dict[str, Any]


class RuleEvaluationContext(BaseModel):
    """Execution context provided to evaluate an editorial rule."""
    media_id: str
    target_interval: TimeInterval
    observations: Dict[FeatureType, Dict[str, Any]] = Field(default_factory=dict)
    observation_availabilities: Dict[FeatureType, ObservationAvailability] = Field(default_factory=dict)
    locked_intervals: List[TimeInterval] = Field(default_factory=list)
    active_effects_history: List[Dict[str, Any]] = Field(default_factory=list)
    style_settings: Dict[str, Any] = Field(default_factory=dict)


# ============================================================================
# THE 8 STARTER EDITORIAL RULES
# ============================================================================

STARTER_RULES: Dict[str, EditorialRuleDefinition] = {
    # Rule 1: Preserve Locked Edits
    "RULE_PRESERVE_LOCKED_EDITS": EditorialRuleDefinition(
        rule_id="RULE_PRESERVE_LOCKED_EDITS",
        name="Preserve Locked Edits",
        purpose="Ensures regions or clips manually locked by the editor are strictly guarded against automated cuts or overlays.",
        required_observations=[], # Operates on locked_intervals context
        on_observation_unavailable=OnUnavailableBehavior.ABSTAIN,
        conditions={"enforce_user_locks": True},
        proposed_action_type=ActionType.TRIM_CLIP,
        hard_constraints=["Never propose split, trim, delete, or overlay over a user-locked time range."],
        tunable_preferences={"allow_adjacent_cuts": True},
        explanation_template="Interval overlaps user-locked range [{locked_start:.2f}s, {locked_end:.2f}s]; edit prevented.",
        supported_dependencies=["locked_intervals"],
        positive_synthetic_fixture={"has_lock_overlap": True, "locked_range": [10.0, 15.0], "candidate_range": [12.0, 13.0]},
        negative_synthetic_fixture={"has_lock_overlap": False, "locked_range": [10.0, 15.0], "candidate_range": [16.0, 18.0]},
    ),

    # Rule 2: Propose Removal of Dead Air
    "RULE_PROPOSE_DEAD_AIR_REMOVAL": EditorialRuleDefinition(
        rule_id="RULE_PROPOSE_DEAD_AIR_REMOVAL",
        name="Propose Removal of Eligible Dead Air",
        purpose="Identifies unintended dead silence exceeding natural pause thresholds and proposes ripple deletion.",
        required_observations=[FeatureType.SILENCE_INTERVAL],
        on_observation_unavailable=OnUnavailableBehavior.ABSTAIN,
        conditions={
            "min_pause_duration_sec": 0.70, # Tunable starting threshold
            "keep_lead_buffer_sec": 0.08,    # Keep 80ms head
            "keep_tail_buffer_sec": 0.08,    # Keep 80ms tail
        },
        proposed_action_type=ActionType.RIPPLE_DELETE,
        hard_constraints=["Do not cut within 60ms of speech phonemes", "Never delete inside locked interval"],
        tunable_preferences={"min_pause_duration_sec": 0.70, "aggressiveness": "balanced"},
        explanation_template="Unintended dead air pause of {pause_duration:.2f}s exceeds threshold ({min_threshold:.2f}s).",
        supported_dependencies=["faster_whisper", "silence_detector"],
        positive_synthetic_fixture={"silence_duration_sec": 1.25, "is_deliberate_pause": False},
        negative_synthetic_fixture={"silence_duration_sec": 0.40, "is_deliberate_pause": False},
    ),

    # Rule 3: Prefer Phrase Boundary for Pacing Cut
    "RULE_PREFER_PHRASE_BOUNDARY_CUT": EditorialRuleDefinition(
        rule_id="RULE_PREFER_PHRASE_BOUNDARY_CUT",
        name="Prefer Phrase Boundary for Pacing Cut",
        purpose="Snaps pacing cuts to natural clause or sentence ends instead of cutting mid-word or mid-phrase.",
        required_observations=[FeatureType.TRANSCRIPT_WORD, FeatureType.SPEECH_INTERVAL],
        on_observation_unavailable=OnUnavailableBehavior.REQUEST_REVIEW,
        conditions={
            "min_cut_interval_sec": 3.0,
            "max_cut_interval_sec": 7.0,
            "snap_window_sec": 0.6,
        },
        proposed_action_type=ActionType.SPLIT_CLIP,
        hard_constraints=["Never place cut within word start and word end timestamps."],
        tunable_preferences={"preferred_cut_interval_sec": 4.5},
        explanation_template="Pacing cut placed at natural phrase boundary '{last_word}' at {timestamp:.2f}s.",
        supported_dependencies=["word_timestamps"],
        positive_synthetic_fixture={"word_boundary_distance_sec": 0.05, "is_mid_word": False, "word": "strategy."},
        negative_synthetic_fixture={"word_boundary_distance_sec": 0.0, "is_mid_word": True, "word": "contin-"},
    ),

    # Rule 4: Propose Restrained Punch-In at Emphasis Point
    "RULE_RESTRAINED_PUNCH_IN_EMPHASIS": EditorialRuleDefinition(
        rule_id="RULE_RESTRAINED_PUNCH_IN_EMPHASIS",
        name="Propose Restrained Punch-In at Eligible Emphasis Point",
        purpose="Adds subtle visual punch-in on high-impact words or vocal pitch inflection without disorienting the viewer.",
        required_observations=[FeatureType.EMPHASIS_POINT],
        on_observation_unavailable=OnUnavailableBehavior.ABSTAIN,
        conditions={
            "scale_multiplier": 1.12, # 12% punch-in
            "min_gap_between_punch_ins_sec": 6.0,
            "max_punch_ins_per_min": 5.0,
        },
        proposed_action_type=ActionType.APPLY_PUNCH_IN,
        hard_constraints=["Scale multiplier must be between 1.05 and 1.25", "Must respect minimum 6.0s spacing"],
        tunable_preferences={"scale_multiplier": 1.12, "center_crop": True},
        explanation_template="Punch-in (scale {scale:.2f}x) applied to emphasize '{emphasized_word}' at {timestamp:.2f}s.",
        supported_dependencies=["emphasis_detector"],
        positive_synthetic_fixture={"is_emphasis": True, "time_since_last_punch_in_sec": 9.0, "word": "crucial"},
        negative_synthetic_fixture={"is_emphasis": True, "time_since_last_punch_in_sec": 2.5, "word": "now"},
    ),

    # Rule 5: Propose B-Roll for Eligible Visual Concept
    "RULE_PROPOSE_CONCEPT_BROLL": EditorialRuleDefinition(
        rule_id="RULE_PROPOSE_CONCEPT_BROLL",
        name="Propose B-Roll for Eligible Visual Concept",
        purpose="Suggests contextual B-roll footage over concrete visual nouns/verbs with proper spacing.",
        required_observations=[FeatureType.TRANSCRIPT_WORD],
        on_observation_unavailable=OnUnavailableBehavior.ABSTAIN,
        conditions={
            "default_broll_duration_sec": 2.5,
            "min_gap_between_broll_sec": 5.0,
            "max_broll_density_per_min": 4.0,
        },
        proposed_action_type=ActionType.ADD_BROLL_OVERLAY,
        hard_constraints=["Overlay duration must not exceed available gap before next visual anchor"],
        tunable_preferences={"default_broll_duration_sec": 2.5},
        explanation_template="B-roll proposed for concept '{keyword}' from {start:.2f}s to {end:.2f}s.",
        supported_dependencies=["transcript_keywords", "broll_catalog"],
        positive_synthetic_fixture={"concept_keyword": "cryptocurrency", "recent_gap_sec": 7.0},
        negative_synthetic_fixture={"concept_keyword": "the", "recent_gap_sec": 2.0},
    ),

    # Rule 6: Avoid B-Roll Over Protected Visual Moment
    "RULE_PROTECT_VISUAL_MOMENT_FROM_BROLL": EditorialRuleDefinition(
        rule_id="RULE_PROTECT_VISUAL_MOMENT_FROM_BROLL",
        name="Avoid B-Roll Over Protected Visual Moment",
        purpose="Prevents B-roll cutaway overlays from occluding important on-camera expressions or gestures.",
        required_observations=[FeatureType.ONSCREEN_FACE],
        on_observation_unavailable=OnUnavailableBehavior.REQUEST_REVIEW,
        conditions={"face_confidence_threshold": 0.85, "protect_speaking_face": True},
        proposed_action_type=ActionType.REMOVE_BROLL_OVERLAY,
        hard_constraints=["Do not occlude primary speaking face during critical hook or punchline."],
        tunable_preferences={"strictness": "high"},
        explanation_template="B-roll rejected: primary speaker face detected at {timestamp:.2f}s with high prominence.",
        supported_dependencies=["face_detection"],
        positive_synthetic_fixture={"has_face_prominence": True, "face_coverage_ratio": 0.45},
        negative_synthetic_fixture={"has_face_prominence": False, "face_coverage_ratio": 0.05},
    ),

    # Rule 7: Enforce Caption Readability Constraints
    "RULE_ENFORCE_CAPTION_READABILITY": EditorialRuleDefinition(
        rule_id="RULE_ENFORCE_CAPTION_READABILITY",
        name="Enforce Caption Readability Constraints",
        purpose="Ensures subtitles stay within mobile title safe margins and meet human reading limits.",
        required_observations=[FeatureType.TRANSCRIPT_WORD],
        on_observation_unavailable=OnUnavailableBehavior.ABSTAIN,
        conditions={
            "max_words_per_subtitle": 7,
            "min_display_duration_sec": 0.80,
            "safe_margin_y_bottom_px": 280, # Keep above mobile platform UI
        },
        proposed_action_type=ActionType.SET_CAPTION_STYLE,
        hard_constraints=["Display time must be >= 0.5s", "Line count must not exceed 2"],
        tunable_preferences={"max_words_per_subtitle": 6},
        explanation_template="Adjusted caption phrase to {word_count} words (duration {duration:.2f}s) for mobile readability.",
        supported_dependencies=["subtitle_segmenter"],
        positive_synthetic_fixture={"word_count": 5, "duration_sec": 1.20, "overlaps_bottom_ui": False},
        negative_synthetic_fixture={"word_count": 14, "duration_sec": 0.35, "overlaps_bottom_ui": True},
    ),

    # Rule 8: Limit Repeated Effects Within Style Budget
    "RULE_EFFECT_BUDGET_PACING_LIMIT": EditorialRuleDefinition(
        rule_id="RULE_EFFECT_BUDGET_PACING_LIMIT",
        name="Limit Repeated Effects Within Style Budget",
        purpose="Throttles cumulative visual interventions (zooms, B-roll, popups) to prevent visual chaos.",
        required_observations=[], # Evaluates active_effects_history
        on_observation_unavailable=OnUnavailableBehavior.ABSTAIN,
        conditions={
            "max_combined_effects_per_minute": 8.0,
            "window_size_sec": 30.0,
        },
        proposed_action_type=ActionType.APPLY_PUNCH_IN,
        hard_constraints=["Do not exceed style effect budget ceiling."],
        tunable_preferences={"max_combined_effects_per_minute": 8.0},
        explanation_template="Effect rate ({current_rate:.1f}/min) exceeds budget ceiling ({budget:.1f}/min); effect suppressed.",
        supported_dependencies=["effects_tracker"],
        positive_synthetic_fixture={"effects_in_last_30s": 2, "budget_ok": True},
        negative_synthetic_fixture={"effects_in_last_30s": 6, "budget_ok": False},
    ),
}


# ============================================================================
# PURE PROPOSAL EVALUATOR
# ============================================================================

def evaluate_editorial_rule(
    rule_def: EditorialRuleDefinition,
    context: RuleEvaluationContext
) -> Optional[EditAction]:
    """Pure proposal evaluation function.
    
    Returns an EditAction proposal when positive conditions are met and negative guards pass.
    Returns None if conditions are not met, guards trigger, or required observations are missing.
    Never mutates state, files, or project JSON.
    """
    # 1. Check for missing required observations
    for req_feat in rule_def.required_observations:
        avail = context.observation_availabilities.get(req_feat, ObservationAvailability.NOT_ANALYZED)
        if avail != ObservationAvailability.AVAILABLE:
            # Observation is missing or failed: rule must abstain or request review, never fabricate!
            return None

    # 2. Hard Constraint Guard: Check user lock collisions
    for locked in context.locked_intervals:
        if context.target_interval.overlaps(locked):
            # Target overlaps a user locked interval; block mutation
            return None

    # 3. Rule-specific condition matching
    rule_id = rule_def.rule_id

    if rule_id == "RULE_PRESERVE_LOCKED_EDITS":
        # Guard rule: does not produce active edit proposals
        return None

    elif rule_id == "RULE_PROPOSE_DEAD_AIR_REMOVAL":
        silence_obs = context.observations.get(FeatureType.SILENCE_INTERVAL, {})
        dur = silence_obs.get("duration_sec", 0.0)
        is_deliberate = silence_obs.get("is_deliberate_pause", False)
        threshold = rule_def.conditions["min_pause_duration_sec"]
        if dur >= threshold and not is_deliberate:
            return EditAction(
                action_id=f"act_dead_air_{context.media_id[:6]}_{int(context.target_interval.start.to_seconds()*100)}",
                action_type=ActionType.RIPPLE_DELETE,
                target_ids=[context.media_id],
                time_domain=TimeDomain.SOURCE_MEDIA_TIME,
                time_interval=context.target_interval,
                parameters={
                    "trim_start_sec": context.target_interval.start.to_seconds() + rule_def.conditions["keep_lead_buffer_sec"],
                    "trim_end_sec": context.target_interval.end.to_seconds() - rule_def.conditions["keep_tail_buffer_sec"],
                    "measured_pause_sec": dur
                },
                origin=ActionOrigin.RULE
            )

    elif rule_id == "RULE_PREFER_PHRASE_BOUNDARY_CUT":
        words_obs = context.observations.get(FeatureType.TRANSCRIPT_WORD, {})
        is_mid_word = words_obs.get("is_mid_word", False)
        if not is_mid_word:
            return EditAction(
                action_id=f"act_pacing_cut_{int(context.target_interval.start.to_seconds()*100)}",
                action_type=ActionType.SPLIT_CLIP,
                target_ids=[context.media_id],
                time_domain=TimeDomain.OUTPUT_TIMELINE_TIME,
                time_interval=context.target_interval,
                parameters={"snap_to_word": words_obs.get("word", "")},
                origin=ActionOrigin.RULE
            )

    elif rule_id == "RULE_RESTRAINED_PUNCH_IN_EMPHASIS":
        emp_obs = context.observations.get(FeatureType.EMPHASIS_POINT, {})
        is_emphasis = emp_obs.get("is_emphasis", False)
        time_since_last = emp_obs.get("time_since_last_punch_in_sec", 999.0)
        min_gap = rule_def.conditions["min_gap_between_punch_ins_sec"]
        if is_emphasis and time_since_last >= min_gap:
            return EditAction(
                action_id=f"act_punch_in_{int(context.target_interval.start.to_seconds()*100)}",
                action_type=ActionType.APPLY_PUNCH_IN,
                target_ids=[context.media_id],
                time_domain=TimeDomain.OUTPUT_TIMELINE_TIME,
                time_interval=context.target_interval,
                parameters={
                    "scale": rule_def.conditions["scale_multiplier"],
                    "center_crop": True
                },
                origin=ActionOrigin.RULE
            )

    elif rule_id == "RULE_PROPOSE_CONCEPT_BROLL":
        word_obs = context.observations.get(FeatureType.TRANSCRIPT_WORD, {})
        kw = word_obs.get("concept_keyword")
        recent_gap = word_obs.get("recent_gap_sec", 999.0)
        min_gap = rule_def.conditions["min_gap_between_broll_sec"]
        if kw and kw != "the" and recent_gap >= min_gap:
            return EditAction(
                action_id=f"act_broll_{int(context.target_interval.start.to_seconds()*100)}",
                action_type=ActionType.ADD_BROLL_OVERLAY,
                target_ids=[context.media_id],
                time_domain=TimeDomain.OUTPUT_TIMELINE_TIME,
                time_interval=context.target_interval,
                parameters={
                    "keyword": kw,
                    "duration_sec": rule_def.conditions["default_broll_duration_sec"]
                },
                origin=ActionOrigin.RULE
            )

    elif rule_id == "RULE_EFFECT_BUDGET_PACING_LIMIT":
        recent_effects = len(context.active_effects_history)
        max_effects = rule_def.conditions["max_combined_effects_per_minute"] / 2.0 # 30s window
        if recent_effects < max_effects:
            return EditAction(
                action_id=f"act_budget_approved_{int(context.target_interval.start.to_seconds()*100)}",
                action_type=ActionType.APPLY_PUNCH_IN,
                target_ids=[context.media_id],
                time_domain=TimeDomain.OUTPUT_TIMELINE_TIME,
                time_interval=context.target_interval,
                parameters={"budget_status": "approved"},
                origin=ActionOrigin.RULE
            )

    return None
