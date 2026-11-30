"""Rule Evaluator for Short-Form Reel Editing.
Iterates over timeline windows and matches rules against positive conditions
and negative guards.
"""

import os
import json
import re

class RuleEvaluator:
    def __init__(self, rules_path=None):
        if rules_path is None:
            base_dir = os.path.dirname(os.path.abspath(__file__))
            rules_path = os.path.join(base_dir, "rules.json")
        self.rules_path = rules_path
        self.rules = self._load_rules()

    def _load_rules(self):
        try:
            with open(self.rules_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data.get("rules", [])
        except Exception as e:
            print(f"Notice: Could not load rules.json: {e}")
            return []

    def evaluate_timeline_window(self, window_ctx, active_styles, intensity="balanced"):
        """
        Evaluates all rules for a given timeline window.
        window_ctx: {
            "start": float,
            "end": float,
            "duration": float,
            "text": str,
            "is_pause": bool,
            "pause_duration": float,
            "static_time": float,
            "position": str ("hook" | "body" | "cta"),
            "has_emotional_marker": bool,
            "recent_broll_gap_sec": float
        }
        Returns:
            (matches, rejected_candidates)
        """
        matches = []
        rejected = []

        window_text = window_ctx.get("text", "").lower()
        static_time = window_ctx.get("static_time", 0.0)
        pause_dur = window_ctx.get("pause_duration", 0.0)
        pos = window_ctx.get("position", "body")
        has_emotion = window_ctx.get("has_emotional_marker", False)
        recent_broll_gap = window_ctx.get("recent_broll_gap_sec", 999.0)

        for rule in self.rules:
            r_id = rule["rule_id"]

            # 1. Check style compatibility
            compat = rule.get("compatible_styles", [])
            if "*" not in compat:
                if not any(s in compat for s in active_styles):
                    continue

            # 2. Check intensity support
            intensity_map = rule.get("intensity_support", {})
            if not intensity_map.get(intensity, True):
                rejected.append({
                    "rule_id": r_id,
                    "reason": f"Rule disabled in '{intensity}' intensity mode."
                })
                continue

            cond = rule.get("conditions", {})
            pos_cond = cond.get("position", "any")
            if pos_cond != "any" and pos_cond != pos:
                continue

            # 3. Check conditions (Conjunction: all specified conditions must be satisfied)
            matched_kw = None
            sem_keywords = cond.get("semantic_keywords", [])
            if sem_keywords:
                for kw in sem_keywords:
                    pattern = r'\b' + re.escape(kw.lower()) + r'\b'
                    if re.search(pattern, window_text):
                        matched_kw = kw
                        break
                if not matched_kw:
                    continue # Required semantic keyword not found

            # 3b. Pause duration condition
            pause_range = cond.get("pause_duration_range_sec")
            if pause_range:
                if not window_ctx.get("is_pause", False):
                    continue
                p_min, p_max = pause_range
                if not (p_min <= pause_dur <= p_max):
                    continue

            # 3c. Static visual duration threshold
            static_thresh = cond.get("static_duration_threshold_sec")
            if static_thresh:
                if window_ctx.get("is_pause", False) or static_time < static_thresh:
                    continue

            # 3d. Acoustic trigger checks
            acoustic_triggers = cond.get("acoustic_triggers", [])
            if "jump_cut_detected" in acoustic_triggers:
                if not window_ctx.get("jump_cut_detected", False):
                    continue
            if "recent_overlay_gap_sec < 2.0" in acoustic_triggers:
                if recent_broll_gap >= 2.0:
                    continue

            # 3e. Formulate trigger description
            trigger_parts = []
            if matched_kw:
                trigger_parts.append(f"entity '{matched_kw}'")
            if static_thresh:
                trigger_parts.append(f"static time {static_time:.1f}s")
            if pause_range:
                trigger_parts.append(f"pause {pause_dur:.2f}s")

            matched_trigger = " + ".join(trigger_parts) if trigger_parts else f"standard {rule['category']} style rule"

            if not matched_trigger:
                continue # Positive conditions not met

            # 4. Check negative guards
            guards = rule.get("negative_guards", [])
            guard_fired = None

            if "suppress_if_emotional_vulnerability_detected" in guards and has_emotion:
                guard_fired = "emotional vulnerability detected in speaker delivery"
            elif "suppress_if_recent_broll_within_sec < 2.5" in guards and recent_broll_gap < 2.5:
                guard_fired = f"recent B-roll overlay was placed {recent_broll_gap:.1f}s ago (<2.5s)"
            elif "suppress_if_recent_broll_within_sec < 3.0" in guards and recent_broll_gap < 3.0:
                guard_fired = f"recent B-roll overlay was placed {recent_broll_gap:.1f}s ago (<3.0s)"
            elif "suppress_if_in_final_cta_seconds" in guards and pos == "cta":
                guard_fired = "in final call-to-action seconds"
            elif "suppress_if_clean_intensity_mode" in guards and intensity == "clean":
                guard_fired = "clean intensity suppresses non-essential cutaways"

            if guard_fired:
                rejected.append({
                    "rule_id": r_id,
                    "blocked_by_guard": guard_fired,
                    "reason": f"Suppressed by negative guard: {guard_fired}."
                })
                continue

            # 5. Format explanation
            reason_tmpl = rule.get("reasoning_template", "Applied {action} on {trigger}")
            format_dict = {
                "keyword": matched_trigger,
                "static_time": static_time,
                "pause_dur": pause_dur,
                "preserved_silence": pause_dur,
                "topic": "Main Subject",
                "timestamp": window_ctx.get("start", 0.0),
                "action": rule.get("action", {}).get("type", "edit"),
                "trigger": matched_trigger,
                "color": "accent"
            }
            try:
                reason = reason_tmpl.format(**format_dict)
            except Exception:
                reason = reason_tmpl

            matches.append({
                "rule_id": r_id,
                "name": rule["name"],
                "category": rule["category"],
                "provenance": rule["provenance"],
                "priority": rule.get("priority", 50),
                "confidence": rule.get("confidence_base", 0.8),
                "renderer_status": rule.get("renderer_status", "supported"),
                "action": rule["action"],
                "matched_trigger": matched_trigger,
                "reason": reason
            })

        return matches, rejected
