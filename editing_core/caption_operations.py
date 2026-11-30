"""Explicit manual caption alignment, splitting and merging on canonical items.

No timestamp estimation, source selection, recognition or project writes. A
source-bound item stays bound to its original occurrence and original bytes.
"""
from __future__ import annotations

import copy
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from .caption_editing import (BINDING_KEY, CORRECTIONS_KEY, CaptionEditError,
                              make_source_binding, map_source_time, validate_caption_binding)
from .models import TimelineWord
from substile.src.text_core import join_words_for_display

EDIT_HISTORY = 'caption_edits_v1'


class AlignedWord(BaseModel):
    model_config = ConfigDict(extra='forbid')
    word: str = Field(min_length=1, max_length=240)
    start_us: StrictInt = Field(ge=0)
    end_us: StrictInt = Field(ge=0)


def _fail(message, code='invalid_caption_edit'):
    raise CaptionEditError(message, code=code)


def _targets(timeline, action, count):
    if action.origin.value != 'user':
        _fail('Alignment and structural caption edits require an explicit user action.', 'caption_manual_protected')
    if action.interval is not None or action.time_us is not None:
        _fail('Use the explicit caption edit parameters for time changes.')
    if len(action.target_ids) != count or len(set(action.target_ids)) != count:
        _fail(f'This operation requires {count} distinct caption identities.', 'invalid_target')
    found = []
    for identity in action.target_ids:
        try:
            track, item = timeline.item(identity)
        except KeyError:
            _fail('Selected caption was not found.', 'target_not_found')
        if track.kind != 'caption' or track.track_id != timeline.track('caption').track_id:
            _fail('Edit the primary rendered caption track; secondary-track rendering is not integrated.', 'caption_track_unsupported')
        if track.locked or item.locked:
            _fail('Caption or track is locked.', 'locked_target')
        if not item.enabled or track.muted:
            _fail('Enable the caption and its track before changing alignment.')
        validate_caption_binding(timeline, item)
        found.append((track, item))
    return found


def _metadata(item, timeline, action, operation, *, related=None):
    metadata = copy.deepcopy(item.metadata)
    history = metadata.setdefault(EDIT_HISTORY, [])
    if not isinstance(history, list):
        _fail('Existing caption edit history is malformed; it was preserved.')
    related_snapshot = None
    if related is not None:
        related_history = related.metadata.get(EDIT_HISTORY, [])
        if not isinstance(related_history, list):
            _fail('Related caption edit history is malformed; it was preserved.')
        for record in related_history:
            if record not in history:
                history.append(copy.deepcopy(record))
        related_snapshot = related.model_dump(mode='json')
        # Keep a flat union of lineage. Recursively embedding both copies after
        # every split/merge would double the saved audit payload each time.
        related_snapshot['metadata'].pop(EDIT_HISTORY, None)
        related_snapshot['metadata'].pop(CORRECTIONS_KEY, None)
    history.append({'action_id': action.action_id, 'operation': operation, 'origin': 'user',
                    'revision_before': timeline.project_revision,
                    'before': {'id': item.item_id, 'text': item.text,
                               'start_us': item.timeline_start_us, 'end_us': item.timeline_end_us,
                               'words': [w.model_dump() for w in item.words],
                               'source_binding': copy.deepcopy(item.metadata.get(BINDING_KEY))},
                    **({'related_caption': related_snapshot} if related_snapshot is not None else {})})
    # This existing flag also protects authored alignment/splits from ASR regeneration.
    corrections = metadata.setdefault(CORRECTIONS_KEY, [])
    if not isinstance(corrections, list):
        _fail('Existing caption correction history is malformed; it was preserved.')
    if related is not None:
        related_corrections = related.metadata.get(CORRECTIONS_KEY, [])
        if not isinstance(related_corrections, list):
            _fail('Related caption correction history is malformed; it was preserved.')
        for record in related_corrections:
            if record not in corrections:
                corrections.append(copy.deepcopy(record))
    corrections.append({'action_id': action.action_id, 'origin': 'user',
                        'operation': operation, 'revision_before': timeline.project_revision})
    return metadata


def _replace(track, identity, replacements):
    index = next(i for i, item in enumerate(track.items) if item.item_id == identity)
    track.items[index:index + 1] = replacements
    track.items.sort(key=lambda i: (i.timeline_start_us, i.item_id))


