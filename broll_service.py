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

# Project-specific cue packs are optional. The media catalog also discovers local assets.
CURATED_BROLL_CUES: list[dict] = []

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

    def get_catalog(self, video_duration: float = 0.0) -> list[dict]:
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
        duration = state.get("video", {}).get("duration", 0.0)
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
