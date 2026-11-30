"""Compile explicit source routing into ordinary, reversible audio-item edits.

This is a proposal helper, not a writer or a mixer. Existing item enabled flags
are the persisted policy. Preserve never guesses which disabled items to revive.
"""
from .actions import EditAction, EditPlan
from .adapters import legacy_state_to_timeline
from .engine import PlanApplyError


def _has_nonzero_level(item, timeline):
    """Reject obvious silence; actual recording audibility still needs output QA."""
    if timeline.media[item.media_id].has_audio is False or float(item.properties.get("gain", 1)) == 0:
        return False
    points = item.audio.envelope if item.audio else []
    if not points:
        return True
    start, end = item.source_in_us, item.source_out_us
    if start < points[0].source_us and points[0].gain > 0:
        return True
    if end > points[-1].source_us and points[-1].gain > 0:
        return True
    return any(left.source_us < end and right.source_us > start and (left.gain > 0 or right.gain > 0)
               for left, right in zip(points, points[1:]))


def build_source_audio_policy_plan(state, source_audio_policy="music_only"):
    if source_audio_policy not in ("preserve", "music_only"):
        raise PlanApplyError("Unknown source-audio policy", code="invalid_parameter")
    timeline = legacy_state_to_timeline(state)
    plan = EditPlan(expected_revision=state.get("revision", 1), actions=[], origin="user",
                    summary=f"Explicit source-audio policy: {source_audio_policy}")
    if source_audio_policy == "preserve":
        return plan, []
    videos = {item.item_id: item for track in timeline.tracks if track.kind == "video" for item in track.items}
    camera_media = {item.media_id for item in videos.values()}
    candidates, blocked, music = [], [], []
    for track in timeline.tracks:
        if track.kind != "audio" or track.muted:
            continue
        for item in track.items:
            if not item.enabled:
                continue
            role = item.audio.role if item.audio else item.properties.get("role")
            if item.media_id not in camera_media and role == "bgm":
                if _has_nonzero_level(item, timeline):
                    music.append(item.item_id)
                continue
            linked = item.metadata.get("source_clip_id")
            if not linked and item.item_id.startswith("audio_"):
                linked = item.item_id[len("audio_"):]
            clip = videos.get(linked)
            source = clip is not None and item.media_id == clip.media_id
            if (not source or item.locked or track.locked or item.provenance.origin == "user"):
                blocked.append(item.item_id)
            else:
                candidates.append(item)
    if blocked:
        raise PlanApplyError(
            "Music-only routing would affect protected dialogue or unidentified audio. Review those items individually in Soundtrack.",
            code="source_audio_protected", details={"item_ids": blocked})
    if not music:
        raise PlanApplyError("Music-only routing requires an enabled soundtrack on an unmuted audio track.",
                             code="soundtrack_required")
    for item in candidates:
        plan.actions.append(EditAction(action_type="UPDATE_AUDIO_ITEM", target_ids=[item.item_id],
            parameters={"enabled": False}, origin="user",
            reason="Explicit music-only source-audio policy: bypass embedded camera audio; retain the selected soundtrack.",
            metadata={"source_audio_policy": "music_only", "media_id": item.media_id},
            evidence=[{"source_audio_item": item.item_id, "media_id": item.media_id}]))
    return plan, [item.item_id for item in candidates]
