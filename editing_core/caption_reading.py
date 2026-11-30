"""Read-only local reading repair using canonical timed-word split/merge actions.

This does not recognize, rewrite, align, stretch or certify speech. Every
candidate must pass the existing selected-profile and native-geometry checks.
"""
from __future__ import annotations

from .actions import EditAction, EditPlan
from .adapters import legacy_state_to_timeline, timeline_to_legacy_state
from .caption_editing import validate_caption_binding
from .caption_operations import EDIT_HISTORY
from .caption_quality import PROFILES, _caption_geometry, inspect_text
from .engine import EditEngine
from .models import CanonicalTimeline
from .rendering import output_dimensions
from substile.src.text_core import join_words_for_display
from substile.src.grouping_core import is_punctuation_only

READING_CODES = frozenset({'caption_too_short', 'caption_too_long', 'reading_speed',
    'caption_line_count', 'caption_line_characters', 'caption_clipped', 'caption_layout_failed'})
POLICY = 'timed-word-reading-repair-v1'
MAX_CAPTIONS = 8
MAX_WORDS = 64
_WEAK_END = frozenset('a an the and or but to of in for with at और या कि का की के को से में पर'.split())


def _protected(track, item, timeline):
    if track.locked or item.locked or track.muted or not item.enabled:
        return 'The caption or track is locked, disabled or muted.'
    if any(key in item.metadata for key in ('caption_corrections_v1', EDIT_HISTORY,
        'caption_accessibility_v1', 'caption_alignment_review_v1')):
        return 'Existing manual words, alignment, structure or audio labels are protected; use the explicit editor.'
    if item.provenance.origin == 'user':
        # User-started recognition retains user action provenance. Only exact,
        # source-bound original records distinguish it from authored copy.
        from caption_recognition_evidence import review as recognition_review
        diagnostics = recognition_review(item, source_binding_valid=validate_caption_binding(timeline,item) is not None)
        if not diagnostics or diagnostics['status']!='exact_original_records':
            return 'User-authored captions are protected; use the explicit editor.'
    design = item.style.get('caption_design_v1', {})
    if design.get('manual_layout') or design.get('emphasis_word') is not None:
        return 'Reviewed manual layout or word emphasis is protected; use the explicit editor.'
    if item.metadata.get('caption_kind') == 'sound_event' or not item.words:
        return 'This is not a timed speech phrase.'
    if validate_caption_binding(timeline, item) is None:
        return 'Source-unbound timing needs audio review; no source proof is invented.'
    if join_words_for_display([w.word for w in item.words]) != item.text:
        return 'Caption text and timed words differ; review them explicitly first.'
    if any(w.end_us <= w.start_us or w.start_us < item.timeline_start_us or
        w.end_us > item.timeline_end_us for w in item.words):
        return 'Nonpositive or out-of-phrase word times need explicit alignment.'
    if any(a.end_us > b.start_us for a, b in zip(item.words, item.words[1:])):
        return 'Overlapping word times need explicit alignment.'
    return None


def _compatible(left, right, timeline):
    if not 0 <= right.timeline_start_us - left.timeline_end_us <= 500000:
        return False
    if (left.style, left.style_template_id, left.properties) != (right.style, right.style_template_id, right.properties):
        return False
    if any(left.metadata.get(k) != right.metadata.get(k) for k in
        ('caption_kind', 'caption_speaker_v1', 'caption_language_v1')):
        return False
    a, b = validate_caption_binding(timeline, left), validate_caption_binding(timeline, right)
    return bool(a and b) and all(a[k] == b[k] for k in
        ('clip_id', 'media_id', 'resolver_uri', 'media_fingerprint', 'source_sha256'))


def _partition(items, state, timeline, policy):
    words = [word for item in items for word in item.words]
    if any(a.end_us > b.start_us for a, b in zip(words, words[1:])):
        return None
    width, height = output_dimensions(timeline, state)
    original_breaks, count = set(), 0
    for item in items[:-1]:
        count += len(item.words); original_breaks.add(count)
    n = len(words)
    best = {0: (0.0, [])}
    for end in range(1, n + 1):
        for start in range(end - 1, -1, -1):
            a = items[0].timeline_start_us if start == 0 else words[start].start_us
            b = items[-1].timeline_end_us if end == n else words[end - 1].end_us
            duration = b - a
            if duration > policy['max_us']:
                break
            if start not in best or duration < policy['min_us']:
                continue
            part = words[start:end]
            if start and is_punctuation_only(part[0].word):
                continue
            text = join_words_for_display([w.word for w in part])
            if not any(char.isalnum() for char in text):
                continue
            if len(text.replace('\n', ' ')) * 1000000 > duration * policy['cps']:
                continue
            candidate = items[0].model_copy(update={'text': text, 'words': part,
                'timeline_start_us': a, 'timeline_end_us': b})
            try:
                lines, bounds = _caption_geometry(candidate, state.get('global_subtitle_style', {}), width, height)
            except (ValueError, OSError, TypeError):
                continue
            if (len(lines) > policy['lines'] or
                policy['line_chars'] and any(len(line) > policy['line_chars'] for line in lines) or
                any(x0 < 0 or y0 < 0 or x1 > width or y1 > height for x0, y0, x1, y1 in bounds)):
                continue
            # Light punctuation/pause boundary preference, not a language parser.
            penalty = 0.0
            if end < n:
                token = words[end - 1].word.rstrip('"\'”’)]}')
                gap = words[end].start_us - words[end - 1].end_us
                penalty = (0.0 if token.endswith(('.', '!', '?', '।', '॥')) else
                           .15 if token.endswith((',', ';', ':')) or gap >= 300000 else
                           .3 if end in original_breaks else 1.0)
                if token.casefold() in _WEAK_END:
                    penalty += 1.5
            score = best[start][0] + .1 + penalty
            if end not in best or score < best[end][0]:
                best[end] = (score, best[start][1] + [end - start])
    return best[n][1] if n in best else None


