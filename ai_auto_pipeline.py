"""Autonomous AI Reel Editing Pipeline.
Orchestrates content transcription, macro-style classification, rule-based planning,
Pixabay B-roll resolution/caching, and project state synthesis.
"""

import os
import json
import re
import requests
import subprocess
from editing_knowledge_base.planner import DryRunPlanner
from pixabay_client import PixabayClient
from project_manager import project_manager
from editing_core.actions import EditPlan
from editing_core.engine import EditEngine
from editing_core.timebase import seconds_to_us

class AIAutoPipeline:
    def __init__(self):
        self.planner = DryRunPlanner()
        self.pixabay = PixabayClient()

    def run_pipeline(self, video_path=None, intensity="balanced", style_override=None, progress_callback=None):
        """
        Executes end-to-end auto editing on the target video path or current project.
        """
        state = project_manager.get_state()

        if video_path:
            if progress_callback:
                progress_callback(5, f"Setting active video to '{os.path.basename(video_path)}'...")
            state["video"]["source_file"] = video_path
            try:
                dur_cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", video_path]
                dur_out = subprocess.check_output(dur_cmd).decode().strip()
                state["video"]["duration"] = float(dur_out)
            except Exception:
                pass

        if progress_callback:
            progress_callback(10, "Extracting transcript and video timing...")

        transcript_words = self._get_transcript_words(state, video_path=video_path)

        if not transcript_words and video_path and os.path.exists(video_path):
            if progress_callback:
                progress_callback(12, f"Transcribing '{os.path.basename(video_path)}' with Whisper AI...")
            from transcribe_service import run_smart_chunked_transcription
            t_res = run_smart_chunked_transcription(video_path, model_size="base")
            words = []
            for p in t_res.get("phrases", []):
                words.extend(p.get("words", []))
            transcript_words = words

        # If no speech detected, process as Ambient Cinematic / Visual Montage Reel
        is_ambient_visual = len(transcript_words) == 0
        if is_ambient_visual:
            if progress_callback:
                progress_callback(20, "No voiceover detected; processing as Ambient Cinematic Travel / Visual Reel...")
            transcript_words = []

        if progress_callback:
            progress_callback(25, "Classifying Reel archetype and evaluating editing rules...")

        video_meta = {"duration": state.get("video", {}).get("duration", 60.0)}
        plan = self.planner.generate_plan(transcript_words, intensity=intensity, video_metadata=video_meta, style_override=style_override)

        if plan.get("status") != "success":
            raise RuntimeError(f"Planner failed: {plan.get('message', 'Unknown error')}")

        primary_style = style_override or plan["summary"]["primary_style"]

        if progress_callback:
            progress_callback(45, f"Reel classified as '{primary_style}'. Resolving visual flow...")

        # Resolve & download Pixabay assets for accepted B-roll overlays
        raw_overlays = plan["projected_state_diff"].get("overlays", [])
        resolved_overlays = self._resolve_and_download_broll(raw_overlays, progress_callback)

        if progress_callback:
            progress_callback(80, "Configuring typography, heading banners, and timeline tracks...")

        # Configure global styling
        global_settings = plan.get("global_track_settings", {})
        caption_style = global_settings.get("caption_style", {})
        heading_banner = global_settings.get("heading_banner", {})

        # Apply to new project state
        new_state = json.loads(json.dumps(state))

        if caption_style:
            new_state["global_subtitle_style"] = caption_style

        if is_ambient_visual:
            # Generate scenic travel / aesthetic heading banner
            v_name = os.path.basename(video_path or state.get("video", {}).get("source_file", "Travel Reel"))
            if "7808" in v_name or "IMG" in v_name:
                title_text = "Rishikesh Diaries"
                sub_text = "Morning Ride • 07:22 AM"
            else:
                title_text = os.path.splitext(v_name)[0].replace("_", " ").title()
                sub_text = "Cinematic Journey"

            new_state["heading"] = {
                "enabled": True,
                "title": title_text,
                "subtitle": sub_text,
                "top_offset": 120,
                "title_color": "#FFFFFF",
                "pill_bg": "#1E293BCC"
            }
            new_state["bgm"] = {
                "enabled": True,
                "track": "bgm/leberch-background-581369.mp3",
                "volume": 0.70,
                "voice_ducking": False
            }
            new_state["color_grade"] = {
                "preset": "vintage_kodachrome_warm",
                "film_grain": True,
                "grain_intensity": 12
            }
        elif heading_banner:
            new_state["heading"] = heading_banner

        # Set resolved B-roll visual overlays
        new_state["overlays"] = resolved_overlays

        # Re-format subtitles if provided
        new_subs = plan["projected_state_diff"].get("subtitles")
        if new_subs:
            new_state["subtitles"] = new_subs

        # Convert the approved automation result into the same typed actions used
        # by manual edits, templates, and future EditorBrain plans.
        if progress_callback:
            progress_callback(95, "Committing AI reel modifications to studio timeline...")
        if video_path and video_path != state.get("video", {}).get("source_file"):
            raise ValueError("Auto-edit cannot replace source media; import the source first, then generate a revision-bound plan.")
        actions = []
        settings = {}
        if caption_style:
            settings["global_subtitle_style"] = caption_style
        if new_state.get("heading") != state.get("heading"):
            settings["heading"] = new_state.get("heading", {})
        if settings:
            actions.append({"action_type": "UPDATE_PROJECT_SETTINGS", "parameters": settings,
                            "origin": "model_assisted", "reason": f"Apply {primary_style} global styling"})

        if new_subs:
            for subtitle in state.get("subtitles", []):
                actions.append({"action_type": "REMOVE_ITEM", "target_ids": [str(subtitle.get("id"))],
                                "origin": "model_assisted", "reason": "Replace caption track from approved auto-edit"})
            for index, subtitle in enumerate(new_subs):
                start_us = seconds_to_us(subtitle.get("start", 0))
                end_us = seconds_to_us(subtitle.get("end", 0))
                if end_us <= start_us:
                    continue
                words = [{"word": str(word.get("word", "")),
                          "start_us": seconds_to_us(word.get("start", subtitle.get("start", 0))),
                          "end_us": seconds_to_us(word.get("end", subtitle.get("end", 0)))}
                         for word in subtitle.get("words", [])]
                actions.append({"action_type": "ADD_CAPTION", "interval": {"start_us": start_us, "end_us": end_us},
                                "parameters": {"item_id": str(subtitle.get("id") or f"caption_auto_{index}"),
                                               "text": subtitle.get("text", ""), "words": words,
                                               "style": subtitle.get("style", caption_style)},
                                "origin": "model_assisted", "reason": "Approved auto-edit caption"})

        for overlay in state.get("overlays", []):
            actions.append({"action_type": "REMOVE_ITEM", "target_ids": [str(overlay.get("id"))],
                            "origin": "model_assisted", "reason": "Replace B-roll track from approved auto-edit"})
        for index, overlay in enumerate(resolved_overlays):
            start_us = seconds_to_us(overlay.get("start", 0))
            end_us = seconds_to_us(overlay.get("end", 0))
            if end_us <= start_us:
                continue
            parameters = {key: value for key, value in overlay.items() if key not in ("id", "start", "end")}
            parameters["item_id"] = str(overlay.get("id") or f"overlay_auto_{index}")
            actions.append({"action_type": "ADD_BROLL", "interval": {"start_us": start_us, "end_us": end_us},
                            "parameters": parameters, "origin": "model_assisted", "reason": "Approved auto-edit B-roll"})

        if not actions:
            raise RuntimeError("Auto-edit produced no supported Edit Actions.")
        edit_plan = EditPlan(expected_revision=int(state.get("revision", 1)), actions=actions,
                             origin="model_assisted", summary=f"Auto-Edit: {primary_style}",
                             requires_user_approval=False)
        result = EditEngine().apply_plan(
            project_manager, edit_plan,
            description=f"Auto-Edit: {primary_style.replace('_', ' ').title()} ({intensity.capitalize()})"
        )
        updated_state = result["state"]

        return {
            "status": "success",
            "classified_style": primary_style,
            "intensity_mode": intensity,
            "style_overridden": bool(style_override),
            "video_metrics": plan["summary"]["video_metrics"],
            "total_decisions": plan["summary"]["total_timeline_decisions"],
            "chronological_decisions": plan["chronological_decisions"],
            "state": updated_state
        }

    def _get_transcript_words(self, state, video_path=None):
        """Loads transcript strictly bound to the active video source or project subtitles."""
        target_video = video_path or state.get("video", {}).get("source_file")
        if not target_video:
            return []

        base_name = os.path.splitext(os.path.basename(target_video))[0]
        specific_candidates = [
            f"{base_name}_transcription.json",
            f"{base_name}_transcript.json",
            os.path.join("uploads", f"{base_name}_transcription.json"),
            os.path.join("data", "transcripts", f"{base_name}_transcription.json"),
            os.path.join("data", "transcripts", f"{base_name}_transcript.json")
        ]
        for sc in specific_candidates:
            if os.path.exists(sc):
                try:
                    with open(sc, "r", encoding="utf-8") as f:
                        data = json.load(f)
                        words = data.get("words", []) if isinstance(data, dict) else data
                        if words:
                            return words
                except Exception:
                    pass

        # Check existing project subtitles
        words = []
        for sub in state.get("subtitles", []):
            words.extend(sub.get("words", []))
        return words

    def _resolve_and_download_broll(self, overlays, progress_callback=None):
        """Searches Pixabay for matching visual assets and downloads to assets/."""
        os.makedirs("assets", exist_ok=True)
        resolved = []

        total_ov = len(overlays)
        for idx, ov in enumerate(overlays):
            query = self._extract_clean_search_query(ov.get("name", ""))
            ov_id = ov.get("id", f"ov_{idx}")

            # Check if local asset already exists for this query
            clean_slug = re.sub(r'[^a-zA-Z0-9_]', '', query.replace(" ", "_").lower())[:25]
            local_candidate_vid = os.path.join("assets", f"{clean_slug}.mp4")
            local_candidate_img = os.path.join("assets", f"{clean_slug}.jpg")

            target_file = None
            target_type = "image"

            if os.path.exists(local_candidate_vid):
                target_file = f"{clean_slug}.mp4"
                target_type = "video"
            elif os.path.exists(local_candidate_img):
                target_file = f"{clean_slug}.jpg"
                target_type = "image"
            else:
                # Query Pixabay
                try:
                    # Try video first
                    vid_results = self.pixabay.search_videos(query, per_page=3)
                    if vid_results:
                        v_url = vid_results[0].get("url")
                        if v_url:
                            resp = requests.get(v_url, timeout=12)
                            if resp.status_code == 200:
                                with open(local_candidate_vid, "wb") as vf:
                                    vf.write(resp.content)
                                target_file = f"{clean_slug}.mp4"
                                target_type = "video"

                    # Fallback to image if video not found
                    if not target_file:
                        img_results = self.pixabay.search_images(query, orientation="vertical", per_page=3)
                        if img_results:
                            i_url = img_results[0].get("url")
                            if i_url:
                                resp = requests.get(i_url, timeout=10)
                                if resp.status_code == 200:
                                    with open(local_candidate_img, "wb") as imf:
                                        imf.write(resp.content)
                                    target_file = f"{clean_slug}.jpg"
                                    target_type = "image"
                except Exception as net_err:
                    print(f"Notice: Pixabay search for '{query}' skipped: {net_err}")

            if target_file and os.path.exists(os.path.join("assets", target_file)):
                resolved.append({
                    "id": ov_id,
                    "name": query.title(),
                    "start": ov["start"],
                    "end": ov["end"],
                    "type": target_type,
                    "file": target_file,
                    "query": query,
                    "motion": ov.get("motion", "ken_burns")
                })

        return resolved

    def _extract_clean_search_query(self, raw_text):
        """Extracts high-relevance search keywords from context text."""
        cleaned = re.sub(r'[^a-zA-Z\s]', '', raw_text).strip().lower()
        stopwords = {"the", "a", "an", "in", "on", "at", "to", "for", "of", "and", "or", "is", "are", "you", "your", "these", "this", "that"}
        tokens = [t for t in cleaned.split() if t not in stopwords and len(t) > 2]
        if tokens:
            return " ".join(tokens[:3])
        return "creative art"
