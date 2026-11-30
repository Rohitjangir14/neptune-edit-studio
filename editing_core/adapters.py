"""Loss-minimizing adapters between the legacy project JSON and the timeline."""

from __future__ import annotations

import copy
import hashlib
import os
from typing import Any, Dict, Optional

from .models import CanonicalTimeline, MediaAsset, Provenance, TimelineItem, TimelineTrack, TimelineWord, Transform
from .timebase import fps_fraction, seconds_json, seconds_to_us
from .migrations import migrate_timeline_dict


def _stable_id(prefix: str, value: str) -> str:
    return f"{prefix}_{hashlib.sha256(value.encode('utf-8')).hexdigest()[:16]}"


def _asset(path: str, video: Dict[str, Any], duration_us: int, *, media_type: str = "video", has_audio: Optional[bool] = None) -> MediaAsset:
    normalized = path.replace("\\", "/")
    fps = fps_fraction(video.get("fps", 30.0))
    fingerprint_basis = f"{normalized}|{duration_us}|{video.get('width', 0)}x{video.get('height', 0)}"
    return MediaAsset(
        media_id=_stable_id("media", fingerprint_basis), resolver_uri=normalized,
        original_name=os.path.basename(path) or media_type,
        fingerprint=hashlib.sha256(fingerprint_basis.encode("utf-8")).hexdigest(),
        duration_us=duration_us, width=int(video.get("width", 0) or 0),
        height=int(video.get("height", 0) or 0), fps_num=fps.numerator,
        fps_den=fps.denominator, has_audio=has_audio,
    )


def legacy_state_to_timeline(state: Dict[str, Any]) -> CanonicalTimeline:
    embedded = state.get("canonical_timeline")
    if embedded:
        timeline = CanonicalTimeline.model_validate(migrate_timeline_dict(embedded))
        timeline.project_revision = int(state.get("revision", timeline.project_revision))
        return timeline

    video = state.get("video", {})
    dur_sec = float(video.get("duration") or 0.0)
    source = str(video.get("source_file", ""))

    # Query authoritative metadata if duration is non-positive or audio presence unknown
    has_audio = video.get("has_audio")
    if source:
        resolved_src = source
        if not os.path.exists(resolved_src):
            for candidate in (
                os.path.join("uploads", os.path.basename(source)),
                os.path.join("input_videos", os.path.basename(source)),
                os.path.join("input", os.path.basename(source)),
            ):
                if os.path.exists(candidate):
                    resolved_src = candidate
                    break
        if os.path.exists(resolved_src):
            try:
                from media_probe import probe_media_metadata
                meta = probe_media_metadata(resolved_src)
                if dur_sec <= 0.0 and meta.get("duration", 0.0) > 0:
                    dur_sec = meta["duration"]
                    video["duration"] = dur_sec
                if has_audio is None:
                    has_audio = meta.get("has_audio", False)
                    video["has_audio"] = has_audio
            except Exception:
                pass

    if has_audio is None:
        has_audio = True

    duration_us = seconds_to_us(dur_sec)
    primary = _asset(source, video, duration_us, has_audio=has_audio)
    media = {primary.media_id: primary}
    provenance = Provenance(origin="legacy_adapter", reason="Projected from the pre-timeline project schema")

    video_items = []
    audio_items = []
    if duration_us > 0 and source:
        video_items.append(TimelineItem(
            item_id="video_main", item_type="video", media_id=primary.media_id,
            timeline_start_us=0, timeline_end_us=duration_us,
            source_in_us=0, source_out_us=duration_us, provenance=provenance,
        ))
        if has_audio:
            audio_items.append(TimelineItem(
                item_id="audio_voice_main", item_type="audio", media_id=primary.media_id,
                timeline_start_us=0, timeline_end_us=duration_us,
                source_in_us=0, source_out_us=duration_us,
                properties={"role": "voice", "gain": float(state.get("audio", {}).get("voice_volume", 1.0))},
                provenance=provenance,
            ))

    captions = []
    for index, sub in enumerate(state.get("subtitles", [])):
        start_us = seconds_to_us(sub.get("start", 0))
        end_us = seconds_to_us(sub.get("end", 0))
        if end_us <= start_us:
            continue
        words = []
        for word in sub.get("words", []):
            ws = seconds_to_us(word.get("start", sub.get("start", 0)))
            we = seconds_to_us(word.get("end", sub.get("end", 0)))
            if we >= ws:
                words.append(TimelineWord(word=str(word.get("word", "")), start_us=ws, end_us=we))
        captions.append(TimelineItem(
            item_id=str(sub.get("id") or f"caption_{index}"), item_type="caption",
            timeline_start_us=start_us, timeline_end_us=end_us, text=str(sub.get("text", "")),
            words=words, style=copy.deepcopy(sub.get("style", {})), provenance=provenance,
        ))

    overlays = []
    for index, overlay in enumerate(state.get("overlays", [])):
        start_us = seconds_to_us(overlay.get("start", 0))
        end_us = seconds_to_us(overlay.get("end", 0))
        if end_us <= start_us:
            continue
        properties = copy.deepcopy(overlay)
        properties.pop("id", None); properties.pop("start", None); properties.pop("end", None)
        overlay_media_id = None
        overlay_file = str(overlay.get("file", ""))
        if overlay_file and overlay.get("type", "image") != "solid_color":
            managed_path = overlay_file if "/" in overlay_file.replace("\\", "/") else f"assets/{overlay_file}"
            overlay_asset = _asset(managed_path, video, end_us - start_us, media_type="overlay")
            media[overlay_asset.media_id] = overlay_asset
            overlay_media_id = overlay_asset.media_id
        overlays.append(TimelineItem(
            item_id=str(overlay.get("id") or f"overlay_{index}"), item_type="overlay",
            timeline_start_us=start_us, timeline_end_us=end_us,
            media_id=overlay_media_id, properties=properties, provenance=provenance,
        ))

    audio_cfg = state.get("audio", {})
    bgm_file = audio_cfg.get("bgm_file")
    if duration_us > 0 and bgm_file:
        bgm = _asset(str(bgm_file), video, duration_us, media_type="audio")
        media[bgm.media_id] = bgm
        audio_items.append(TimelineItem(
            item_id="audio_bgm_main", item_type="audio", media_id=bgm.media_id,
            timeline_start_us=0, timeline_end_us=duration_us, source_in_us=seconds_to_us(audio_cfg.get("bgm_start_offset", 0)),
            source_out_us=seconds_to_us(audio_cfg.get("bgm_start_offset", 0)) + duration_us,
            properties={"role": "bgm", "gain": float(audio_cfg.get("bgm_volume", 0.0)),
                        "loop": bool(audio_cfg.get("bgm_loop", True)),
                        "fade_in_us": seconds_to_us(audio_cfg.get("fade_in", 0)),
                        "fade_out_us": seconds_to_us(audio_cfg.get("fade_out", 0))},
            provenance=provenance,
        ))

    fps = fps_fraction(video.get("fps", 30.0))
    return CanonicalTimeline(
        project_revision=int(state.get("revision", 1)), fps_num=fps.numerator, fps_den=fps.denominator,
        duration_us=duration_us, media=media,
        output_settings={"width": int(video.get("width", 0) or 0), "height": int(video.get("height", 0) or 0),
                         "fps_num": fps.numerator, "fps_den": fps.denominator},
        project_settings={
            "heading": copy.deepcopy(state.get("heading", {})),
            "global_subtitle_style": copy.deepcopy(state.get("global_subtitle_style", {})),
        },
        tracks=[
            TimelineTrack(track_id="v1", kind="video", name="Primary Video", items=video_items),
            TimelineTrack(track_id="c1", kind="caption", name="Captions", items=captions),
            TimelineTrack(track_id="o1", kind="overlay", name="B-Roll & Graphics", items=overlays),
            TimelineTrack(track_id="a1", kind="audio", name="Audio", items=audio_items),
        ],
    )


