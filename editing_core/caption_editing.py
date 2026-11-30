"""Bounded caption text correction and source proof validation.

This module does not align words, move captions, create sources or write projects.
Legacy captions remain output-timed when no historical source proof exists.
"""
from __future__ import annotations

import copy
import re
from typing import Callable, Optional

from substile.src.text_core import join_words_for_display


BINDING_KEY = "caption_source_v1"
CORRECTIONS_KEY = "caption_corrections_v1"
_BINDING_FIELDS = {
    "schema_version", "clip_id", "media_id", "resolver_uri", "media_fingerprint",
    "source_sha256", "source_phrase_start_us", "source_phrase_end_us", "source_words",
}


class CaptionEditError(ValueError):
    def __init__(self, message: str, *, code: str = "invalid_caption_correction"):
        super().__init__(message)
        self.code = code


def _clock(value, label: str) -> int:
    if type(value) is not int or value < 0:
        raise CaptionEditError(f"{label} must be a non-negative integer microsecond clock", code="caption_source_invalid")
    return value


def is_voice_source(clip) -> bool:
    """Match the existing mixer's voice role; looping beds cannot prove speech clocks."""
    from .audio_rendering import role_of
    return clip.item_type == 'audio' and role_of(clip) == 'voice' and not clip.properties.get('loop', False)


def map_source_time(clip, source_us: int) -> int:
    """The existing canonical affine mapping, including its closed end boundary."""
    _clock(source_us, "Source time")
    if ((clip.item_type != "video" and not is_voice_source(clip)) or not clip.enabled or clip.source_in_us is None
            or clip.source_out_us is None or not clip.source_in_us <= source_us <= clip.source_out_us):
        raise CaptionEditError("Caption source time is outside the selected enabled video/voice occurrence", code="caption_source_invalid")
    return clip.timeline_start_us + int(round((source_us - clip.source_in_us) * clip.speed_den / clip.speed_num))


def make_source_binding(timeline, clip, source_sha256: str, source_phrase_start_us: int,
                        source_phrase_end_us: int, source_words: list[dict]) -> dict:
    """Capture verified source clocks; callers supply the Runtime's actual SHA."""
    asset = timeline.media.get(clip.media_id)
    if asset is None:
        raise CaptionEditError("Caption source media is not registered", code="caption_source_invalid")
    proof = {
        "schema_version": 1, "clip_id": clip.item_id, "media_id": clip.media_id,
        "resolver_uri": asset.resolver_uri, "media_fingerprint": asset.fingerprint,
        "source_sha256": source_sha256,
        "source_phrase_start_us": source_phrase_start_us,
        "source_phrase_end_us": source_phrase_end_us,
        "source_words": copy.deepcopy(source_words),
    }
    _proof_records(proof)
    return proof


def _proof_records(proof: dict) -> tuple[int, int, list[dict]]:
    if not isinstance(proof, dict) or set(proof) != _BINDING_FIELDS or type(proof.get("schema_version")) is not int or proof["schema_version"] != 1:
        raise CaptionEditError("Caption source proof has an unsupported or incomplete schema", code="caption_source_invalid")
    for field in ("clip_id", "media_id", "resolver_uri", "media_fingerprint"):
        if not isinstance(proof[field], str) or not proof[field].strip():
            raise CaptionEditError(f"Caption source proof requires {field}", code="caption_source_invalid")
    if not isinstance(proof["source_sha256"], str) or not re.fullmatch(r"[a-f0-9]{64}", proof["source_sha256"]):
        raise CaptionEditError("Caption source proof requires the actual source SHA256", code="caption_source_invalid")
    start = _clock(proof["source_phrase_start_us"], "Source phrase start")
    end = _clock(proof["source_phrase_end_us"], "Source phrase end")
    records = proof["source_words"]
    if end <= start or not isinstance(records, list) or not records:
        raise CaptionEditError("Caption source proof requires a positive phrase and timed words", code="caption_source_invalid")
    previous = -1
    for record in records:
        if not isinstance(record, dict) or set(record) != {"start_us", "end_us"}:
            raise CaptionEditError("Caption source word proof supports time-only records", code="caption_source_invalid")
        ws = _clock(record["start_us"], "Source word start")
        we = _clock(record["end_us"], "Source word end")
        if we < ws or ws < previous or ws < start or we > end:
            raise CaptionEditError("Caption source words must be ordered within their original phrase", code="caption_source_invalid")
        previous = ws
    return start, end, records