def reading_plan(state, target_id, profile='social_review'):
    """Return a proposal/candidate only; caller validates actual media and freshness."""
    if profile not in PROFILES:
        raise ValueError('Unknown caption reading profile')
    timeline = legacy_state_to_timeline(state)
    track, target = timeline.item(target_id)
    if track.kind != 'caption' or track.track_id != timeline.track('caption').track_id:
        raise ValueError('Select an actual primary rendered caption')
    before = inspect_text(state, profile)
    response = {'policy': POLICY, 'profile': profile, 'plan': None, 'applied': False,
        'captions_before': [], 'captions_after': [], 'removed_ids': [], 'text_review': before,
        'limits': ['Local review window: at most 8 compatible phrases / 64 words; no recognition, retiming or copy rewriting.',
                   'Word/source clocks remain unchanged; sentence spacing can change at phrase boundaries.',
                   'Punctuation/pause preferences are heuristics, not semantic or language qualification.',
                   'Sound-event delivery fragments and audible alignment need separate review.']}

    def abstain(reason):
        response['reason'] = reason
        return response, timeline

    if reason := _protected(track, target, timeline):
        return abstain(reason)
    if len(target.words) > MAX_WORDS:
        return abstain('This phrase exceeds the local review budget. Use an explicit split before requesting another reading repair.')
    ordered = sorted(track.items, key=lambda i: (i.timeline_start_us, i.item_id))
    index = ordered.index(target)
    left = right = index
    count = len(target.words)
    # Expand alternately around the requested phrase; barriers are never crossed.
    for _ in range(MAX_CAPTIONS - 1):
        choices = []
        if left > 0:
            choices.append(('left', ordered[left - 1], ordered[left - 1], ordered[left]))
        if right + 1 < len(ordered):
            choices.append(('right', ordered[right + 1], ordered[right], ordered[right + 1]))
        if (index - left) > (right - index):
            choices.reverse()
        added = False
        for side, item, a, b in choices:
            if count + len(item.words) > MAX_WORDS or _protected(track, item, timeline) or not _compatible(a, b, timeline):
                continue
            left -= side == 'left'; right += side == 'right'
            count += len(item.words); added = True; break
        if not added:
            break
    window = ordered[left:right + 1]
    identities = {i.item_id for i in window}
    response['captions_before'] = [i.model_dump(mode='json') for i in window]
    reading_before = [i for i in before['issues'] if i['target_id'] in identities and i['code'] in READING_CODES]
    if not reading_before:
        return abstain('The local phrases already pass these structural reading limits. No regrouping is proposed.')
    groups = _partition(window, state, timeline, PROFILES[profile])
    if groups is None:
        return abstain('No partition fits the selected reading limits with the existing clocks and layout. Review timing, caption layout or editorial pace explicitly; regrouping cannot guarantee a fix.')
    if groups == [len(i.words) for i in window]:
        return abstain('No different safe grouping improves the selected reading findings.')
    actions = []
    first_id = window[0].item_id
    for item in window[1:]:
        actions.append(EditAction(action_type='MERGE_CAPTIONS', target_ids=[first_id, item.item_id],
            origin='user', reason='Review adjacent same-source speech as one reading partition'))
    current = first_id
    for count in groups[:-1]:
        action = EditAction(action_type='SPLIT_CAPTION', target_ids=[current],
            parameters={'after_word': count}, origin='user', reason='Reviewed native-fit reading boundary using original timed words')
        actions.append(action)
        current = f'{current}_split_{action.action_id}'
    plan = EditPlan(project_id=str(state.get('project_id') or 'default_project'), expected_revision=state['revision'], origin='user',
        summary='Reviewed caption reading regrouping; original speech and word clocks retained', actions=actions,
        evidence=[{'policy': POLICY, 'profile': profile, 'original_caption_ids': sorted(identities)}])
    dry = EditEngine().dry_run(state, plan)
    if not dry['valid']:
        return abstain('The canonical editor rejected this candidate. Use the explicit caption editor; nothing changed.')
    candidate = CanonicalTimeline.model_validate(dry['timeline'])
    changed = {first_id} | {f'{a.target_ids[0]}_split_{a.action_id}' for a in actions if a.action_type.value == 'SPLIT_CAPTION'}
    after = inspect_text(timeline_to_legacy_state(candidate, state), profile)
    if any(i['target_id'] in changed and i['code'] in READING_CODES for i in after['issues']):
        return abstain('Final native review still reports reading problems; the candidate was withheld.')
    # Defense in depth: no speech token/word time or new error can be lost in compilation.
    final_items = sorted([i for i in candidate.track('caption').items if i.item_id in changed], key=lambda i:i.timeline_start_us)
    if [w for i in final_items for w in i.words] != [w for i in window for w in i.words]:
        raise ValueError('Reading candidate changed original timed words')
    if any(i['severity'] == 'error' and i['target_id'] in changed for i in after['issues']):
        return abstain('Final native review found an error; the candidate was withheld.')
    response.update(plan=plan.model_dump(mode='json'), captions_after=[i.model_dump(mode='json') for i in final_items],
        removed_ids=sorted(identities - changed), text_review=after, reading_findings_before=len(reading_before),
        reading_findings_after=0, reason='Every proposed phrase passes the selected structural reading and native-layout limits. Review the wording breaks and audio before applying.')
    return response, candidate