def timeline_to_legacy_state(timeline: CanonicalTimeline, base_state: Dict[str, Any]) -> Dict[str, Any]:
    state = copy.deepcopy(base_state)
    state["canonical_timeline"] = timeline.model_dump(mode="json")
    state.setdefault("video", {})["duration"] = seconds_json(timeline.duration_us)
    if "heading" in timeline.project_settings:
        state["heading"] = copy.deepcopy(timeline.project_settings["heading"])
    if "global_subtitle_style" in timeline.project_settings:
        state["global_subtitle_style"] = copy.deepcopy(timeline.project_settings["global_subtitle_style"])

    caption_track = timeline.track("caption")
    state["subtitles"] = [{
        "id": item.item_id, "start": seconds_json(item.timeline_start_us),
        "end": seconds_json(item.timeline_end_us), "text": item.text,
        "words": [{"word": word.word, "start": seconds_json(word.start_us), "end": seconds_json(word.end_us)} for word in item.words],
        "style": copy.deepcopy(item.style),
    } for item in caption_track.items]

    overlay_track = timeline.track("overlay")
    state["overlays"] = [{
        "id": item.item_id, "start": seconds_json(item.timeline_start_us),
        "end": seconds_json(item.timeline_end_us), **copy.deepcopy(item.properties),
    } for item in overlay_track.items]

    state.setdefault("audio", {})
    state["audio"].update({"voice_volume": 0.0, "bgm_file": None, "bgm_volume": 0.0})
    for item in timeline.track("audio").items:
        role = item.properties.get("role")
        if role == "voice":
            state["audio"]["voice_volume"] = float(item.properties.get("gain", 1.0))
        elif role == "bgm":
            asset = timeline.media.get(item.media_id)
            if asset:
                state["audio"]["bgm_file"] = asset.resolver_uri
            state["audio"]["bgm_volume"] = float(item.properties.get("gain", 0.0))
            state["audio"]["bgm_loop"] = bool(item.properties.get("loop", True))
            state["audio"]["bgm_start_offset"] = seconds_json(item.source_in_us or 0)
            state["audio"]["fade_in"] = seconds_json(int(item.properties.get("fade_in_us", 0)))
            state["audio"]["fade_out"] = seconds_json(int(item.properties.get("fade_out_us", 0)))
    return state