def validate_caption_binding(timeline, caption) -> Optional[dict]:
    """Reject stale proof without choosing another clip or inventing a source."""
    if BINDING_KEY not in caption.metadata:
        return None
    proof = caption.metadata[BINDING_KEY]
    start, end, records = _proof_records(proof)
    try:
        track, clip = timeline.item(proof["clip_id"])
    except KeyError as exc:
        raise CaptionEditError("Caption's original source clip no longer exists", code="caption_source_invalid") from exc
    primary_video = track.kind == 'video' and track.track_id == timeline.track('video').track_id and clip.item_type == 'video'
    voice = track.kind == 'audio' and is_voice_source(clip)
    if (not (primary_video or voice) or track.muted or not clip.enabled or clip.media_id != proof["media_id"]):
        raise CaptionEditError("Caption's original source clip or media changed", code="caption_source_invalid")
    asset = timeline.media.get(proof["media_id"])
    if asset is None or asset.resolver_uri != proof["resolver_uri"] or asset.fingerprint != proof["media_fingerprint"] or (voice and asset.has_audio is False):
        raise CaptionEditError("Caption's registered source identity changed", code="caption_source_invalid")
    if end > asset.duration_us or clip.source_out_us > asset.duration_us:
        raise CaptionEditError("Caption source interval exceeds the registered recording duration", code="caption_source_invalid")
    if (map_source_time(clip, start), map_source_time(clip, end)) != (caption.timeline_start_us, caption.timeline_end_us):
        raise CaptionEditError("Caption source and output phrase mapping became stale", code="caption_source_invalid")
    if len(records) != len(caption.words):
        raise CaptionEditError("Caption source word alignment changed", code="caption_source_invalid")
    for record, word in zip(records, caption.words):
        if (map_source_time(clip, record["start_us"]), map_source_time(clip, record["end_us"])) != (word.start_us, word.end_us):
            raise CaptionEditError("Caption source and output word mapping became stale", code="caption_source_invalid")
    return proof


def validate_bound_captions(timeline) -> None:
    for track in timeline.tracks:
        if track.kind == "caption":
            for item in track.items:
                validate_caption_binding(timeline, item)


def validate_bound_media(timeline, resolve: Callable[[str], str], item_ids=None) -> None:
    """Verify current managed bytes using the existing source hashing contract."""
    from .provenance import content_sha256
    selected = None if item_ids is None else set(item_ids)
    checked = {}
    for track in timeline.tracks:
        if track.kind != "caption":
            continue
        for item in track.items:
            if selected is not None and item.item_id not in selected:
                continue
            proof = validate_caption_binding(timeline, item)
            if proof is None:
                continue
            try:
                uri = proof["resolver_uri"]
                if uri not in checked:
                    checked[uri] = content_sha256(resolve(uri))
            except (OSError, ValueError) as exc:
                raise CaptionEditError("Caption source bytes are unavailable; correction requires the original recording", code="caption_source_invalid") from exc
            if checked[uri] != proof["source_sha256"]:
                raise CaptionEditError("Caption source bytes changed; source timing requires fresh verification", code="caption_source_invalid")


def corrected_caption(timeline, caption, action):
    """Replace the text of the same timed word slots, with one atomic result."""
    if action.origin.value != "user":
        raise CaptionEditError("Caption word correction requires an explicit user action", code="caption_manual_protected")
    if action.interval is not None or action.time_us is not None or set(action.parameters) != {"words"}:
        raise CaptionEditError("Caption correction accepts only replacement words; timing and alignment edits are unsupported")
    replacements = action.parameters["words"]
    if not caption.words:
        raise CaptionEditError("This caption has no timed words; word correction requires verified word alignment", code="caption_words_required")
    if not isinstance(replacements, list) or len(replacements) != len(caption.words):
        raise CaptionEditError("Keep the same word count; insertion, deletion, splitting and merging require explicit alignment")
    for replacement, original in zip(replacements, caption.words):
        if not isinstance(replacement, str) or not replacement.strip():
            raise CaptionEditError("Each correction must retain a non-empty word record")
        # Historical records can carry surrounding/internal whitespace. An
        # unchanged slot is preserved verbatim; only a changed slot must be a
        # single token. Never normalize unrelated recorded word text.
        if replacement != original.word and (replacement != replacement.strip() or any(ch.isspace() for ch in replacement)):
            raise CaptionEditError("Each changed correction must replace one word token without whitespace")
    validate_caption_binding(timeline, caption)
    previous = -1
    for word in caption.words:
        if (word.start_us < caption.timeline_start_us or word.end_us > caption.timeline_end_us
                or word.end_us < word.start_us or word.start_us < previous):
            raise CaptionEditError("Existing word timing is not aligned within this phrase; correction does not repair timing")
        previous = word.start_us
    metadata = copy.deepcopy(caption.metadata)
    history = metadata.setdefault(CORRECTIONS_KEY, [])
    if not isinstance(history, list):
        raise CaptionEditError("Caption correction history is malformed; existing provenance was preserved")
    history.append({"action_id": action.action_id, "origin": "user", "revision_before": timeline.project_revision,
                    "text_before": caption.text, "text_after": join_words_for_display(replacements),
                    "words_before": [word.word for word in caption.words], "words_after": copy.deepcopy(replacements)})
    return caption.model_copy(deep=True, update={
        "text": join_words_for_display(replacements),
        "words": [word.model_copy(update={"word": replacement}) for word, replacement in zip(caption.words, replacements)],
        "metadata": metadata,
    })
