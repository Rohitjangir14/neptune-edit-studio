"""Dry-Run Editing Planner for Aura Studio.
Generates a complete, explainable editing plan with decision audit logs
WITHOUT directly rendering or mutating the source video.
"""

import os
import json
import time
from .classifier import ReelClassifier
from .evaluator import RuleEvaluator
from .resolver import ConflictResolver

class DryRunPlanner:
    def __init__(self):
        self.classifier = ReelClassifier()
        self.evaluator = RuleEvaluator()
        self.resolver = ConflictResolver()

    def generate_plan(self, transcript_data, intensity="balanced", video_metadata=None, style_override=None):
        """
        Takes transcript data (dict or list of words) and produces a comprehensive,
        explainable dry-run Edit Plan.
        """
        words = transcript_data.get("words", []) if isinstance(transcript_data, dict) else (transcript_data or [])
        raw_dur = float(video_metadata.get("duration", 0.0)) if video_metadata else 0.0
        dur = raw_dur if raw_dur > 0.0 else (float(words[-1].get("end", 0.0)) if words else 0.0)

        # 1. Classify video and detect pacing profile
        classification = self.classifier.classify(words, video_duration=dur)

        primary_style = classification["primary_style"]
        secondary_style = classification["secondary_style"]

        if style_override:
            if style_override not in self.classifier.styles_catalog:
                valid_styles = list(self.classifier.styles_catalog.keys())
                raise ValueError(f"Unknown or unsupported style_override '{style_override}'. Valid styles: {valid_styles}")
            primary_style = style_override
            secondary_style = None
            active_styles = [primary_style]
        else:
            active_styles = [primary_style]
            if secondary_style:
                active_styles.append(secondary_style)

        # 2. Slice timeline into decision windows
        if words:
            windows = self._build_timeline_windows(words, dur)
        else:
            # Ambient/visual-first video: slice into natural 4.0s visual pacing windows
            windows = []
            cur_t = 0.0
            step_sec = 4.0
            while cur_t < dur:
                nxt_t = min(dur, cur_t + step_sec)
                windows.append({
                    "start": round(cur_t, 2),
                    "end": round(nxt_t, 2),
                    "text": "Cinematic visual montage",
                    "is_pause": False,
                    "static_time": cur_t,
                    "recent_broll_gap_sec": 99.0
                })
                cur_t = nxt_t

        # 3. Evaluate each window for timeline events (visual framing, B-roll, pacing, guards)
        raw_decisions = []
        last_visual_change = 0.0
        last_broll_end = -999.0

        for win in windows:
            # Update dynamic context
            win["static_time"] = max(0.0, win["start"] - last_visual_change)
            win["recent_broll_gap_sec"] = max(0.0, win["start"] - last_broll_end)

            matches, rejected_guards = self.evaluator.evaluate_timeline_window(
                win, active_styles, intensity=intensity
            )

            # Filter for timeline events (visual, pacing, negative guards)
            timeline_matches = [
                m for m in matches if m["category"] in ("b_roll", "reframing", "pacing", "negative_guard")
            ]

            if timeline_matches:
                winner, conflict_rejected = self.resolver.resolve_window_conflicts(
                    timeline_matches, intensity=intensity
                )

                all_rejected = rejected_guards + conflict_rejected

                if winner:
                    act_type = winner["action"]["type"]
                    if act_type == "insert_b_roll":
                        last_visual_change = win["end"]
                        last_broll_end = win["end"]
                    elif act_type == "punch_in":
                        last_visual_change = win["end"]

                    raw_decisions.append({
                        "timestamp_range": [round(win["start"], 2), round(win["end"], 2)],
                        "detected_context": win["text"] if not win["is_pause"] else f"Pause of {win['pause_duration']:.2f}s",
                        "matched_rule_id": winner["rule_id"],
                        "matched_rule_name": winner["name"],
                        "provenance": winner["provenance"],
                        "chosen_action": winner["action"]["type"],
                        "action_details": winner["action"],
                        "reason": winner["reason"],
                        "confidence": winner["confidence"],
                        "renderer_status": winner["renderer_status"],
                        "rejected_alternatives": all_rejected
                    })

        # 4. Filter through density throttling
        accepted_decisions = self.resolver.filter_density(raw_decisions, intensity=intensity)

        # 5. Global Track Settings (Captions, Headings, Audio Ducking)
        primary_cfg = self.classifier.styles_catalog.get(primary_style, {})
        global_track_settings = {
            "caption_style": primary_cfg.get("caption_defaults", {}),
            "heading_banner": primary_cfg.get("heading_banner", {}),
            "audio_treatment": primary_cfg.get("audio_treatment", {})
        }

        # 6. Build Projected State Diff (Subtitles & Visuals)
        projected_subtitles = self._generate_subtitles(words, active_styles[0])
        projected_overlays = self._generate_projected_overlays(accepted_decisions)

        return {
            "status": "success",
            "dry_run": True,
            "summary": {
                "intensity_mode": intensity,
                "primary_style": primary_style,
                "secondary_style": secondary_style,
                "classification_confidence": 1.0 if style_override else classification["confidence"],
                "style_overridden": bool(style_override),
                "video_metrics": classification["metrics"],
                "total_timeline_decisions": len(accepted_decisions)
            },
            "global_track_settings": global_track_settings,
            "chronological_decisions": accepted_decisions,
            "projected_state_diff": {
                "subtitle_count": len(projected_subtitles),
                "overlay_count": len(projected_overlays),
                "overlays": projected_overlays
            }
        }

    def _build_timeline_windows(self, words, total_duration):
        """Constructs timeline slices across word phrases and speech pauses."""
        windows = []
        chunk_size = 4
        prev_end = 0.0

        for i in range(0, len(words), chunk_size):
            chunk = words[i:i + chunk_size]
            if not chunk:
                continue

            start_t = chunk[0]["start"]
            end_t = chunk[-1]["end"]

            # Check if there was a pause before this chunk
            pause_len = start_t - prev_end
            has_jump_cut = pause_len >= 0.35
            if has_jump_cut:
                windows.append({
                    "start": prev_end,
                    "end": start_t,
                    "duration": pause_len,
                    "text": "[SILENCE / PAUSE]",
                    "is_pause": True,
                    "pause_duration": pause_len,
                    "jump_cut_detected": False,
                    "position": "hook" if prev_end < 3.0 else ("cta" if prev_end > total_duration - 5.0 else "body"),
                    "has_emotional_marker": False
                })

            chunk_text = " ".join([w["word"] for w in chunk])
            # Check for emotional confession markers
            emotional_words = ["felt", "cried", "terrified", "ashamed", "pain", "loss", "truth is", "honestly"]
            has_emotion = any(ew in chunk_text.lower() for ew in emotional_words)

            windows.append({
                "start": start_t,
                "end": end_t,
                "duration": end_t - start_t,
                "text": chunk_text,
                "is_pause": False,
                "pause_duration": 0.0,
                "jump_cut_detected": has_jump_cut,
                "position": "hook" if start_t < 3.0 else ("cta" if start_t > total_duration - 5.0 else "body"),
                "has_emotional_marker": has_emotion
            })

            prev_end = end_t

        return windows

    def _generate_subtitles(self, words, style_id):
        """Groups words into phrases with style-specific defaults."""
        subs = []
        chunk_size = 4
        for i in range(0, len(words), chunk_size):
            chunk = words[i:i + chunk_size]
            subs.append({
                "id": f"sub_{i // chunk_size}",
                "start": chunk[0]["start"],
                "end": chunk[-1]["end"],
                "text": " ".join([w["word"] for w in chunk]),
                "words": chunk
            })
        return subs

    def _generate_projected_overlays(self, decisions):
        """Converts accepted B-roll decisions into projected overlay tracks."""
        overlays = []
        ov_counter = 0

        for dec in decisions:
            if dec.get("chosen_action") == "insert_b_roll":
                t_range = dec["timestamp_range"]
                overlays.append({
                    "id": f"ai_ov_{ov_counter}",
                    "name": dec.get("detected_context", "B-Roll")[:30],
                    "start": t_range[0],
                    "end": t_range[1],
                    "rule_id": dec["matched_rule_id"],
                    "reason": dec["reason"],
                    "type": "image",
                    "motion": dec.get("action_details", {}).get("parameters", {}).get("motion", "ken_burns")
                })
                ov_counter += 1

        return overlays
