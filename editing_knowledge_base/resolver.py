"""Conflict Resolver for Editing Decisions.
Arbitrates overlapping rules, prioritizes safety guards, and applies
density throttling based on user-selected intensity (Clean, Balanced, High Retention).
"""

class ConflictResolver:
    def __init__(self):
        pass

    def resolve_window_conflicts(self, matches, intensity="balanced"):
        """
        Takes a list of matched rule candidates for a time slice and picks the best action.
        Returns:
            (winning_action, rejected_alternatives)
        """
        if not matches:
            return None, []

        # Separate timeline event actions from persistent track-level settings
        visual_pacing_matches = [
            m for m in matches if m["category"] in ("b_roll", "reframing", "pacing", "negative_guard")
        ]

        # If we have visual/pacing candidates, pick the best visual/pacing event
        candidates = visual_pacing_matches if visual_pacing_matches else matches

        # 1. Negative Guards and 'preserve_original' take absolute top priority
        guard_matches = [m for m in candidates if m["action"].get("type") == "preserve_original"]
        if guard_matches:
            winner = max(guard_matches, key=lambda x: x["priority"])
            rejected = [
                {
                    "rule_id": m["rule_id"],
                    "reason": f"Overridden by highest-priority guard '{winner['rule_id']}' (preserve original facial connection)."
                }
                for m in candidates if m["rule_id"] != winner["rule_id"]
            ]
            return winner, rejected

        # 2. Sort remaining candidate matches by (priority DESC, confidence DESC)
        sorted_candidates = sorted(candidates, key=lambda x: (x["priority"], x["confidence"]), reverse=True)
        winner = sorted_candidates[0]
        rejected = []

        for m in sorted_candidates[1:]:
            if winner["action"]["type"] == "insert_b_roll" and m["action"]["type"] == "punch_in":
                rejected.append({
                    "rule_id": m["rule_id"],
                    "reason": f"Punch-in suppressed because B-roll cutaway '{winner['rule_id']}' covers the entire frame."
                })
            else:
                rejected.append({
                    "rule_id": m["rule_id"],
                    "reason": f"Superseded by higher priority rule '{winner['rule_id']}' ({winner['priority']} vs {m['priority']})."
                })

        return winner, rejected

    def filter_density(self, chronological_decisions, intensity="balanced"):
        """
        Enforces maximum visual event density according to the selected intensity.
        Prevents visual clutter and sensory overload.
        """
        min_gaps = {
            "clean": 4.5,
            "balanced": 2.5,
            "high_retention": 1.5
        }
        min_gap = min_gaps.get(intensity, 2.5)

        filtered = []
        last_event_end = -999.0

        for dec in chronological_decisions:
            start = dec.get("timestamp_range", [0, 0])[0]
            end = dec.get("timestamp_range", [0, 0])[1]
            act_type = dec.get("action", {}).get("type", "")

            # Non-visual actions (e.g. duck_audio, hold_silence, preserve_original) are not throttled
            if act_type in ("duck_audio", "hold_silence", "preserve_original", "set_karaoke_badge"):
                filtered.append(dec)
                continue

            # Visual overlay / reframing actions check gap
            if start - last_event_end < min_gap:
                dec["status"] = "rejected_density_throttle"
                dec["rejection_reason"] = f"Action spaced too closely ({start - last_event_end:.1f}s < {min_gap}s min gap in '{intensity}' mode)."
                # Record in debug log but don't execute
            else:
                dec["status"] = "accepted"
                filtered.append(dec)
                last_event_end = end

        return filtered
