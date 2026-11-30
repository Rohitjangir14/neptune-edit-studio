"""Neptune Pacing Intelligence Layer — Pacing Signals & Candidate Cut Rules.

Defines the Pacing Intelligence pipeline and five pure pacing rules:
- pacing.remove_dead_air (Priority 700)
- pacing.tighten_hesitation (Priority 680)
- pacing.static_section (Priority 620)
- pacing.content_energy (Priority 640)
- pacing.cut_cooldown (Priority 780)

Invariants:
1. Pure Editorial Timing & Candidate Proposal: Produces EditorialSignal objects and
   proposal-only CandidateEditAction items. Never directly mutates project JSON,
   canonical timeline, history, overlays, captions, or audio clips.
2. Honest Observation Availability: Unknown data (NOT_ANALYZED, UNSUPPORTED, FAILED)
   never silently becomes FALSE or fabricates false signals/candidates.
3. Microsecond Canonical Timing: Uses integer-microsecond time domains across all
   signals, intervals, and candidates.
4. Protection Pipeline Boundary: All destructive edit candidates (REMOVE_RANGE) must pass
   through ProtectionPipeline before entering an EditPlan.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from core_contracts import EditorialSignal, ObservationState, SignalType
from editing_core.actions import ActionInterval, ActionType, CandidateEditAction, PlanOrigin
from editing_core.models import CanonicalTimeline


# ============================================================================
# 1. PACING OBSERVATIONS & CONTEXT
# ============================================================================

class PacingObservation(BaseModel):
    """Observation input payload for pacing intelligence."""
    observation_type: str
    state: ObservationState = ObservationState.AVAILABLE
    data: Dict[str, Any] = Field(default_factory=dict)
    evidence: List[Dict[str, Any]] = Field(default_factory=list)


class PacingContext(BaseModel):
    """Context container for evaluating pacing intelligence across a timeline."""
    timeline: Optional[CanonicalTimeline] = None
    story_signals: List[EditorialSignal] = Field(default_factory=list)
    observations: Dict[str, PacingObservation] = Field(default_factory=dict)
    duration_us: int = Field(default=60_000_000, ge=0)
    parameters: Dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_inputs(
        cls,
        *,
        timeline: Optional[CanonicalTimeline] = None,
        story_signals: Optional[List[EditorialSignal]] = None,
        observations: Optional[Dict[str, Any]] = None,
        duration_us: Optional[int] = None,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> PacingContext:
        """Helper to create context normalizing observation representations."""
        normalized_obs: Dict[str, PacingObservation] = {}
        if observations:
            for key, val in observations.items():
                if isinstance(val, PacingObservation):
                    normalized_obs[key] = val
                elif hasattr(val, "observation_type") and hasattr(val, "state") and hasattr(val, "data"):
                    # Adapts Observation from protection_rules or StoryObservation from story_rules
                    state_val = val.state if isinstance(val.state, ObservationState) else ObservationState(str(val.state.value if hasattr(val.state, "value") else val.state))
                    normalized_obs[key] = PacingObservation(
                        observation_type=val.observation_type,
                        state=state_val,
                        data=dict(val.data),
                        evidence=list(getattr(val, "evidence", [])),
                    )
                elif isinstance(val, dict):
                    state_str = str(val.get("state", "AVAILABLE"))
                    normalized_obs[key] = PacingObservation(
                        observation_type=val.get("observation_type", key),
                        state=ObservationState(state_str) if state_str in ObservationState.__members__ else ObservationState.AVAILABLE,
                        data=val.get("data", val),
                        evidence=val.get("evidence", []),
                    )
        dur = duration_us or (timeline.duration_us if timeline else 60_000_000)
        return cls(
            timeline=timeline,
            story_signals=story_signals or [],
            observations=normalized_obs,
            duration_us=dur,
            parameters=parameters or {},
        )


class PacingReport(BaseModel):
    """Output report containing generated signals, candidate actions, and cooldown decisions."""
    signals: List[EditorialSignal] = Field(default_factory=list)
    candidate_actions: List[CandidateEditAction] = Field(default_factory=list)
    cooldown_decisions: List[Dict[str, Any]] = Field(default_factory=list)
    rule_results: List[Dict[str, Any]] = Field(default_factory=list)


# ============================================================================
# 2. RULE REGISTRY
# ============================================================================

class PacingRuleMetadata(BaseModel):
    rule_id: str
    version: str
    category: str = "pacing"
    priority: int
    required_observations: List[str]
    optional_observations: List[str] = Field(default_factory=list)
    unknown_data_policy: str = "ABSTAIN"
    supported_signal_types: List[str] = Field(default_factory=list)
    supported_action_types: List[str] = Field(default_factory=list)
    story_signal_dependencies: List[str] = Field(default_factory=list)
    capability_requirements: List[str] = Field(default_factory=list)
    tunable_parameters: Dict[str, Any] = Field(default_factory=dict)
    explanation_template: str = ""


class PacingRuleRegistry:
    """Loads pacing rule metadata and parameters from JSON configuration."""
    def __init__(self, config_path: Optional[Path] = None):
        path = config_path or (Path(__file__).parent / "pacing_rules.json")
        data = json.loads(path.read_text(encoding="utf-8"))
        self.schema_version = data.get("schema_version", "1.0.0")
        self.rules: Dict[str, PacingRuleMetadata] = {
            r["rule_id"]: PacingRuleMetadata.model_validate(r) for r in data.get("rules", [])
        }

    def get(self, rule_id: str) -> Optional[PacingRuleMetadata]:
        return self.rules.get(rule_id)


# ============================================================================
# 3. PACING PIPELINE IMPLEMENTATION
# ============================================================================

class PacingPipeline:
    """Evaluates pacing intelligence rules and emits signals and candidate actions."""

    def __init__(self, registry: Optional[PacingRuleRegistry] = None):
        self.registry = registry or PacingRuleRegistry()

    def evaluate(self, context: PacingContext) -> PacingReport:
        """Executes the 5 pacing rules sequentially against the context."""
        signals: List[EditorialSignal] = []
        raw_candidates: List[CandidateEditAction] = []
        rule_results: List[Dict[str, Any]] = []

        # 1. PACE-01: Remove dead air
        res_dead_air = self.evaluate_remove_dead_air(context)
        signals.extend(res_dead_air["signals"])
        raw_candidates.extend(res_dead_air["candidates"])
        rule_results.append(res_dead_air["audit"])

        # 2. PACE-02: Tighten hesitation
        res_hesitation = self.evaluate_tighten_hesitation(context)
        signals.extend(res_hesitation["signals"])
        raw_candidates.extend(res_hesitation["candidates"])
        rule_results.append(res_hesitation["audit"])

        # 3. PACE-03: Static section
        res_static = self.evaluate_static_section(context)
        signals.extend(res_static["signals"])
        rule_results.append(res_static["audit"])

        # 4. PACE-04: Content energy
        res_energy = self.evaluate_content_energy(context)
        signals.extend(res_energy["signals"])
        rule_results.append(res_energy["audit"])

        # 5. PACE-05: cooldown remains an advisory compatibility signal.
        # Global EditingBudgetEngine is authoritative for final selection.
        res_cooldown = self.evaluate_cut_cooldown(raw_candidates, context)
        cooldown_decisions = res_cooldown["decisions"]
        res_cooldown["audit"]["authority"] = "ADVISORY_ONLY"
        rule_results.append(res_cooldown["audit"])

        return PacingReport(
            signals=signals,
            candidate_actions=raw_candidates,
            cooldown_decisions=cooldown_decisions,
            rule_results=rule_results,
        )

    # ------------------------------------------------------------------------
    # PACE-01: pacing.remove_dead_air (Priority 700)
    # ------------------------------------------------------------------------
    def evaluate_remove_dead_air(self, context: PacingContext) -> Dict[str, Any]:
        rule_id = "pacing.remove_dead_air"
        meta = self.registry.get(rule_id)
        params = meta.tunable_parameters if meta else {}

        obs = context.observations.get("pause_classification")
        words_obs = context.observations.get("transcript_words")

        # Invariant: If required analysis is unavailable or failed -> ABSTAIN
        if not obs or obs.state != ObservationState.AVAILABLE:
            return {
                "signals": [],
                "candidates": [],
                "audit": {
                    "rule_id": rule_id,
                    "status": "ABSTAIN",
                    "reason": "pause_classification observation unavailable or not analyzed",
                    "observation_state": obs.state.value if obs else "NOT_ANALYZED",
                    "signals_produced": 0,
                    "candidates_proposed": 0,
                    "intervals_evaluated": 0,
                },
            }

        # Check media has_audio if timeline is provided
        has_media_audio = True
        if context.timeline:
            try:
                v_clips = context.timeline.track("video").items
                if v_clips:
                    media_asset = context.timeline.media.get(v_clips[0].media_id)
                    if media_asset and media_asset.has_audio is False:
                        has_media_audio = False
            except Exception:
                pass

        if not has_media_audio:
            return {
                "signals": [],
                "candidates": [],
                "audit": {
                    "rule_id": rule_id,
                    "status": "ABSTAIN",
                    "reason": "Media has no audio stream; dead air removal abstains.",
                    "observation_state": "NO_AUDIO",
                    "signals_produced": 0,
                    "candidates_proposed": 0,
                    "intervals_evaluated": 0,
                },
            }

        # Invariant: Dead air is speech pause between dialogue.
        # If transcript_words is provided and empty, or explicitly unavailable -> ABSTAIN.
        if words_obs is not None:
            if words_obs.state != ObservationState.AVAILABLE:
                return {
                    "signals": [],
                    "candidates": [],
                    "audit": {
                        "rule_id": rule_id,
                        "status": "ABSTAIN",
                        "reason": f"transcript_words observation state is {words_obs.state.value}",
                        "observation_state": words_obs.state.value,
                        "signals_produced": 0,
                        "candidates_proposed": 0,
                        "intervals_evaluated": 0,
                    },
                }
            words_data = words_obs.data.get("words", [])
            if not words_data:
                return {
                    "signals": [],
                    "candidates": [],
                    "audit": {
                        "rule_id": rule_id,
                        "status": "ABSTAIN",
                        "reason": "Empty transcript words; dead air removal requires active speech baseline.",
                        "observation_state": words_obs.state.value,
                        "signals_produced": 0,
                        "candidates_proposed": 0,
                        "intervals_evaluated": 0,
                    },
                }

        intervals = obs.data.get("intervals", [])
        min_dead_air_us = int(params.get("minimum_dead_air_ms", 850) * 1000)
        pre_pad_us = int(params.get("pre_padding_ms", 80) * 1000)
        post_pad_us = int(params.get("post_padding_ms", 120) * 1000)
        min_cut_us = int(params.get("min_cut_duration_ms", 200) * 1000)

        signals: List[EditorialSignal] = []
        candidates: List[CandidateEditAction] = []
        evaluated_count = 0

        for interval in intervals:
            classification = str(interval.get("classification", "unknown"))
            start_us = int(interval.get("start_us", 0))
            end_us = int(interval.get("end_us", 0))
            dur_us = end_us - start_us

            # Silence alone is NOT sufficient. Must be explicitly eligible_dead_air.
            if classification != "eligible_dead_air":
                continue

            evaluated_count += 1
            if dur_us < min_dead_air_us:
                continue

            # Calculate padded cut interval
            cut_start_us = start_us + pre_pad_us
            cut_end_us = end_us - post_pad_us

            if cut_end_us - cut_start_us < min_cut_us:
                continue

            # 1. Emit DEAD_AIR EditorialSignal
            sig = EditorialSignal(
                signal_type=SignalType.DEAD_AIR,
                start_us=start_us,
                end_us=end_us,
                confidence=float(params.get("default_confidence", 0.90)),
                importance=0.85,
                source_rule=rule_id,
                evidence=[{
                    "type": "eligible_dead_air",
                    "classification": classification,
                    "raw_duration_sec": dur_us / 1_000_000.0,
                    "padded_cut_start_us": cut_start_us,
                    "padded_cut_end_us": cut_end_us,
                }],
                metadata={
                    "classification": classification,
                    "cut_start_us": cut_start_us,
                    "cut_end_us": cut_end_us,
                },
                provenance={"rule": rule_id, "version": meta.version if meta else "1.0.0"},
            )
            signals.append(sig)

            # 2. Propose REMOVE_RANGE CandidateEditAction
            cand = CandidateEditAction(
                candidate_id=f"cand_dead_air_{cut_start_us}_{cut_end_us}",
                source_rule=rule_id,
                action_type=ActionType.REMOVE_RANGE,
                interval=ActionInterval(start_us=cut_start_us, end_us=cut_end_us),
                parameters={"ripple": True, "removal_type": "dead_air"},
                confidence=float(params.get("default_confidence", 0.90)),
                estimated_editorial_benefit=float(params.get("default_editorial_benefit", 0.85)),
                evidence=[{
                    "pause_classification": classification,
                    "raw_interval": {"start_us": start_us, "end_us": end_us},
                    "padding": {"pre_padding_us": pre_pad_us, "post_padding_us": post_pad_us},
                }],
                explanation=(
                    f"Remove {(cut_end_us - cut_start_us)/1e6:.2f}s of confirmed eligible dead air "
                    f"from {cut_start_us/1e6:.2f}s to {cut_end_us/1e6:.2f}s."
                ),
                required_capabilities=["timeline_cut", "audio_ripple"],
                provenance={"rule": rule_id, "version": meta.version if meta else "1.0.0"},
            )
            candidates.append(cand)

        return {
            "signals": signals,
            "candidates": candidates,
            "audit": {
                "rule_id": rule_id,
                "status": "APPLIED" if candidates or signals else "NO_ELIGIBLE_DEAD_AIR",
                "intervals_evaluated": evaluated_count,
                "signals_produced": len(signals),
                "candidates_proposed": len(candidates),
            },
        }

    # ------------------------------------------------------------------------
    # PACE-02: pacing.tighten_hesitation (Priority 680)
    # ------------------------------------------------------------------------
    def evaluate_tighten_hesitation(self, context: PacingContext) -> Dict[str, Any]:
        rule_id = "pacing.tighten_hesitation"
        meta = self.registry.get(rule_id)
        params = meta.tunable_parameters if meta else {}

        obs = context.observations.get("hesitation_intervals")
        if not obs or obs.state != ObservationState.AVAILABLE:
            return {
                "signals": [],
                "candidates": [],
                "audit": {
                    "rule_id": rule_id,
                    "status": "ABSTAIN",
                    "reason": "hesitation_intervals observation unavailable or not analyzed",
                    "observation_state": obs.state.value if obs else "NOT_ANALYZED",
                },
            }

        items = obs.data.get("intervals", [])
        signals: List[EditorialSignal] = []
        candidates: List[CandidateEditAction] = []

        critical_story_types = {
            SignalType.KEY_STATEMENT,
            SignalType.EMOTIONAL_MOMENT,
            SignalType.HOOK,
            SignalType.CTA,
            SignalType.ENDING,
        }

        for item in items:
            token = str(item.get("token", "filler")).strip()
            start_us = int(item.get("start_us", 0))
            end_us = int(item.get("end_us", 0))
            is_safe = bool(item.get("is_safe_removal", False))
            rem_interval = item.get("removable_interval")

            # 1. Emit HESITATION EditorialSignal
            sig = EditorialSignal(
                signal_type=SignalType.HESITATION,
                start_us=start_us,
                end_us=end_us,
                confidence=float(params.get("default_confidence", 0.82)),
                importance=0.75,
                source_rule=rule_id,
                evidence=[{"token": token, "is_safe_removal": is_safe, "raw": item}],
                metadata={"token": token, "has_safe_interval": is_safe and rem_interval is not None},
                provenance={"rule": rule_id, "version": meta.version if meta else "1.0.0"},
            )
            signals.append(sig)

            # 2. Check if a safe removable interval is explicit
            if not is_safe or not rem_interval:
                # Do NOT fabricate interval; signal only
                continue

            rem_start_us = int(rem_interval.get("start_us", start_us))
            rem_end_us = int(rem_interval.get("end_us", end_us))
            if rem_end_us <= rem_start_us:
                continue

            # 3. Check overlap with Story signals
            story_overlaps = [
                s for s in context.story_signals
                if s.signal_type in critical_story_types and s.start_us < rem_end_us and s.end_us > rem_start_us
            ]

            # Invariant: If overlapping KEY_STATEMENT or reflective EMOTIONAL_MOMENT, abstain from cut
            key_overlaps = [s for s in story_overlaps if s.signal_type == SignalType.KEY_STATEMENT]
            if key_overlaps:
                # Conservative defense: do not destructively cut hesitation in core takeaway
                continue

            # If overlapping EMOTIONAL_MOMENT, require elevated confidence
            emotion_overlaps = [s for s in story_overlaps if s.signal_type == SignalType.EMOTIONAL_MOMENT]
            if emotion_overlaps and float(params.get("default_confidence", 0.82)) < 0.95:
                continue

            # Safe candidate creation
            cand = CandidateEditAction(
                candidate_id=f"cand_hesitation_{rem_start_us}_{rem_end_us}",
                source_rule=rule_id,
                action_type=ActionType.REMOVE_RANGE,
                interval=ActionInterval(start_us=rem_start_us, end_us=rem_end_us),
                parameters={"ripple": True, "removal_type": "hesitation", "token": token},
                confidence=float(params.get("default_confidence", 0.82)),
                estimated_editorial_benefit=float(params.get("default_editorial_benefit", 0.75)),
                evidence=[{"token": token, "removable_interval": rem_interval}],
                explanation=f"Tighten expendable hesitation '{token}' at {rem_start_us/1e6:.2f}s-{rem_end_us/1e6:.2f}s.",
                required_capabilities=["timeline_cut", "audio_ripple"],
                provenance={"rule": rule_id, "version": meta.version if meta else "1.0.0"},
            )
            candidates.append(cand)

        return {
            "signals": signals,
            "candidates": candidates,
            "audit": {
                "rule_id": rule_id,
                "status": "APPLIED",
                "signals_produced": len(signals),
                "candidates_proposed": len(candidates),
            },
        }

    # ------------------------------------------------------------------------
    # PACE-03: pacing.static_section (Priority 620)
    # ------------------------------------------------------------------------
    def evaluate_static_section(self, context: PacingContext) -> Dict[str, Any]:
        rule_id = "pacing.static_section"
        meta = self.registry.get(rule_id)
        params = meta.tunable_parameters if meta else {}

        obs = context.observations.get("visual_stability")

        # Invariant: If visual analysis is NOT_ANALYZED / unavailable -> ABSTAIN.
        if not obs or obs.state != ObservationState.AVAILABLE:
            return {
                "signals": [],
                "audit": {
                    "rule_id": rule_id,
                    "status": "ABSTAIN",
                    "reason": "visual_stability observation unavailable or not analyzed",
                    "observation_state": obs.state.value if obs else "NOT_ANALYZED",
                },
            }

        intervals = obs.data.get("intervals") or obs.data.get("static_sections") or []
        threshold_us = int(params.get("static_duration_threshold_ms", 4000) * 1000)
        signals: List[EditorialSignal] = []

        for interval in intervals:
            start_us = int(interval.get("start_us") if interval.get("start_us") is not None else float(interval.get("start_sec", 0.0)) * 1_000_000)
            end_us = int(interval.get("end_us") if interval.get("end_us") is not None else float(interval.get("end_sec", 0.0)) * 1_000_000)
            dur_us = end_us - start_us
            if dur_us < threshold_us:
                continue

            conf = float(interval.get("confidence", params.get("min_confidence", 0.70)))
            sig = EditorialSignal(
                signal_type=SignalType.STATIC_SECTION,
                start_us=start_us,
                end_us=end_us,
                confidence=conf,
                importance=float(params.get("default_importance", 0.80)),
                source_rule=rule_id,
                evidence=[{
                    "type": "visual_framing_stability",
                    "duration_sec": dur_us / 1_000_000.0,
                    "framing_stability": interval.get("framing_stability", 1.0),
                    "reason": interval.get("reason", "continuous_single_framing"),
                }],
                metadata={
                    "static_duration_us": dur_us,
                    "framing_stability": interval.get("framing_stability", 1.0),
                    "framing_type": interval.get("framing_type", "talking_head"),
                },
                provenance={"rule": rule_id, "version": meta.version if meta else "1.0.0"},
            )
            signals.append(sig)

        return {
            "signals": signals,
            "audit": {
                "rule_id": rule_id,
                "status": "APPLIED" if signals else "NO_STATIC_SECTION",
                "signals_produced": len(signals),
            },
        }

    # ------------------------------------------------------------------------
    # PACE-04: pacing.content_energy (Priority 640)
    # ------------------------------------------------------------------------
    def evaluate_content_energy(self, context: PacingContext) -> Dict[str, Any]:
        rule_id = "pacing.content_energy"
        meta = self.registry.get(rule_id)
        params = meta.tunable_parameters if meta else {}

        speech_obs = context.observations.get("speech_rate")
        audio_obs = context.observations.get("audio_energy")

        # Invariant: If primary required observations are unavailable -> ABSTAIN
        if not speech_obs and not audio_obs:
            return {
                "signals": [],
                "audit": {
                    "rule_id": rule_id,
                    "status": "ABSTAIN",
                    "reason": "speech_rate and audio_energy observations unavailable",
                },
            }

        speech_state = speech_obs.state if speech_obs else ObservationState.NOT_ANALYZED
        audio_state = audio_obs.state if audio_obs else ObservationState.NOT_ANALYZED

        words_obs = context.observations.get("transcript_words")
        words_data = words_obs.data.get("words", []) if (words_obs and words_obs.state == ObservationState.AVAILABLE) else []
        if speech_obs and speech_state == ObservationState.AVAILABLE:
            raw_wpm = float(speech_obs.data.get("wpm", 0.0))
            if raw_wpm <= 0.0 or (words_obs and words_obs.state == ObservationState.AVAILABLE and not words_data):
                return {
                    "signals": [],
                    "audit": {
                        "rule_id": rule_id,
                        "status": "ABSTAIN",
                        "reason": "speech_rate has 0 wpm or transcript is empty (no active dialogue)",
                    },
                }

        wpm = float(speech_obs.data.get("wpm", 140.0)) if speech_obs and speech_state == ObservationState.AVAILABLE else 140.0
        energy = float(audio_obs.data.get("energy", 0.50)) if audio_obs and audio_state == ObservationState.AVAILABLE else 0.50
        conflict = bool(speech_obs.data.get("conflict", False)) if speech_obs else False
        if audio_obs and audio_obs.data.get("conflict"):
            conflict = True

        # Check story signals
        has_hook = any(s.signal_type == SignalType.HOOK for s in context.story_signals)
        emotional_signals = [s for s in context.story_signals if s.signal_type == SignalType.EMOTIONAL_MOMENT]

        fast_wpm = float(params.get("fast_wpm_threshold", 170))
        slow_wpm = float(params.get("slow_wpm_threshold", 120))
        high_energy = float(params.get("high_energy_threshold", 0.75))
        low_energy = float(params.get("low_energy_threshold", 0.30))

        # Check for conflicting or uncertain evidence (Requirement M)
        if conflict or (wpm > fast_wpm and energy < low_energy) or (wpm < slow_wpm and energy > high_energy):
            # Invariant: Lower confidence, NORMAL or ABSTAIN rather than fabricated certainty
            sig = EditorialSignal(
                signal_type=SignalType.PACING_NORMAL,
                start_us=0,
                end_us=context.duration_us,
                confidence=0.45,
                importance=0.50,
                source_rule=rule_id,
                evidence=[{"conflict": True, "wpm": wpm, "energy": energy, "reason": "conflicting_energy_indicators"}],
                metadata={"pacing_character": "NORMAL", "confidence_level": "uncertain"},
                provenance={"rule": rule_id, "version": meta.version if meta else "1.0.0"},
            )
            return {
                "signals": [sig],
                "audit": {"rule_id": rule_id, "status": "UNCERTAIN_CONFLICT", "confidence": 0.45},
            }

        # Determine pacing character
        chosen_type: SignalType = SignalType.PACING_NORMAL
        confidence = 0.85
        evidence: List[Dict[str, Any]] = []

        # Hook + high energy -> PACING_FAST
        if has_hook and (wpm >= fast_wpm or energy >= high_energy):
            chosen_type = SignalType.PACING_FAST
            confidence = 0.90
            evidence.append({"factor": "hook_plus_high_energy", "wpm": wpm, "energy": energy})
        # Reflective emotion -> PACING_SLOW
        elif emotional_signals:
            emo_meta = emotional_signals[0].metadata
            emotion_label = str(emo_meta.get("emotion", "")).lower()
            if emotion_label in ("reflective", "sad", "serious", "vulnerable"):
                chosen_type = SignalType.PACING_SLOW
                confidence = 0.88
                evidence.append({"factor": "reflective_emotion", "emotion": emotion_label, "wpm": wpm})
            elif emotion_label in ("excited", "shock", "enthusiastic", "energetic"):
                chosen_type = SignalType.PACING_FAST
                confidence = 0.88
                evidence.append({"factor": "excited_emotion", "emotion": emotion_label, "wpm": wpm})
            else:
                chosen_type = SignalType.PACING_NORMAL
                confidence = 0.75
                evidence.append({"factor": "neutral_emotion", "wpm": wpm})
        elif wpm >= fast_wpm and energy >= 0.60:
            chosen_type = SignalType.PACING_FAST
            confidence = 0.85
            evidence.append({"factor": "high_wpm", "wpm": wpm, "energy": energy})
        elif wpm <= slow_wpm and energy <= 0.40:
            chosen_type = SignalType.PACING_SLOW
            confidence = 0.85
            evidence.append({"factor": "low_wpm", "wpm": wpm, "energy": energy})
        else:
            chosen_type = SignalType.PACING_NORMAL
            confidence = 0.80
            evidence.append({"factor": "steady_delivery", "wpm": wpm, "energy": energy})

        sig = EditorialSignal(
            signal_type=chosen_type,
            start_us=0,
            end_us=context.duration_us,
            confidence=confidence,
            importance=0.75,
            source_rule=rule_id,
            evidence=evidence,
            metadata={"wpm": wpm, "energy": energy, "pacing_character": chosen_type.value},
            provenance={"rule": rule_id, "version": meta.version if meta else "1.0.0"},
        )
        return {
            "signals": [sig],
            "audit": {"rule_id": rule_id, "status": "APPLIED", "chosen_pacing": chosen_type.value, "confidence": confidence},
        }

    # ------------------------------------------------------------------------
    # PACE-05: pacing.cut_cooldown (Priority 780)
    # ------------------------------------------------------------------------
    def evaluate_cut_cooldown(
        self,
        candidates: List[CandidateEditAction],
        context: PacingContext,
    ) -> Dict[str, Any]:
        rule_id = "pacing.cut_cooldown"
        meta = self.registry.get(rule_id)
        params = meta.tunable_parameters if meta else {}

        if not candidates:
            return {
                "surviving_candidates": [],
                "decisions": [],
                "audit": {"rule_id": rule_id, "status": "NO_CANDIDATES", "candidate_count": 0},
            }

        min_cut_spacing_us = int(params.get("min_cut_spacing_ms", 1000) * 1000)
        window_duration_us = int(params.get("window_duration_ms", 3000) * 1000)
        max_cuts_in_window = int(params.get("max_cuts_in_window", 2))

        # Sort candidates chronologically by start_us
        def candidate_time(c: CandidateEditAction) -> int:
            if c.interval:
                return c.interval.start_us
            if c.time_us is not None:
                return c.time_us
            return 0

        sorted_cands = sorted(candidates, key=candidate_time)

        surviving: List[CandidateEditAction] = []
        decisions: List[Dict[str, Any]] = []

        for cand in sorted_cands:
            t = candidate_time(cand)
            conflict_found = False
            rejection_reason = ""

            # 1. Check minimum spacing from immediately preceding surviving cut
            if surviving:
                prev = surviving[-1]
                prev_t = candidate_time(prev)
                spacing = t - prev_t
                if spacing < min_cut_spacing_us:
                    conflict_found = True
                    # Local deterministic precedence:
                    # If this candidate has higher benefit/confidence, it may replace the previous one,
                    # otherwise this candidate is rejected.
                    if (cand.estimated_editorial_benefit > prev.estimated_editorial_benefit or
                        (cand.estimated_editorial_benefit == prev.estimated_editorial_benefit and cand.confidence > prev.confidence)):
                        # Replace previous candidate with this superior one
                        replaced = surviving.pop()
                        decisions.append({
                            "candidate_id": replaced.candidate_id,
                            "action": "COOLDOWN_REJECT",
                            "reason": f"Superseded by higher-benefit candidate {cand.candidate_id} within minimum spacing ({min_cut_spacing_us/1e6:.1f}s)",
                            "time_us": candidate_time(replaced),
                        })
                        surviving.append(cand)
                        decisions.append({
                            "candidate_id": cand.candidate_id,
                            "action": "COOLDOWN_ACCEPT",
                            "reason": f"Accepted over {replaced.candidate_id} based on higher editorial benefit",
                            "time_us": t,
                        })
                        continue
                    else:
                        rejection_reason = (
                            f"Violates minimum cut spacing ({min_cut_spacing_us/1e6:.1f}s) "
                            f"relative to surviving candidate {prev.candidate_id} (spacing: {spacing/1e6:.2f}s)"
                        )

            # 2. Check rolling window density (max cuts inside window_duration_us)
            if not conflict_found:
                recent = [c for c in surviving if (t - candidate_time(c)) < window_duration_us]
                if len(recent) >= max_cuts_in_window:
                    conflict_found = True
                    rejection_reason = (
                        f"Exceeds max cuts density ({max_cuts_in_window} cuts in {window_duration_us/1e6:.1f}s window)"
                    )

            if conflict_found:
                decisions.append({
                    "candidate_id": cand.candidate_id,
                    "action": "COOLDOWN_REJECT",
                    "reason": rejection_reason,
                    "time_us": t,
                })
            else:
                surviving.append(cand)
                decisions.append({
                    "candidate_id": cand.candidate_id,
                    "action": "COOLDOWN_ACCEPT",
                    "reason": "Spacing and cut density verified",
                    "time_us": t,
                })

        return {
            "surviving_candidates": surviving,
            "decisions": decisions,
            "audit": {
                "rule_id": rule_id,
                "status": "APPLIED",
                "original_count": len(candidates),
                "surviving_count": len(surviving),
                "rejected_count": len(candidates) - len(surviving),
            },
        }
