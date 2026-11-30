"""Restrained autonomous camera candidate generator v1.

This generator proposes keyframed candidates only. Final selection remains in
the existing Protection -> Scoring -> Conflicts -> Budgets backbone.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from core_contracts import ObservationState, SignalType
from editing_core.actions import ActionInterval, ActionType, CandidateEditAction


class CameraCandidateGenerator:
    def __init__(self, config_path: Optional[Path] = None):
        raw = json.loads((config_path or Path(__file__).with_name("camera_rules.json")).read_text(encoding="utf-8"))
        self.version = raw["generator_version"]
        self.rules = raw["rules"]
        self.last_audit: List[Dict[str, Any]] = []

    @staticmethod
    def _observation(context, name: str):
        value = context.observations.get(name)
        if value is None:
            return None, "NOT_ANALYZED", {}
        if isinstance(value, dict):
            state = value.get("state", "AVAILABLE")
            return value, str(getattr(state, "value", state)), value.get("data", value)
        state = getattr(getattr(value, "state", None), "value", getattr(value, "state", "AVAILABLE"))
        return value, str(state), getattr(value, "data", {})

    @staticmethod
    def _animation(name: str, start: int, end: int, peak: float, enter_us: int, exit_us: int,
                   base: float = 1.0):
        enter = min(end, start + enter_us)
        leave = max(enter, end - exit_us)
        frames = [
            {"timestamp_us": start, "value": base, "interpolation": "EASE_OUT"},
            {"timestamp_us": enter, "value": peak, "interpolation": "HOLD"},
            {"timestamp_us": leave, "value": peak, "interpolation": "EASE_IN_OUT"},
            {"timestamp_us": end, "value": base, "interpolation": "LINEAR"},
        ]
        # Extremely short signals can collapse enter/leave timestamps. Stable
        # last-write de-duplication keeps the proposal valid and deterministic.
        by_time = {frame["timestamp_us"]: frame for frame in frames}
        return {"property_name": name, "keyframes": [by_time[t] for t in sorted(by_time)]}

    def _candidate(self, *, target: str, signal, rule_id: str, intent: str,
                   animations: Dict[str, Any], requires_visual: bool,
                   preserves_important_visual: bool = False, extra_evidence: Optional[Dict[str, Any]] = None):
        cfg = self.rules[rule_id]
        evidence = [{"signal_id": signal.signal_id, "signal_type": signal.signal_type.value,
                     "signal_confidence": signal.confidence, "signal_importance": signal.importance}]
        if extra_evidence:
            evidence.append(extra_evidence)
        elif not requires_visual and cfg.get("centered_without_tracking"):
            evidence.append({"framing_mode": "conservative_centered", "configured": True})
        return CandidateEditAction(
            candidate_id=f"cand_{rule_id.replace('.', '_')}_{signal.start_us}_{signal.end_us}",
            source_rule=rule_id, action_type=ActionType.UPDATE_COMPOSITION_LAYER,
            target_ids=[target], interval=ActionInterval(start_us=signal.start_us, end_us=signal.end_us),
            parameters={
                "changes": {"animations": animations}, "camera_intent": intent,
                "requires_visual_analysis": requires_visual,
                "preserves_important_visual": preserves_important_visual,
            }, confidence=min(float(cfg["confidence"]), signal.confidence),
            estimated_editorial_benefit=float(cfg["benefit"]), evidence=evidence,
            explanation=f"{intent.replace('_', ' ').title()} for {signal.signal_type.value} from {signal.start_sec:.2f}s to {signal.end_sec:.2f}s.",
            required_capabilities=["advanced_composition", "keyframes"],
            provenance={"rule": rule_id, "version": self.version},
            metadata={"camera_intent": intent,
                      "story_relationship": (signal.signal_type.value if signal.signal_type not in
                                             (SignalType.STATIC_SECTION, SignalType.PACING_FAST,
                                              SignalType.PACING_NORMAL, SignalType.PACING_SLOW) else None),
                      "pacing_relationship": (signal.signal_type.value if signal.signal_type in
                                              (SignalType.STATIC_SECTION, SignalType.PACING_FAST,
                                               SignalType.PACING_NORMAL, SignalType.PACING_SLOW) else None),
                      "rule_priority": cfg["priority"], "timing_quality": 0.9},
        )

    def generate(self, context) -> List[CandidateEditAction]:
        self.last_audit = []
        try:
            video_item = context.timeline.track("video").items[0]
        except (KeyError, IndexError):
            self.last_audit.append({"status": "ABSTAIN", "reason": "no primary video layer"})
            return []
        target = video_item.item_id
        _, framing_state, framing_data = self._observation(context, "speaker_framing")
        results: List[CandidateEditAction] = []
        for signal in context.editorial_signals:
            if signal.end_us <= signal.start_us:
                continue
            if signal.signal_type in (SignalType.EMOTIONAL_MOMENT, SignalType.PACING_SLOW, SignalType.CTA, SignalType.ENDING):
                self.last_audit.append({"signal_id": signal.signal_id, "status": "ABSTAIN",
                                        "reason": f"camera v1 preserves {signal.signal_type.value} stability"})
                continue
            if signal.signal_type == SignalType.HOOK:
                rule_id, intent = "camera.subtle_hook_punch", "SUBTLE_PUNCH_IN"
                cfg = self.rules[rule_id]
                animations = {"scale_x": self._animation("scale_x", signal.start_us, signal.end_us, cfg["scale"], cfg["enter_us"], cfg["exit_us"]),
                              "scale_y": self._animation("scale_y", signal.start_us, signal.end_us, cfg["scale"], cfg["enter_us"], cfg["exit_us"])}
                results.append(self._candidate(target=target, signal=signal, rule_id=rule_id, intent=intent,
                                               animations=animations,
                                               requires_visual=not bool(cfg.get("centered_without_tracking"))))
            elif signal.signal_type == SignalType.KEY_STATEMENT:
                rule_id, intent = "camera.key_statement_emphasis", "KEY_STATEMENT_EMPHASIS"
                cfg = self.rules[rule_id]
                animations = {"scale_x": self._animation("scale_x", signal.start_us, signal.end_us, cfg["scale"], cfg["enter_us"], cfg["exit_us"]),
                              "scale_y": self._animation("scale_y", signal.start_us, signal.end_us, cfg["scale"], cfg["enter_us"], cfg["exit_us"])}
                results.append(self._candidate(target=target, signal=signal, rule_id=rule_id, intent=intent,
                                               animations=animations,
                                               requires_visual=not bool(cfg.get("centered_without_tracking"))))
            elif signal.signal_type == SignalType.STATIC_SECTION:
                rule_id, intent = "camera.static_section_movement", "STATIC_SECTION_MOVEMENT"
                cfg = self.rules[rule_id]
                if framing_state != ObservationState.AVAILABLE.value:
                    self.last_audit.append({"signal_id": signal.signal_id, "status": "ABSTAIN",
                                            "reason": f"speaker framing is {framing_state}"})
                    continue
                interval = next((item for item in framing_data.get("intervals", [])
                                 if int(item.get("start_us", 0)) < signal.end_us and int(item.get("end_us", 0)) > signal.start_us), None)
                if not interval or float(interval.get("confidence", 0)) < 0.65:
                    self.last_audit.append({"signal_id": signal.signal_id, "status": "ABSTAIN",
                                            "reason": "no sufficiently confident speaker framing interval"})
                    continue
                center_x = (float(interval["bounds"][0]) + float(interval["bounds"][2])) / 2
                direction = -1.0 if center_x > 0.5 else 1.0
                animations = {
                    "scale_x": self._animation("scale_x", signal.start_us, signal.end_us, cfg["scale"], cfg["enter_us"], cfg["exit_us"]),
                    "scale_y": self._animation("scale_y", signal.start_us, signal.end_us, cfg["scale"], cfg["enter_us"], cfg["exit_us"]),
                    "position_x": self._animation("position_x", signal.start_us, signal.end_us, direction*cfg["position_shift"], cfg["enter_us"], cfg["exit_us"], 0.0),
                }
                results.append(self._candidate(target=target, signal=signal, rule_id=rule_id, intent=intent,
                    animations=animations, requires_visual=True,
                    extra_evidence={"speaker_bounds": interval["bounds"], "framing_confidence": interval["confidence"]}))
            elif signal.signal_type == SignalType.SECTION_BOUNDARY:
                rule_id, intent = "camera.section_reset", "RETURN_TO_BASE"
                cfg = self.rules[rule_id]
                animations = {"scale_x": self._animation("scale_x", signal.start_us, signal.end_us, 1.0, cfg["enter_us"], cfg["exit_us"]),
                              "scale_y": self._animation("scale_y", signal.start_us, signal.end_us, 1.0, cfg["enter_us"], cfg["exit_us"])}
                results.append(self._candidate(target=target, signal=signal, rule_id=rule_id, intent=intent,
                                               animations=animations,
                                               requires_visual=not bool(cfg.get("centered_without_tracking"))))
        self.last_audit.extend({"candidate_id": item.candidate_id, "status": "PROPOSED"} for item in results)
        return results

    def register(self, orchestrator, name: str = "camera.v1") -> None:
        orchestrator.register_candidate_generator(name, self)