LEGACY_AUDIO_KEYS = ("voice_volume", "bgm_file", "bgm_volume", "bgm_loop", "bgm_start_offset", "fade_in", "fade_out")


def canonical_audio_requires_soundtrack(timeline: CanonicalTimeline, legacy_audio: Optional[Dict[str, Any]] = None) -> bool:
    """Coarse legacy controls cannot identify or preserve an authored audio graph."""
    if timeline.project_settings.get("audio_mix") is not None:
        return True
    if any(item.audio is not None for track in timeline.tracks for item in track.items):
        return True
    tracks = [track for track in timeline.tracks if track.kind == "audio"]
    if len(tracks) > 1:
        return True
    legacy_properties = {"role", "gain", "loop", "fade_in_us", "fade_out_us"}
    legacy_origin = Provenance(origin="legacy_adapter", reason="Projected from the pre-timeline project schema")
    for track in tracks:
        if track.muted:
            return True
        for item in track.items:
            asset = timeline.media.get(item.media_id)
            role = item.properties.get("role")
            required_properties = legacy_properties if role == "bgm" else {"role", "gain"}
            if (item.provenance != legacy_origin
                    or item.item_id != {"voice": "audio_voice_main", "bgm": "audio_bgm_main"}.get(role)
                    or (asset is not None and asset.audio_rights is not None)
                    or not item.enabled or item.metadata
                    or item.transform != Transform() or item.text or item.style or item.words or item.style_template_id
                    or set(item.properties) - legacy_properties
                    or not required_properties.issubset(item.properties)
                    or item.speed_num != 1 or item.speed_den != 1
                    or item.timeline_start_us != 0 or item.timeline_end_us != timeline.duration_us
                    or (role == "voice" and item.source_in_us != 0)):
                return True
            if legacy_audio is not None:
                if role == "voice":
                    if float(item.properties.get("gain", 1)) != float(legacy_audio.get("voice_volume", 1)):
                        return True
                elif (asset is None
                        or asset.resolver_uri != str(legacy_audio.get("bgm_file") or "").replace("\\", "/")
                        or float(item.properties.get("gain", 0)) != float(legacy_audio.get("bgm_volume", 0))
                        or bool(item.properties.get("loop", True)) != bool(legacy_audio.get("bgm_loop", True))
                        or item.source_in_us != seconds_to_us(legacy_audio.get("bgm_start_offset", 0))
                        or int(item.properties.get("fade_in_us", 0)) != seconds_to_us(legacy_audio.get("fade_in", 0))
                        or int(item.properties.get("fade_out_us", 0)) != seconds_to_us(legacy_audio.get("fade_out", 0))):
                    return True
    return False


def assert_legacy_audio_compatible(before: Dict[str, Any], after: Dict[str, Any]) -> None:
    """Reject unsupported inspector edits before any project/history publication.

    The saved legacy mirror is the comparison baseline. A typed envelope cannot
    be represented by a newly synthesized legacy fade or percentage.
    """
    if not before.get("canonical_timeline"):
        return
    if not canonical_audio_requires_soundtrack(legacy_state_to_timeline(before), before.get("audio", {})):
        return
    old_audio, new_audio = before.get("audio", {}), after.get("audio", {})
    changed = [key for key in LEGACY_AUDIO_KEYS if old_audio.get(key) != new_audio.get(key)]
    if changed:
        from .engine import PlanApplyError
        raise PlanApplyError(
            "This project's authored audio must be edited in Soundtrack; legacy audio controls cannot replace it",
            code="typed_audio_requires_soundtrack", details={"fields": changed},
        )


