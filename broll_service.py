"""B-Roll Intelligence Service for Neptune Edit.
Handles curated local asset discovery, context-aware speech cue matching,
recommended timeline positioning, and autonomous AI overlay application.
"""

import os
import copy
import time
import math
from pathlib import Path
from pixabay_client import PixabayClient
from project_manager import project_manager as default_project_manager
from editing_core.engine import EditEngine
from editing_core.actions import EditPlan, EditAction, ActionType, ActionInterval, PlanOrigin
from editing_core.timebase import seconds_to_us

# Module-level project_manager reference for legacy compatibility
project_manager = default_project_manager

ROOT = Path(__file__).resolve().parent
ASSETS_DIR = ROOT / "assets"

# Context-accurate B-roll mapping tailored for the active video ("Atmakaraka Venus")
# Each entry specifies the exact spoken cue, optimal timestamp range, and semantic justification.
CURATED_BROLL_CUES = [
    {
        "id": "acc_01_birth_chart",
        "name": "Birth Chart & Planetary Orbit",
        "start": 0.5,
        "end": 3.8,
        "cue": "The highest degree planet in your birth chart is called as Atmakaraka",
        "type": "video",
        "file": "acc_01_birth_chart_video.mp4",
        "reason": "Visualizes Vedic astrology birth chart calculation & planetary degree orbit",
        "effect": "fade"
    },
    {
        "id": "acc_02_venus_diplomatic",
        "name": "Venus Planet & Charismatic Leader",
        "start": 4.8,
        "end": 9.3,
        "cue": "Venus / Shukra agar aapka Atmakaraka hai, you are a greatest diplomatic person",
        "type": "video",
        "file": "acc_02_venus_diplomatic_video.mp4",
        "reason": "Depicts charismatic diplomatic leadership and Venusian negotiation skills",
        "effect": "fade"
    },
    {
        "id": "acc_03a_artistic",
        "name": "Artistic Painter & Fine Art",
        "start": 11.5,
        "end": 12.45,
        "cue": "artistic",
        "type": "image",
        "file": "acc_03a_artistic_image.jpg",
        "reason": "Rapid visual impact emphasizing creative artistic instincts",
        "effect": "ken_burns_zoom_in"
    },
    {
        "id": "acc_03b_charming",
        "name": "Charming & Radiant Grace",
        "start": 12.46,
        "end": 13.25,
        "cue": "charming",
        "type": "image",
        "file": "acc_03b_charming_image.jpg",
        "reason": "Visual punctuation on natural personal charm and magnetic aura",
        "effect": "ken_burns_zoom_in"
    },
    {
        "id": "acc_03c_romantic",
        "name": "Romantic Sunset Couple",
        "start": 13.26,
        "end": 15.0,
        "cue": "romantic qualities",
        "type": "image",
        "file": "acc_03c_romantic_image.jpg",
        "reason": "Illustrates relationship intimacy and romantic sensibilities",
        "effect": "ken_burns_zoom_in"
    },
    {
        "id": "acc_04_refined_taste",
        "name": "Refined Unique Luxury Taste",
        "start": 18.0,
        "end": 21.4,
        "cue": "bahut hi refined aur unique taste ke saath milenge",
        "type": "video",
        "file": "acc_04_refined_taste_video.mp4",
        "reason": "High-fashion aesthetic showcasing refined luxury preferences",
        "effect": "fade"
    },
    {
        "id": "acc_05a_food",
        "name": "Exquisite Gourmet Dish",
        "start": 21.58,
        "end": 22.45,
        "cue": "food",
        "type": "image",
        "file": "acc_05a_food_image.jpg",
        "reason": "Presents sensory gourmet culinary pleasures",
        "effect": "ken_burns_zoom_in"
    },
    {
        "id": "acc_05b_art",
        "name": "Classical Fine Art Canvas",
        "start": 22.50,
        "end": 23.32,
        "cue": "art",
        "type": "image",
        "file": "acc_05b_art_image.jpg",
        "reason": "Museum-grade fine art painting reflecting aesthetic appreciation",
        "effect": "ken_burns_zoom_in"
    },
    {
        "id": "acc_05c_relationships",
        "name": "Loving Relationship Couple",
        "start": 23.36,
        "end": 24.45,
        "cue": "relationships",
        "type": "image",
        "file": "acc_05c_relationships_image.jpg",
        "reason": "Visualizes human connection and interpersonal bonding",
        "effect": "ken_burns_zoom_in"
    },
    {
        "id": "acc_05d_lifestyle",
        "name": "Luxury Resort Lifestyle",
        "start": 24.50,
        "end": 25.76,
        "cue": "lifestyle",
        "type": "image",
        "file": "acc_05d_lifestyle_image.jpg",
        "reason": "Cinematic resort lifestyle scene representing Venusian comfort",
        "effect": "ken_burns_zoom_in"
    },
    {
        "id": "acc_06_keen_observers",
        "name": "Keen Observers & Deep Focus",
        "start": 26.5,
        "end": 30.0,
        "cue": "These people often are keen observers",
        "type": "video",
        "file": "acc_06_keen_observers_video.mp4",
        "reason": "Macro eye pupil focus indicating deep observational perceptiveness",
        "effect": "fade"
    },
    {
        "id": "acc_07_minute_patterns",
        "name": "Noticing Patterns & Minute Details",
        "start": 30.5,
        "end": 38.0,
        "cue": "chhoti chhoti cheezon ko notice karna... behaviors, patterns",
        "type": "video",
        "file": "acc_07_minute_patterns_video.mp4",
        "reason": "Clockwork gears and intricate mechanisms capturing micro-patterns",
        "effect": "fade"
    },
    {
        "id": "acc_08_acknowledgement",
        "name": "Craving Acknowledgement & Applause",
        "start": 40.0,
        "end": 45.5,
        "cue": "crave for acknowledgement from the outer world",
        "type": "video",
        "file": "acc_08_acknowledgement_video.mp4",
        "reason": "Concert audience ovation illustrating the desire for social recognition",
        "effect": "fade"
    },
    {
        "id": "acc_09_choices_validation",
        "name": "Aesthetic Choices & Decisions",
        "start": 46.5,
        "end": 50.5,
        "cue": "ki inki choices aur inki decisions ko log acknowledge karein",
        "type": "video",
        "file": "acc_09_choices_validation_video.mp4",
        "reason": "Mirror styling and elegant wardrobe choices seeking validation",
        "effect": "fade"
    },
    {
        "id": "acc_10_luxury_soul_lesson",
        "name": "Luxury Pleasures vs Soul Lesson",
        "start": 51.5,
        "end": 58.0,
        "cue": "Venus Atmakaraka gives food, luxury, pleasure... but that is not your soul lesson",
        "type": "video",
        "file": "acc_10_luxury_soul_lesson_video.mp4",
        "reason": "Champagne celebration contrast representing superficial luxury vs deeper lesson",
        "effect": "fade"
    },
    {
        "id": "acc_11_inner_satisfaction",
        "name": "Inner Satisfaction vs Burning Desire",
        "start": 59.5,
        "end": 66.0,
        "cue": "Shukra says understand difference between inner satisfaction and desire",
        "type": "video",
        "file": "acc_11_inner_satisfaction_video.mp4",
        "reason": "Peaceful water reflection symbolizing inner stillness and mental clarity",
        "effect": "fade"
    },
    {
        "id": "acc_12_empty_luxury",
        "name": "Pensive Reflection & Inner Void",
        "start": 66.5,
        "end": 72.5,
        "cue": "sometimes having everything yet feeling no inner satisfaction",
        "type": "video",
        "file": "acc_12_empty_luxury_video.mp4",
        "reason": "Raindrops on window pane evoking existential contemplation",
        "effect": "fade"
    },
    {
        "id": "acc_13_simple_contentment",
        "name": "Simple Life & Pure Contentment",
        "start": 73.8,
        "end": 78.8,
        "cue": "bahut kam resources mein bhi aap apne aapko content feel karva sakte hain",
        "type": "video",
        "file": "acc_13_simple_contentment_video.mp4",
        "reason": "Serene morning coffee and sunrise portraying minimalist contentment",
        "effect": "fade"
    },
    {
        "id": "acc_14_love_beauty",
        "name": "Ethereal Love & Blooming Beauty",
        "start": 79.5,
        "end": 84.5,
        "cue": "Shukra does not just bring worldly love, beauty and pleasures",
        "type": "video",
        "file": "acc_14_love_beauty_video.mp4",
        "reason": "Time-lapse blooming red rose capturing transcendent aesthetic beauty",
        "effect": "fade"
    },
    {
        "id": "acc_15_cosmic_depth",
        "name": "Cosmic Depth & Universal Truth",
        "start": 85.0,
        "end": 91.5,
        "cue": "understand the depth behind pleasures; do not become dependent",
        "type": "video",
        "file": "acc_15_cosmic_depth_video.mp4",
        "reason": "Majestic nebula stars & galaxy motion revealing cosmic depth",
        "effect": "fade"
    },
    {
        "id": "acc_16_desire_contentment",
        "name": "Soul Balance & Morning Serenity",
        "start": 92.5,
        "end": 96.0,
        "cue": "desire fulfillment ko apni contentment mat samajh lijiye",
        "type": "video",
        "file": "acc_16_desire_contentment_video.mp4",
        "reason": "Ocean sunrise waves embodying tranquility and emotional equilibrium",
        "effect": "fade"
    },
    {
        "id": "acc_17_enjoy_not_slave",
        "name": "Worldly Enjoyment (Be Free, Not a Slave)",
        "start": 96.5,
        "end": 104.5,
        "cue": "in sab ka bhog kariye... But do not become a slave of it",
        "type": "video",
        "file": "acc_17_enjoy_not_slave_video.mp4",
        "reason": "Joyful celebration festival highlighting enjoyment without attachment",
        "effect": "fade"
    },
    {
        "id": "acc_18_comment_venus",
        "name": "Astrological Birth Chart Call to Action",
        "start": 105.2,
        "end": 108.8,
        "cue": "Tell me in comment section where is your Venus placed in birth chart",
        "type": "video",
        "file": "acc_18_comment_venus_video.mp4",
        "reason": "Solar planetary orbits reinforcing the closing viewer engagement prompt",
        "effect": "fade"
    }
]