def _check_words(words, start, end):
    if type(start) is not int or type(end) is not int or start < 0 or end <= start:
        _fail('Provide a positive phrase interval in integer microseconds.')
    if not isinstance(words, list) or not 1 <= len(words) <= 200:
        _fail('Provide between 1 and 200 explicitly timed words; remove a caption with the existing Remove action.')
    parsed = [AlignedWord.model_validate(w) for w in words]
    previous = -1
    for word in parsed:
        if word.word != word.word.strip() or any(ch.isspace() for ch in word.word):
            _fail('Each word record must contain one non-empty token without whitespace.')
        if word.end_us < word.start_us or word.start_us < start or word.end_us > end or word.start_us < previous:
            _fail('Keep ordered word intervals inside the phrase; no clocks are repaired automatically.')
        previous = word.start_us
    return parsed


def revise(timeline, action):
    [(track, item)] = _targets(timeline, action, 1)
    required = {'words', 'start_us', 'end_us', 'time_domain', 'confirmed_against_audio'}
    if set(action.parameters) != required or action.parameters['confirmed_against_audio'] is not True:
        _fail('Explicitly confirm the supplied word/phrase times against the audio before applying.')
    params = action.parameters
    words = _check_words(params['words'], params['start_us'], params['end_us'])
    proof = validate_caption_binding(timeline, item)
    metadata = _metadata(item, timeline, action, 'revise_alignment')
    if proof:
        if params['time_domain'] != 'source_media_time':
            _fail('A bound caption requires the original source-media clock, not guessed output times.')
        clip = timeline.item(proof['clip_id'])[1]
        times = [{'start_us': w.start_us, 'end_us': w.end_us} for w in words]
        metadata[BINDING_KEY] = make_source_binding(timeline, clip, proof['source_sha256'], params['start_us'], params['end_us'], times)
        start, end = map_source_time(clip, params['start_us']), map_source_time(clip, params['end_us'])
        mapped = [TimelineWord(word=w.word, start_us=map_source_time(clip, w.start_us), end_us=map_source_time(clip, w.end_us)) for w in words]
        status = 'user_verified_source_times'
    else:
        if params['time_domain'] != 'output_timeline_time':
            _fail('An unbound legacy caption supports only explicit output-time edits; this does not create source proof.')
        start, end = params['start_us'], params['end_us']
        mapped = [TimelineWord(**w.model_dump()) for w in words]
        status = 'user_verified_output_times_source_unbound'
    if end <= start or end > timeline.duration_us:
        _fail('The revised phrase must fit the current output timeline.', 'invalid_time')
    if any(c.item_id != item.item_id and c.enabled and c.timeline_start_us < end and c.timeline_end_us > start for c in track.items):
        _fail('The revised caption overlaps another enabled caption; edit the neighboring phrases explicitly.', 'overlap')
    metadata['caption_alignment_review_v1'] = {'status': status, 'action_id': action.action_id,
        'verifier': 'explicit_user', 'automatic_alignment': False, 'recognition_accuracy_verified': False}
    replacement = item.model_copy(deep=True, update={'timeline_start_us': start, 'timeline_end_us': end,
        'words': mapped, 'text': join_words_for_display([w.word for w in mapped]), 'metadata': metadata})
    validate_caption_binding(timeline, replacement)
    _replace(track, item.item_id, [replacement])


