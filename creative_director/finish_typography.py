"""The Reel coordinator's adapter to existing reviewed typography.

This does not design text automatically or provide another renderer. Preparation
is diagnostic only. The existing art-direction, every-frame readability,
protection/backbone and canonical EditPlan gates remain authoritative.
"""
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace

from editing_core.actions import EditPlan
from editing_core.adapters import legacy_state_to_timeline
from editing_core.engine import EditEngine
from editing_core.media import resolve_canonical_media
from editing_core.provenance import content_sha256, implementation_fingerprints, object_sha256
from typography_intelligence.art_direction import (
    exploration_path, load_exploration, prepare_exploration, structural_key,
)
from typography_intelligence.director import Alternative, Review, plan
from typography_intelligence.evidence import EvidenceStore

from .contracts import Actor

_POLICY = 'creative-director-reviewed-typography-1'
_NONFACTUAL_PURPOSES = {'hook', 'story', 'context', 'emphasis', 'cta'}


def _implementation() -> str:
    fingerprints = implementation_fingerprints()
    fingerprints['creative_director/finish_typography.py'] = content_sha256(__file__)
    return object_sha256(fingerprints)


def _binding(state, resolve):
    timeline = legacy_state_to_timeline(state)
    return {
        'revision': state['revision'],
        'timeline_sha256': object_sha256(timeline.model_dump(mode='json')),
        'source_sha256': {mid: content_sha256(resolve(a.resolver_uri))
                          for mid, a in sorted(timeline.media.items())},
        'implementation_sha256': _implementation(),
    }


def _store(root, binding, resolve):
    # EvidenceStore's historical job id does not include renderer implementation.
    # A namespace per exact code/font implementation preserves that API and
    # prevents reusing a picture extracted under different rendering code.
    return EvidenceStore(Path(root) / 'evidence' / binding['implementation_sha256'], resolve=resolve)


def _sources(timeline, alternative, item_ids, binding):
    if not isinstance(item_ids, list) or not item_ids or any(not isinstance(i, str) for i in item_ids):
        raise ValueError('Each typography alternative requires source_item_ids')
    if len(item_ids) != len(set(item_ids)):
        raise ValueError('Duplicate typography source item citation')
    video = timeline.track('video')
    active = [i for i in video.items if i.enabled and i.timeline_start_us < alternative.end_us
              and alternative.start_us < i.timeline_end_us]
    if video.muted or set(item_ids) != {i.item_id for i in active}:
        raise ValueError('Typography must cite every enabled source item touching its window')
    if not active:
        raise ValueError('Typography window has no source picture')
    # A missing picture interval cannot be justified by a citation to a different
    # part of the same source. This checks coverage, not semantic subject identity.
    cursor = alternative.start_us
    for item in sorted(active, key=lambda i: i.timeline_start_us):
        if item.timeline_start_us > cursor:
            raise ValueError('Typography window contains an uncited picture gap')
        cursor = max(cursor, item.timeline_end_us)
    if cursor < alternative.end_us:
        raise ValueError('Typography window exceeds its cited picture')
    rows = []
    for item in active:
        asset = timeline.media[item.media_id]
        start = max(alternative.start_us, item.timeline_start_us)
        end = min(alternative.end_us, item.timeline_end_us)
        mapping = [timeline.map_output_to_source(t) for t in (start, end - 1)]
        raw = item.model_dump(mode='json')
        rows.append({
            'item_id': item.item_id, 'media_id': item.media_id,
            'resolver_uri': asset.resolver_uri,
            'source_sha256': binding['source_sha256'][item.media_id],
            'output_interval_us': [start, end],
            'source_endpoint_us': [m['source_us'] for m in mapping],
            'canonical_clip_sha256': object_sha256(raw),
            'projection_sha256': object_sha256({
                'transform': raw['transform'],
                'framing_mode': raw.get('properties', {}).get('framing_mode', 'COVER'),
                'output_settings': timeline.output_settings,
            }),
            'color_sha256': object_sha256(raw.get('properties', {}).get('sequence_color')),
            'composition_effects_sha256': object_sha256(timeline.composition.model_dump(mode='json')),
        })
    return rows


