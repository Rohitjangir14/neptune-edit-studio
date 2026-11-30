"""Occurrence-aware sequence coordination over the existing recognition service.

Complete timed words may be selected from a cut-crossing phrase. A word cut in
half is rejected, never clamped or assigned invented timestamps.
"""
from __future__ import annotations

import copy
import hashlib
import math
from .adapters import legacy_state_to_timeline
from .actions import EditAction, EditPlan
from .caption_editing import CaptionEditError, is_voice_source
from .caption_transcription import _microseconds, map_transcription_phrases
from .engine import EditEngine
from .media import resolve_canonical_media
from substile.src.text_core import join_words_for_display


def sequence_targets(state, clip_ids=None, *, source_scope='primary_video'):
    timeline = legacy_state_to_timeline(state)
    if source_scope not in ('primary_video', 'audio_voice'):
        raise CaptionEditError('Choose primary video or explicitly selected voice audio.', code='caption_source_unsupported')
    if source_scope == 'audio_voice':
        if (not isinstance(clip_ids, list) or not clip_ids or any(not isinstance(i,str) or not i for i in clip_ids)
                or len(set(clip_ids)) != len(clip_ids)):
            raise CaptionEditError('Select distinct voice audio occurrences explicitly.', code='caption_source_ambiguous')
        available = {i.item_id: (t,i) for t in timeline.tracks if t.kind == 'audio' and not t.muted
                     for i in t.items if i.enabled and is_voice_source(i)}
        if any(i not in available for i in clip_ids):
            raise CaptionEditError('A selected voice occurrence is missing, disabled, muted, looping or no longer voice audio.', code='caption_source_changed')
        selected = [available[i] for i in clip_ids]
        if any(t.locked or i.locked for t,i in selected):
            raise CaptionEditError('Source clips/track are locked.', code='locked_target')
        clips = [i for _,i in selected]
        for clip in clips:
            try: gain=float(clip.properties.get('gain',1))
            except (TypeError,ValueError): gain=float('nan')
            if not math.isfinite(gain) or gain == 0 or (clip.audio and clip.audio.envelope and all(p.gain==0 for p in clip.audio.envelope)):
                raise CaptionEditError('Selected voice audio has zero or invalid mix gain; review it before generation.', code='caption_source_no_audio')
    else:
        clips = _primary_clips(timeline, clip_ids)
    if len(clips) > 100:
        raise CaptionEditError('Review at most 100 source occurrences per caption sequence job.', code='caption_source_unsupported')
    _caption_replacement_target(timeline)
    targets, silent = [], []
    for clip in clips:
        asset = timeline.media.get(clip.media_id)
        if asset is None:
            raise CaptionEditError('A selected source is not registered.', code='caption_source_invalid')
        if source_scope == 'audio_voice' and (clip.source_out_us > asset.duration_us or clip.timeline_end_us > timeline.duration_us):
            raise CaptionEditError('Voice source bounds exceed the registered recording/edit duration.', code='caption_source_invalid')
        if asset.has_audio is False:
            silent.append(clip.item_id)
        else:
            targets.append((clip, asset))
    if not targets:
        raise CaptionEditError('No selected source has registered audio to transcribe.', code='caption_source_no_audio')
    return timeline, targets, silent


def _primary_clips(timeline, clip_ids):
    primary = timeline.track('video')
    if any(t.kind == 'video' and t.track_id != primary.track_id and not t.muted and any(i.enabled for i in t.items) for t in timeline.tracks):
        raise CaptionEditError('Secondary video tracks need an explicit audio/render mapping.', code='caption_source_unsupported')
    if primary.muted:
        raise CaptionEditError('Enable the primary source track before generating captions.', code='caption_source_no_audio')
    clips = [i for i in primary.items if i.enabled]
    if clip_ids is not None:
        if not isinstance(clip_ids, list) or not clip_ids or len(set(clip_ids)) != len(clip_ids):
            raise CaptionEditError('Select distinct enabled clip occurrences.', code='caption_source_ambiguous')
        if set(clip_ids) != {i.item_id for i in clips}:
            raise CaptionEditError('Full-edit generation must include every enabled primary clip occurrence.', code='caption_source_changed')
    if primary.locked or any(i.locked for i in clips):
        raise CaptionEditError('Source clips/track are locked.', code='locked_target')
    return clips


def _caption_replacement_target(timeline):
    caption_tracks = [t for t in timeline.tracks if t.kind == 'caption']
    if len(caption_tracks) != 1:
        raise CaptionEditError('Sequence generation requires one rendered caption track.', code='caption_track_ambiguous')
    captions = caption_tracks[0]
    if captions.muted:
        raise CaptionEditError('Enable the caption track before generating captions.', code='caption_track_muted')
    if captions.locked or any(i.locked for i in captions.items):
        raise CaptionEditError('Caption locks protect generation replacement.', code='locked_target')
    if any(i.metadata.get('caption_corrections_v1') or i.metadata.get('caption_edits_v1') or i.metadata.get('caption_accessibility_v1') for i in captions.items):
        raise CaptionEditError('Manual caption edits are protected. Remove them explicitly before regeneration.', code='caption_manual_protected')


