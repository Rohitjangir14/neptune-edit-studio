"""Bind existing full-source transcription results to one explicit video clip.

No ASR, project writer or timestamp alignment is implemented here. Complete
phrases map through the existing canonical affine clock; partial phrases stop.
"""
from __future__ import annotations

import copy
import math

from .adapters import legacy_state_to_timeline
from .caption_editing import CaptionEditError, make_source_binding, map_source_time
from .timebase import seconds_to_us


def transcription_target(state, clip_id=None):
    timeline = legacy_state_to_timeline(state)
    clips = [(track, item) for track in timeline.tracks if track.kind == 'video' and not track.muted
             for item in track.items if item.enabled]
    if len(clips) != 1:
        raise CaptionEditError('Transcription requires one enabled video clip; multi-source or empty timelines need an explicit alignment workflow.',
                               code='caption_source_ambiguous')
    track, clip = clips[0]
    if track.track_id != timeline.track('video').track_id:
        raise CaptionEditError('The selected source is outside the primary video renderer contract.', code='caption_source_unsupported')
    if clip_id is not None and clip_id != clip.item_id:
        raise CaptionEditError('The requested transcription clip is not the current single source.', code='caption_source_changed')
    if track.locked or clip.locked:
        raise CaptionEditError('The source clip or track is locked.', code='locked_target')
    caption_tracks = [candidate for candidate in timeline.tracks if candidate.kind == 'caption']
    if len(caption_tracks) != 1:
        raise CaptionEditError('Transcription requires one caption track.', code='caption_track_ambiguous')
    captions = caption_tracks[0]
    if captions.muted:
        raise CaptionEditError('Enable the caption track before generating captions.', code='caption_track_muted')
    if captions.locked or any(item.locked for item in captions.items):
        raise CaptionEditError('Existing caption locks protect transcription replacement.', code='locked_target')
    if any(item.metadata.get('caption_corrections_v1') for item in captions.items):
        raise CaptionEditError('Corrected captions are manual work. Remove them explicitly before generating replacement captions.',
                               code='caption_manual_protected')
    asset = timeline.media.get(clip.media_id)
    if asset is None or asset.has_audio is False:
        raise CaptionEditError('The selected source has no registered audio to transcribe.', code='caption_source_no_audio')
    return timeline, clip, asset


def _microseconds(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise CaptionEditError('Transcription timestamps must be finite nonnegative seconds.', code='caption_invalid_time')
    return seconds_to_us(value)


def map_transcription_phrases(timeline, clip, phrases, source_sha256):
    mapped = []
    outside = 0
    for phrase in phrases:
        if not isinstance(phrase, dict) or not isinstance(phrase.get('text'), str) or not phrase['text'].strip():
            raise CaptionEditError('Transcription returned an invalid caption phrase.', code='caption_invalid_text')
        start, end = _microseconds(phrase.get('start')), _microseconds(phrase.get('end'))
        if end <= start:
            raise CaptionEditError('Transcription returned an empty or reversed phrase interval.', code='caption_invalid_time')
        if end <= clip.source_in_us or start >= clip.source_out_us:
            outside += 1
            continue
        if start < clip.source_in_us or end > clip.source_out_us:
            raise CaptionEditError('A phrase crosses the source trim boundary; explicit word alignment is required.',
                                   code='caption_alignment_required')
        source_words = []
        output_words = []
        for word in phrase.get('words', []):
            if not isinstance(word, dict) or not isinstance(word.get('word'), str) or not word['word'].strip():
                raise CaptionEditError('Transcription returned an invalid word.', code='caption_invalid_text')
            ws, we = _microseconds(word.get('start')), _microseconds(word.get('end'))
            if we < ws or ws < start or we > end:
                raise CaptionEditError('Word alignment lies outside the source phrase.', code='caption_invalid_time')
            source_words.append({'start_us': ws, 'end_us': we})
            output_words.append({'word': word['word'], 'start_us': map_source_time(clip, ws),
                                 'end_us': map_source_time(clip, we)})
        if not output_words:
            raise CaptionEditError('Source-bound transcription requires actual timed words.', code='caption_alignment_required')
        output_start, output_end = map_source_time(clip, start), map_source_time(clip, end)
        if output_end <= output_start:
            raise CaptionEditError('Playback speed collapses this phrase interval; explicit alignment is required.',
                                   code='caption_alignment_required')
        proof = make_source_binding(timeline, clip, source_sha256, start, end, source_words)
        mapped.append({'item_id': phrase.get('id') or f'sub_{len(mapped) + 1:03d}',
                       'start_us': output_start, 'end_us': output_end, 'text': phrase['text'],
                       'words': output_words, 'style': copy.deepcopy(phrase.get('style', {})),
                       'metadata': {'caption_source_v1': proof}})
        from caption_recognition_evidence import RAW_KEY, KEY, bind
        if RAW_KEY in phrase:
            mapped[-1]['metadata'][KEY] = bind(phrase[RAW_KEY],
                [(word['word'], times['start_us'], times['end_us']) for word,times in zip(output_words,source_words)], source_sha256)
    if phrases and not mapped:
        raise CaptionEditError('No complete timed phrase is contained in the selected source range.', code='caption_alignment_required')
    return mapped, outside