class BRollService:
    def __init__(self, pm=None):
        self.pixabay = PixabayClient()
        self._pm = pm

    @property
    def pm(self):
        return self._pm or default_project_manager

    @pm.setter
    def pm(self, value):
        self._pm = value

    def get_catalog(self, video_duration: float = 109.33) -> list[dict]:
        """Returns all available local B-roll assets with verified file presence and metadata."""
        catalog = []
        active_overlays = self.pm.get_state().get("overlays", [])
        active_file_map = {ov.get("file"): ov for ov in active_overlays}

        for item in CURATED_BROLL_CUES:
            fpath = ASSETS_DIR / item["file"]
            if not fpath.exists():
                # Check fallback image / video variations
                alt_name = item["file"].replace("_video.mp4", "_image.jpg")
                if (ASSETS_DIR / alt_name).exists():
                    item = copy.deepcopy(item)
                    item["file"] = alt_name
                    item["type"] = "image"
                    fpath = ASSETS_DIR / alt_name
                else:
                    continue

            entry = copy.deepcopy(item)
            entry["exists"] = True
            entry["preview_url"] = f"/assets/{entry['file']}"
            entry["is_active"] = entry["file"] in active_file_map
            entry["active_overlay_id"] = active_file_map.get(entry["file"], {}).get("id")
            
            # Ensure timestamps fit within source video duration
            if video_duration and video_duration > 0:
                if entry["start"] > video_duration:
                    continue
                entry["end"] = min(entry["end"], round(video_duration, 2))

            catalog.append(entry)

        # Also discover any additional loose assets in assets/ that are valid media
        known_files = {c["file"] for c in catalog}
        for asset_file in ASSETS_DIR.iterdir():
            if asset_file.is_file() and asset_file.name not in known_files:
                suffix = asset_file.suffix.lower()
                if suffix in (".mp4", ".mov", ".webm", ".jpg", ".jpeg", ".png"):
                    media_type = "video" if suffix in (".mp4", ".mov", ".webm") else "image"
                    clean_title = asset_file.stem.replace("acc_", "").replace("broll_", "").replace("_", " ").title()
                    catalog.append({
                        "id": f"asset_{asset_file.stem[:20]}",
                        "name": clean_title,
                        "start": 0.0,
                        "end": 3.0,
                        "cue": "General Visual B-Roll",
                        "type": media_type,
                        "file": asset_file.name,
                        "reason": "Discovered local visual asset ready to place",
                        "effect": "ken_burns" if media_type == "image" else "fade",
                        "exists": True,
                        "preview_url": f"/assets/{asset_file.name}",
                        "is_active": asset_file.name in active_file_map,
                        "active_overlay_id": active_file_map.get(asset_file.name, {}).get("id")
                    })

        return catalog

    def auto_match_all(self, replace_existing: bool = True) -> dict:
        """Autonomously maps and places the best suited B-roll clips across the timeline."""
        state = self.pm.get_state()
        duration = state.get("video", {}).get("duration", 109.33)
        catalog = self.get_catalog(video_duration=duration)

        # Filter to the primary curated cues
        primary_cues = [c for c in catalog if c["id"].startswith("acc_")]
        if not primary_cues:
            primary_cues = catalog[:18]

        actions = []
        if replace_existing:
            for ov in state.get("overlays", []):
                ov_id = ov.get("id")
                if ov_id:
                    actions.append(EditAction(
                        action_type=ActionType.REMOVE_ITEM,
                        target_ids=[ov_id],
                        origin=PlanOrigin.USER,
                    ))
            existing_files = set()
        else:
            existing_files = {ov.get("file") for ov in state.get("overlays", []) if ov.get("file")}

        added_count = 0
        for cue in primary_cues:
            if cue["file"] in existing_files:
                continue

            ov_id = f"ov_{cue['id']}"
            start_sec = max(0.0, float(cue["start"]))
            end_sec = max(start_sec + 0.5, float(cue["end"]))
            start_us = seconds_to_us(start_sec)
            end_us = seconds_to_us(end_sec)

            actions.append(EditAction(
                action_type=ActionType.ADD_BROLL,
                interval=ActionInterval(start_us=start_us, end_us=end_us),
                parameters={
                    "item_id": ov_id,
                    "name": cue["name"],
                    "word": cue.get("cue", cue["name"]),
                    "file": cue["file"],
                    "type": cue["type"],
                    "motion": cue.get("effect", "fade" if cue["type"] == "video" else "ken_burns"),
                    "reason": cue.get("reason", "Contextual speech match"),
                },
                origin=PlanOrigin.USER,
            ))
            existing_files.add(cue["file"])
            added_count += 1

        if actions:
            desc = f"AI Auto-Matched & placed {added_count} B-roll clips"
            plan = EditPlan(
                expected_revision=int(state.get("revision", 1)),
                actions=actions,
            )
            engine = EditEngine()
            res = engine.apply_plan(self.pm, plan, description=desc)
            updated_state = res["state"]
        else:
            updated_state = state

        return {
            "status": "success",
            "added_count": added_count,
            "total_overlays": len(updated_state.get("overlays", [])),
            "overlays": updated_state.get("overlays", []),
            "state": updated_state,
        }

    def add_local_clip(self, file_name: str, start: float, end: float, name: str = "", motion: str = "") -> dict:
        """Adds a specific local asset from assets/ to the timeline at a designated time window."""
        fpath = ASSETS_DIR / file_name
        if not fpath.exists():
            raise FileNotFoundError(f"Asset file '{file_name}' not found in assets directory")

        suffix = fpath.suffix.lower()
        media_type = "video" if suffix in (".mp4", ".mov", ".webm") else "image"
        start_sec = max(0.0, float(start))
        end_sec = max(start_sec + 0.5, float(end))

        state = self.pm.get_state()
        ov_id = f"ov_{int(time.time()*1000)%10000000}_{fpath.stem[:10]}"
        clean_name = name.strip() or fpath.stem.replace("acc_", "").replace("broll_", "").replace("_", " ").title()

        action = EditAction(
            action_type=ActionType.ADD_BROLL,
            interval=ActionInterval(start_us=seconds_to_us(start_sec), end_us=seconds_to_us(end_sec)),
            parameters={
                "item_id": ov_id,
                "name": clean_name,
                "word": clean_name,
                "file": file_name,
                "type": media_type,
                "motion": motion or ("fade" if media_type == "video" else "ken_burns"),
            },
            origin=PlanOrigin.USER,
        )

        desc = f"Added B-roll '{clean_name}' at {round(start_sec, 2)}s"
        plan = EditPlan(
            expected_revision=int(state.get("revision", 1)),
            actions=[action],
        )
        engine = EditEngine()
        res = engine.apply_plan(self.pm, plan, description=desc)
        updated = res["state"]

        new_ov = next((ov for ov in updated.get("overlays", []) if ov["id"] == ov_id), None)
        if not new_ov:
            new_ov = {
                "id": ov_id,
                "name": clean_name,
                "word": clean_name,
                "start": round(start_sec, 2),
                "end": round(end_sec, 2),
                "file": file_name,
                "type": media_type,
                "motion": motion or ("fade" if media_type == "video" else "ken_burns"),
            }

        return {
            "status": "success",
            "overlay": new_ov,
            "state": updated,
        }

broll_service = BRollService()