def merge_legacy_presentation(state: Dict[str, Any], *, authoritative_state: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Merge edits made by the existing UI into an embedded canonical timeline.

    Video topology remains authoritative. Captions, overlays and mix controls are
    still editable through the legacy inspector until those controls emit actions.
    """
    if not state.get("canonical_timeline"):
        return state
    if authoritative_state is not None:
        assert_legacy_audio_compatible(authoritative_state, state)
        from .write_safety import assert_legacy_caption_compatible
        assert_legacy_caption_compatible(authoritative_state, state)
    merged = copy.deepcopy(state)
    timeline = CanonicalTimeline.model_validate(merged["canonical_timeline"])
    legacy_copy = copy.deepcopy(merged)
    legacy_copy.pop("canonical_timeline", None)
    projected = legacy_state_to_timeline(legacy_copy)
    for kind in ("caption", "overlay"):
        field = "subtitles" if kind == "caption" else "overlays"
        if authoritative_state is not None and merged.get(field, []) == authoritative_state.get(field, []):
            continue
        existing = {item.item_id: item for item in timeline.track(kind).items}
        merged_items = []
        for item in projected.track(kind).items:
            previous = existing.get(item.item_id)
            if previous:
                fields = ("timeline_start_us", "timeline_end_us", "text", "words", "style") if kind == "caption" else ("timeline_start_us", "timeline_end_us", "properties")
                data = previous.model_dump()
                data.update({key: item.model_dump()[key] for key in fields})
                if kind == "overlay" and previous.properties.get("file") != item.properties.get("file"):
                    data["media_id"] = item.media_id
                item = TimelineItem.model_validate(data)
            if item.media_id in projected.media and item.media_id not in timeline.media:
                timeline.media[item.media_id] = projected.media[item.media_id]
            merged_items.append(item)
        timeline.track(kind).items = merged_items
    for field in ("heading", "global_subtitle_style"):
        if authoritative_state is None or merged.get(field, {}) != authoritative_state.get(field, {}):
            timeline.project_settings[field] = copy.deepcopy(merged.get(field, {}))
    # An unrelated/no-op save must not reconstruct audio or add synthetic assets.
    # Direct adapter callers without a saved baseline also preserve authored audio;
    # ProjectManager independently rejects any coarse change against its own state.
    audio_unchanged = authoritative_state is not None and all(
        state.get("audio", {}).get(key) == authoritative_state.get("audio", {}).get(key)
        for key in LEGACY_AUDIO_KEYS
    )
    saved_audio = authoritative_state.get("audio", {}) if authoritative_state is not None else None
    if authoritative_state is None or audio_unchanged or canonical_audio_requires_soundtrack(timeline, saved_audio):
        merged["canonical_timeline"] = timeline.model_dump(mode="json")
        return merged
    audio_track = timeline.track("audio")
    voice_gain = float(merged.get("audio", {}).get("voice_volume", 1.0))
    retained_voice = []
    for item in audio_track.items:
        if item.properties.get("role") == "voice":
            retained_voice.append(_copy_audio_gain(item, voice_gain))
    projected_bgm = [item for item in projected.track("audio").items if item.properties.get("role") == "bgm"]
    # An unrelated inspector save must not flatten canonical per-clip audio edits.
    presented = timeline_to_legacy_state(timeline, merged).get("audio", {})
    supplied = merged.get("audio", {})
    voice_changed = float(supplied.get("voice_volume", 1)) != float(presented.get("voice_volume", 1))
    bgm_keys = ("bgm_file", "bgm_volume", "bgm_loop", "bgm_start_offset", "fade_in", "fade_out")
    bgm_changed = any(supplied.get(key) != presented.get(key) for key in bgm_keys)
    if bgm_changed:
        # A simple legacy fade/level edit of the same recording keeps its real
        # registered identity/fingerprint; only an explicit file change chooses
        # a new asset. Authored graphs have already been excluded above.
        old_music = [item for item in audio_track.items if item.properties.get("role") == "bgm"]
        if len(old_music) == 1:
            original_asset = timeline.media.get(old_music[0].media_id)
            for index, item in enumerate(projected_bgm):
                projected_asset = projected.media.get(item.media_id)
                if original_asset is not None and projected_asset is not None and original_asset.resolver_uri == projected_asset.resolver_uri:
                    projected_bgm[index] = item.model_copy(update={"media_id": old_music[0].media_id})
        for item in projected_bgm:
            if item.media_id not in timeline.media:
                timeline.media[item.media_id] = projected.media[item.media_id]
    retained = [item for item in audio_track.items if item.properties.get("role") not in ("voice", "bgm")]
    voices = retained_voice if voice_changed else [item for item in audio_track.items if item.properties.get("role") == "voice"]
    music = projected_bgm if bgm_changed else [item for item in audio_track.items if item.properties.get("role") == "bgm"]
    audio_track.items = retained + voices + music
    timeline = CanonicalTimeline.model_validate(timeline.model_dump())
    merged["canonical_timeline"] = timeline.model_dump(mode="json")
    return merged


def _copy_audio_gain(item: TimelineItem, gain: float) -> TimelineItem:
    data = item.model_dump()
    data["properties"] = {**data.get("properties", {}), "gain": gain}
    return TimelineItem.model_validate(data)