def _alternatives(state, raw_alternatives, binding):
    if not isinstance(raw_alternatives, list) or not 1 <= len(raw_alternatives) <= 20:
        raise ValueError('Prepare 1..20 authored typography alternatives')
    timeline = legacy_state_to_timeline(state)
    parsed = []; citations = {}
    for raw in raw_alternatives:
        if not isinstance(raw, dict):
            raise ValueError('Typography alternatives must be structured authored designs')
        fields = copy.deepcopy(raw)
        item_ids = fields.pop('source_item_ids', None)
        alt = Alternative.model_validate(fields)
        if alt.alternative_id in citations:
            raise ValueError('Duplicate typography alternative id')
        if alt.copy_kind not in ('editorial_nonfactual', 'omit'):
            raise ValueError('Reel finishing adapter supports nonfactual theme copy or omission only')
        if alt.design and (alt.design.purpose not in _NONFACTUAL_PURPOSES or alt.design.lyric or alt.design.word_cues):
            raise ValueError('Factual, brand, offer, caption and lyric text need their separate verified workflow')
        if alt.start_us < 0 or alt.end_us > timeline.duration_us:
            raise ValueError('Typography window exceeds the canonical sequence')
        citations[alt.alternative_id] = _sources(timeline, alt, item_ids, binding)
        parsed.append(alt)
    groups = {(a.start_us, a.end_us) for a in parsed}
    for window in groups:
        candidates = [a for a in parsed if (a.start_us, a.end_us) == window]
        text = [a for a in candidates if a.design]
        if not any(a.design is None for a in candidates):
            raise ValueError('Each typography window requires an authored no-text alternative')
        if text and (len(text) < 2 or len({structural_key(a) for a in text}) < 2):
            raise ValueError('Typography needs two authored text ideas; style variants alone are insufficient')
    return parsed, citations


def _images(store, job, packet):
    rows = []
    for frame in job['frames']:
        path = store.path(job['job_id']) / frame['file']
        rows.append({'id': 'type_source_' + object_sha256([job['job_id'], frame['index']])[:24],
                     'kind': 'canonical_picture', 'path': str(path.resolve()),
                     'sha256': frame['sha256'], 'frame_index': frame['index'],
                     'output_us': frame['time_us'], 'width': job['width'], 'height': job['height']})
    for entry in packet['entries']:
        for sample in entry['samples']:
            path = exploration_path(store, job['job_id'], packet['exploration_id']) / sample['file']
            rows.append({'id': 'type_design_' + object_sha256([packet['exploration_id'], sample['file']])[:24],
                         'kind': 'typography_diagnostic', 'path': str(path.resolve()),
                         'sha256': sample['sha256'], 'frame_index': sample['index'],
                         'output_us': sample['time_us'], 'width': job['width'], 'height': job['height'],
                         'alternative_id': entry['alternative_id'], 'phase': sample['phase']})
    return rows


def _path(root, preparation_id):
    if not re.fullmatch('[a-f0-9]{64}', preparation_id):
        raise ValueError('Invalid typography preparation id')
    return Path(root) / 'preparations' / (preparation_id + '.json')