def map_occurrence(timeline, clip, phrases, source_sha256):
    prepared, omitted = [], 0
    for index, phrase in enumerate(phrases):
        if not isinstance(phrase, dict):
            raise CaptionEditError('Recognition returned an invalid phrase.', code='caption_invalid_text')
        start, end = _microseconds(phrase.get('start')), _microseconds(phrase.get('end'))
        if end <= start:
            raise CaptionEditError('Recognition phrase interval is invalid.', code='caption_invalid_time')
        if end <= clip.source_in_us or start >= clip.source_out_us:
            omitted += 1
            continue
        words = phrase.get('words')
        if not isinstance(words, list) or not words:
            raise CaptionEditError('Actual timed words are required across source cuts.', code='caption_alignment_required')
        selected = []
        previous = -1
        for word in words:
            if not isinstance(word, dict) or not isinstance(word.get('word'), str) or not word['word'].strip():
                raise CaptionEditError('Recognition word is invalid.', code='caption_invalid_text')
            a, b = _microseconds(word.get('start')), _microseconds(word.get('end'))
            if b < a or a < start or b > end or a < previous:
                raise CaptionEditError('Recognition words must be ordered inside their source phrase.', code='caption_invalid_time')
            previous = a
            if b <= clip.source_in_us or a >= clip.source_out_us:
                continue
            if a < clip.source_in_us or b > clip.source_out_us:
                raise CaptionEditError('A source cut crosses a spoken word. Review that cut/alignment before caption generation.', code='caption_alignment_required')
            selected.append(copy.deepcopy(word))
        if not selected:
            omitted += 1
            continue
        whole = clip.source_in_us <= start and end <= clip.source_out_us
        part = copy.deepcopy(phrase)
        part.update(words=selected, text=join_words_for_display([w['word'] for w in selected]),
                    start=phrase['start'] if whole else selected[0]['start'],
                    end=phrase['end'] if whole else selected[-1]['end'])
        identity = hashlib.sha256(f'{clip.item_id}:{index}:{start}:{end}'.encode('utf-8')).hexdigest()[:24]
        part['id'] = 'caption_seq_' + identity
        prepared.append(part)
    if not prepared:
        return [], omitted
    mapped, outside = map_transcription_phrases(timeline, clip, prepared, source_sha256)
    return mapped, omitted + outside


def generate_sequence_job(manager, job, runtime, recognize, grouping_signature, *, model_size, language, clip_ids, source_scope='primary_video'):
    """Reuse source Futures, then publish one normal revision-bound EditPlan."""
    before = manager.get_state()
    if before['revision'] != job.project_revision:
        job.metadata['conflict'] = 'stale_revision'
        job.set_completed(message='Project changed before sequence transcription; no captions replaced.')
        return 'stale_revision'
    timeline, targets, silent = sequence_targets(before, clip_ids, source_scope=source_scope)
    mapped, source_evidence = [], []
    for index, (clip, asset) in enumerate(targets):
        if job.is_cancelled():
            return 'cancelled'
        job.update_progress(5 + round(index / len(targets) * 80), f'Transcribing source occurrence {index + 1}/{len(targets)}')
        path = resolve_canonical_media(asset.resolver_uri)
        analysis = runtime.source_future('transcription', path,
            {'model': model_size, 'language': language, 'device': 'cpu', 'compute_type': 'int8', 'caption_grouping': grouping_signature},
            lambda path=path: recognize(path, model_size=model_size, language=language)).result()
        phrases = analysis['result'].get('phrases', [])
        if job.is_cancelled():
            return 'cancelled'
        items, outside = map_occurrence(timeline, clip, phrases, analysis['source_sha256'])
        mapped.extend(items)
        source_evidence.append({'clip_id': clip.item_id, 'media_id': clip.media_id,
            'source_sha256': analysis['source_sha256'], 'source_in_us': clip.source_in_us,
            'source_out_us': clip.source_out_us, 'captions': len(items), 'outside_phrases': outside,
            'performance': {k: v for k, v in analysis.items() if k != 'result'}})
    job.metadata['caption_sequence'] = {'source_scope':source_scope, 'occurrences': source_evidence, 'silent_clip_ids': silent,
        'partial_phrase_policy': 'select_complete_existing_words; reject_cut_words', 'captions': len(mapped)}
    current = manager.get_state()
    if current['revision'] != before['revision']:
        job.metadata.update(conflict='stale_revision', mapped_captions=mapped)
        job.set_completed(message='Sequence transcription finished for an older revision; existing captions preserved.')
        return 'stale_revision'
    sequence_targets(current, clip_ids, source_scope=source_scope)
    if not mapped:
        job.complete_with(lambda: None, message='No speech captions found in the selected source excerpts; existing captions preserved.')
        return 'no_speech'
    ordered = sorted(mapped, key=lambda item: (item['start_us'], item['item_id']))
    if any(a['end_us'] > b['start_us'] for a, b in zip(ordered, ordered[1:])):
        raise CaptionEditError('Overlapping speech phrases need explicit speaker/alignment review before generation.', code='caption_alignment_required')
    actions = [EditAction(action_type='REMOVE_ITEM', target_ids=[i.item_id], origin='user') for i in timeline.track('caption').items]
    for item in mapped:
        actions.append(EditAction(action_type='ADD_CAPTION', origin='user',
            interval={'start_us': item['start_us'], 'end_us': item['end_us']}, parameters={
                'item_id': item['item_id'], 'text': item['text'], 'words': item['words'],
                'style': item['style'], 'metadata': item['metadata']}))
    plan = EditPlan(expected_revision=before['revision'], actions=actions, origin='user',
                    summary=f'Generate {len(mapped)} source-bound captions for {len(targets)} source occurrences')
    job.metadata['caption_sequence']['plan_id'] = plan.plan_id
    published = job.complete_with(lambda: EditEngine().apply_plan(manager, plan),
        message=f'Generated {len(mapped)} source-bound captions across {len(targets)} source occurrences.')
    return 'published' if published else 'cancelled'