def split(timeline, action):
    [(track, item)] = _targets(timeline, action, 1)
    if set(action.parameters) != {'after_word'} or type(action.parameters['after_word']) is not int:
        _fail('Choose the number of words to keep in the first caption.')
    cut = action.parameters['after_word']
    if not 0 < cut < len(item.words):
        _fail('Split between two existing timed words.')
    # Source-bound records validate this above; unbound records need the same checks.
    _check_words([w.model_dump() for w in item.words], item.timeline_start_us, item.timeline_end_us)
    left_words, right_words = item.words[:cut], item.words[cut:]
    if left_words[-1].end_us > right_words[0].start_us:
        _fail('Overlapping word clocks need explicit alignment before splitting.', 'caption_alignment_required')
    right_id = f'{item.item_id}_split_{action.action_id}'
    if any(c.item_id == right_id for t in timeline.tracks for c in t.items):
        _fail('The split caption identity already exists.', 'invalid_target')
    left = item.model_copy(deep=True, update={'timeline_end_us': left_words[-1].end_us,
        'words': copy.deepcopy(left_words), 'text': join_words_for_display([w.word for w in left_words]),
        'metadata': _metadata(item, timeline, action, 'split_left')})
    right = item.model_copy(deep=True, update={'item_id': right_id, 'timeline_start_us': right_words[0].start_us,
        'words': copy.deepcopy(right_words), 'text': join_words_for_display([w.word for w in right_words]),
        'metadata': _metadata(item, timeline, action, 'split_right')})
    proof = validate_caption_binding(timeline, item)
    if proof:
        clip = timeline.item(proof['clip_id'])[1]
        for part, source_words, start, end in (
            (left, proof['source_words'][:cut], proof['source_phrase_start_us'], proof['source_words'][cut - 1]['end_us']),
            (right, proof['source_words'][cut:], proof['source_words'][cut]['start_us'], proof['source_phrase_end_us'])):
            part.metadata[BINDING_KEY] = make_source_binding(timeline, clip, proof['source_sha256'], start, end, source_words)
            validate_caption_binding(timeline, part)
    if left.timeline_end_us <= left.timeline_start_us or right.timeline_end_us <= right.timeline_start_us:
        _fail('A split would collapse a phrase; provide explicit alignment instead.', 'caption_alignment_required')
    from caption_recognition_evidence import split_metadata
    split_metadata(item,left,right,cut)
    _replace(track, item.item_id, [left, right])


def merge(timeline, action):
    [(track, left), (other_track, right)] = _targets(timeline, action, 2)
    if action.parameters:
        _fail('Merge accepts only two ordered neighboring caption identities.')
    ordered = sorted(track.items, key=lambda i: (i.timeline_start_us, i.item_id))
    index = next(i for i, item in enumerate(ordered) if item.item_id == left.item_id)
    if track.track_id != other_track.track_id or index + 1 >= len(ordered) or ordered[index + 1].item_id != right.item_id:
        _fail('Select neighboring captions in timeline order.', 'invalid_target')
    if left.timeline_end_us > right.timeline_start_us:
        _fail('Overlapping phrases need explicit alignment before merging.', 'caption_alignment_required')
    for item in (left, right):
        _check_words([w.model_dump() for w in item.words], item.timeline_start_us, item.timeline_end_us)
    if (left.style, left.style_template_id, left.properties) != (right.style, right.style_template_id, right.properties):
        _fail('Caption treatments differ. Make their styles/properties consistent before merging.')
    if any(left.metadata.get(key) != right.metadata.get(key) for key in ('caption_kind', 'caption_speaker_v1', 'caption_language_v1')):
        _fail('Speaker, language or caption kind differs; preserve those meanings in separate captions.')
    if any(left.metadata.get('caption_accessibility_v1',{}).get(key)!=right.metadata.get('caption_accessibility_v1',{}).get(key)
           for key in ('kind','speaker','language')):
        _fail('Reviewed speaker, language or caption kind differs; preserve those meanings in separate captions.')
    a, b = validate_caption_binding(timeline, left), validate_caption_binding(timeline, right)
    if bool(a) != bool(b) or a and any(a[k] != b[k] for k in ('clip_id', 'media_id', 'resolver_uri', 'media_fingerprint', 'source_sha256')):
        _fail('Merge requires the same original source occurrence, or two unbound legacy captions.', 'caption_alignment_required')
    metadata = _metadata(left, timeline, action, 'merge', related=right)
    from caption_recognition_evidence import merge_metadata
    merge_metadata(left,right,metadata)
    if a:
        metadata[BINDING_KEY] = make_source_binding(timeline, timeline.item(a['clip_id'])[1], a['source_sha256'],
            a['source_phrase_start_us'], b['source_phrase_end_us'], a['source_words'] + b['source_words'])
    words = copy.deepcopy(left.words + right.words)
    replacement = left.model_copy(deep=True, update={'timeline_end_us': right.timeline_end_us,
        'words': words, 'text': join_words_for_display([w.word for w in words]), 'metadata': metadata})
    validate_caption_binding(timeline, replacement)
    track.items = [c for c in track.items if c.item_id != right.item_id]
    _replace(track, left.item_id, [replacement])