def prepare_typography_candidates(state, root, brief, alternatives, *, resolve=resolve_canonical_media):
    """Prepare real existing-engine diagnostics; never claims anyone saw them.

    Raw Alternative dictionaries add mandatory ``source_item_ids``. The caller
    supplies meaningfully distinct ideas. No names, lyrics or copy are invented.
    ``images`` is a hash-bound registry for the parent Director's normal image
    route; embedded legacy exploration URLs do not select the parent's store.
    """
    if not isinstance(brief, str) or not 10 <= len(brief) <= 3000:
        raise ValueError('A substantive creative brief is required')
    binding = _binding(state, resolve)
    authored, citations = _alternatives(state, alternatives, binding)
    languages = {a.design.language for a in authored if a.design}
    if len(languages) > 1:
        raise ValueError('One explicit supported language per typography preparation')
    language = next(iter(languages), 'en')
    store = _store(root, binding, resolve)
    intervals = sorted({(a.start_us, a.end_us) for a in authored})
    job = store.prepare(state, intervals, brief, language)
    # prepare_exploration only needs these diagnostic inputs. Creating a Review
    # here would fabricate its required inspected-frame claims, so do not do so.
    diagnostic = SimpleNamespace(job_id=job['job_id'], alternatives=authored)
    packet = prepare_exploration(state, store, diagnostic)
    if binding != _binding(state, resolve):
        raise ValueError('Typography candidate/source/implementation changed during preparation')
    images = _images(store, job, packet)
    record = {'policy': _POLICY, 'binding': binding, 'brief': brief,
              'job': job, 'exploration': packet,
              'alternatives': [a.model_dump(mode='json') for a in authored],
              'source_citations': citations, 'images': images,
              'requires_actual_inspection': True, 'human_acceptance': False,
              'copy_scope': 'Operator-attested nonfactual editorial theme; server cannot prove prose contains no factual implication.'}
    preparation_id = object_sha256(record)
    path = _path(root, preparation_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        fd, temp = tempfile.mkstemp(prefix='.type_prepare_', suffix='.json', dir=path.parent)
        try:
            with os.fdopen(fd, 'w', encoding='utf8') as f:
                json.dump({'record': record, 'sha256': preparation_id}, f, ensure_ascii=True, allow_nan=False)
            os.replace(temp, path)
        finally:
            if os.path.exists(temp): os.unlink(temp)
    return {'preparation_id': preparation_id, **record}


def compile_reviewed_typography(state, root, preparation_id, review, actor, *, resolve=resolve_canonical_media):
    """Return existing canonical text actions after genuine external inspection.

    This is a read-only plan operation. The parent Reel coordinator combines the
    actions in its final transaction. Human acceptance remains a separate act.
    """
    path = _path(root, preparation_id)
    envelope = json.loads(path.read_text(encoding='utf8'))
    record = envelope['record']
    if envelope.get('sha256') != preparation_id or object_sha256(record) != preparation_id:
        raise ValueError('Changed typography preparation record')
    if record['binding'] != _binding(state, resolve):
        raise ValueError('Stale typography preparation: candidate, source, projection/effect, revision or renderer/fonts changed')
    author = Actor.model_validate(actor)
    reviewed = Review.model_validate(review)
    if reviewed.job_id != record['job']['job_id']:
        raise ValueError('Typography critique cites a different prepared picture job')
    if [a.model_dump(mode='json') for a in reviewed.alternatives] != record['alternatives']:
        raise ValueError('Typography authored alternatives changed after diagnostic preparation')
    for image in record['images']:
        if content_sha256(image['path']) != image['sha256']:
            raise ValueError('Typography prepared image changed')
    store = _store(root, record['binding'], resolve)
    packet = load_exploration(state, store, reviewed.job_id, record['exploration']['exploration_id'])
    if packet != record['exploration']:
        raise ValueError('Typography diagnostic packet changed')
    result = plan(state, store, reviewed.model_dump(mode='json'), require_art_direction=True)
    for action in result['plan']['actions']:
        provenance = action['parameters']['layer'].setdefault('provenance', {})
        provenance['creative_director_finishing'] = {
            'policy': _POLICY, 'preparation_id': preparation_id,
            'candidate_binding_sha256': object_sha256(record['binding']),
            'source_citations_sha256': object_sha256(record['source_citations']),
            'author': author.model_dump(mode='json'), 'human_acceptance': False,
        }
    final = EditPlan.model_validate(result['plan'])
    check = EditEngine().validate(state, final)
    if not check['valid']:
        raise ValueError('Existing canonical engine rejected typography actions: ' + str(check))
    return {
        'plan': final.model_dump(mode='json'), 'report': result['report'],
        'binding': record['binding'], 'source_citations': record['source_citations'],
        'prepared_images_sha256': object_sha256(record['images']),
        'author': author.model_dump(mode='json'), 'human_acceptance': False,
        'selected_text_layers': len(final.actions),
        'omission': not bool(final.actions),
    }
