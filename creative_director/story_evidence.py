"""Content/PTS-bound source review packets and reviewed story validation.

This adapter prepares honest bounded image evidence and validates an externally
authored sequence. It neither understands action autonomously nor writes projects.
Ordered shots remain inputs to the existing canonical SelectsPlanBuilder. Evidence
PNG derivatives retain exact source PTS and declare their actual geometry; no
upscaling, generative reconstruction, temporal matte, or fabricated review occurs.
"""
import copy
from fractions import Fraction
import json
from pathlib import Path
import re
import time

import av
import cv2
import numpy as np

from editing_core import pts_decoder, source_clock
from editing_core.media import resolve_canonical_media
from editing_core.provenance import content_sha256, object_sha256
from editing_core.pts_decoder import PTSDecoder
from editing_core.source_clock import presentation_index, frame_at
from .story_contracts import EditorialStory, SourcePacketRequest

POLICY = 'director-reviewed-source-story-2'
_SHA = re.compile(r'^[a-f0-9]{64}$')


def implementation():
    """Bind the actual local decoder/helpers and libraries, not a version claim."""
    return object_sha256({
        'files': {Path(p).name: content_sha256(p) for p in
                  (__file__, Path(__file__).with_name('story_contracts.py'),
                   Path(__file__).with_name('reel_contracts.py'),
                   pts_decoder.__file__, source_clock.__file__)},
        'libraries': {'av': av.__version__, 'cv2': cv2.__version__, 'numpy': np.__version__},
    })


def _integer_us(stamp):
    exact = Fraction(stamp) * 1_000_000
    return (exact.numerator * 2 + exact.denominator) // (2 * exact.denominator)


def _stable(packet):
    return {k: v for k, v in packet.items()
            if k not in ('manifest_sha256', 'cache_hit', 'invocation')}


def _check_packet(packet, directory=None):
    if packet.get('manifest_sha256') != object_sha256(_stable(packet)):
        raise ValueError('Source review manifest changed')
    if not _SHA.fullmatch(packet.get('packet_id', '')):
        raise ValueError('Invalid source review packet identity')
    identity = packet['identity']
    if packet['packet_id'] != object_sha256(identity) or packet['request'] != identity['request']:
        raise ValueError('Source review request identity changed')
    if (packet['source_sha256'] != identity['source_sha256']
            or packet['source']['fingerprint'] != packet['source_sha256']
            or packet['source']['media_id'] != identity['media_id']):
        raise ValueError('Source review original identity changed')
    folder = Path(directory or packet['directory']).resolve()
    if folder.name != packet['packet_id']:
        raise ValueError('Source packet directory does not match its identity')
    if len(packet['frames']) != len(identity['source_indices']):
        raise ValueError('Source review indexed frame coverage changed')
    for row, index, stamp in zip(packet['frames'], identity['source_indices'], identity['source_pts']):
        if (row['source_frame_index'] != index
                or [row['source_pts_num'], row['source_pts_den']] != stamp
                or row['source_pts_us'] != _integer_us(Fraction(*stamp))
                or row['source_us'] != row['source_pts_us']
                or row['id'] != 's_' + object_sha256([packet['packet_id'], index])[:24]
                or packet['images'].get(row['id']) != row):
            raise ValueError('Source review exact frame identity changed')
        path = Path(row['path']).resolve()
        if path.parent != folder or path.name != row['id'] + '.png':
            raise ValueError('Source packet image is outside the exact review directory')
        if content_sha256(path) != row['sha256']:
            raise ValueError('Source review image changed')
    return packet


def load_packet(root, packet_id):
    """Load one exact confined packet; completed pixel hashes remain immutable."""
    if not _SHA.fullmatch(packet_id):
        raise ValueError('Invalid source review packet identity')
    folder = Path(root).resolve() / packet_id
    packet = json.loads((folder / 'packet.json').read_text(encoding='utf8'))
    if packet.get('packet_id') != packet_id or Path(packet['directory']).resolve() != folder:
        raise ValueError('Source review packet path changed')
    return _check_packet(packet, folder)


def prepare_packet(source, request, root):
    """Decode a bounded original-source packet, or reuse exact verified pixels.

    `source` is an already registered MediaAsset dict. Its immutable fingerprint
    and metadata bound this request. Timing records use the existing source PTS
    index, not requested milliseconds or estimated FPS. Cold and cache-hit timings
    are separated in `invocation`; stored `performance` describes actual creation.
    """
    started = time.perf_counter()
    request = SourcePacketRequest.model_validate(request)
    source = source.model_dump(mode='json') if hasattr(source, 'model_dump') else source
    if source['media_id'] != request.media_id:
        raise ValueError('Source packet media identity differs from registered source')
    if not _SHA.fullmatch(source.get('fingerprint', '')):
        raise ValueError('Registered original requires an actual SHA256 fingerprint')
    if request.end_us > source['duration_us']:
        raise ValueError('Source packet exceeds registered original duration')
    path = Path(resolve_canonical_media(source['resolver_uri'])).resolve()
    hashing = time.perf_counter()
    digest = content_sha256(path)
    hash_seconds = time.perf_counter() - hashing
    if digest != source['fingerprint']:
        raise ValueError('Original source bytes changed')
    indexing = time.perf_counter()
    stamps = presentation_index(str(path))
    if len(stamps) < 2:
        raise ValueError('Temporal source review needs at least two distinct source frames')
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        actual_duration = (Fraction(stream.duration) * stream.time_base
                           if stream.duration is not None else
                           Fraction(container.duration, av.time_base)
                           if container.duration is not None else None)
    if actual_duration is None or request.end_us > _integer_us(actual_duration):
        raise ValueError('Source packet exceeds actual probed video duration')
    wanted = [request.start_us + ((request.end_us - request.start_us - 1) * i
               // (request.sample_count - 1)) for i in range(request.sample_count)]
    selected = {}
    for us in wanted:
        selected.setdefault(frame_at(stamps, us), []).append(us)
    if len(selected) < 2:
        raise ValueError('Requested interval contains fewer than two distinct source frames')
    helper = implementation()
    identity = {'policy': POLICY, 'implementation': helper,
                'source_sha256': digest, 'media_id': source['media_id'],
                'resolver_uri': source['resolver_uri'],
                'request': request.model_dump(mode='json'),
                'source_indices': list(selected),
                'source_pts': [[stamps[i].numerator, stamps[i].denominator] for i in selected]}
    packet_id = object_sha256(identity)
    folder = Path(root).resolve() / packet_id
    index_seconds = time.perf_counter() - indexing
    if (folder / 'packet.json').is_file():
        packet = load_packet(root, packet_id)
        if packet['identity'] != identity:
            raise ValueError('Source packet cache identity changed')
        return {**packet, 'cache_hit': True,
                'invocation': {'wall_seconds': time.perf_counter() - started,
                               'hash_seconds': hash_seconds, 'index_seconds': index_seconds,
                               'decoded_frames': 0, 'seeks': 0}}
    folder.mkdir(parents=True, exist_ok=True)
    decoder = PTSDecoder(str(path), stamps)
    decode_started = time.perf_counter()
    frames = []
    try:
        for index, requests in selected.items():
            pixels = decoder.read(index)
            native_h, native_w = pixels.shape[:2]
            factor = min(1., request.max_side / max(native_h, native_w))
            if factor < 1:
                pixels = cv2.resize(pixels, (max(1, round(native_w * factor)),
                                             max(1, round(native_h * factor))),
                                    interpolation=cv2.INTER_AREA)
            image_id = 's_' + object_sha256([packet_id, index])[:24]
            image_path = folder / (image_id + '.png')
            if not cv2.imwrite(str(image_path), pixels):
                raise RuntimeError('Could not encode original-source review pixels')
            stamp = stamps[index]
            frames.append({'id': image_id, 'path': str(image_path),
                           'sha256': content_sha256(image_path),
                           'media_id': source['media_id'], 'source_sha256': digest,
                           'requested_source_us': requests,
                           'source_frame_index': index, 'source_pts_us': _integer_us(stamp),
                           'source_us': _integer_us(stamp),
                           'source_pts_num': stamp.numerator, 'source_pts_den': stamp.denominator,
                           'width': pixels.shape[1], 'height': pixels.shape[0],
                           'native_width': native_w, 'native_height': native_h,
                           'view': 'Exact original source frame; bounded PNG derivative'})
        counts = {'decoded_frames': decoder.decoded, 'seeks': decoder.seeks}
    finally:
        decoder.close()
    decode_seconds = time.perf_counter() - decode_started
    if content_sha256(path) != digest:
        raise ValueError('Original source changed during evidence preparation')
    packet = {'packet_id': packet_id, 'identity': identity,
              'policy': POLICY, 'implementation': helper,
              'source': copy.deepcopy(source), 'source_sha256': digest,
              'directory': str(folder), 'request': request.model_dump(mode='json'),
              'frames': frames, 'images': {row['id']: row for row in frames},
              'coverage': {'requested_start_us': request.start_us,
                           'requested_end_us': request.end_us,
                           'distinct_frames': len(frames),
                           'resolved_first_pts_us': frames[0]['source_pts_us'],
                           'resolved_last_pts_us': frames[-1]['source_pts_us'],
                           'basis': 'Timestamped samples; gaps are not continuously inspected',
                           'continuous_review': False},
              'limitations': ['Sampled observations do not establish a complete action or exact apex between samples',
                              'No automated identity, causality, emotion, tracking, matte or hearing judgment',
                              'Existing PTSDecoder display rotation and BT601 conversion are reused; this is not a source grade'],
              'performance': {'wall_seconds': time.perf_counter() - started,
                              'hash_seconds': hash_seconds, 'index_seconds': index_seconds,
                              'decode_seconds': decode_seconds, **counts}}
    packet['manifest_sha256'] = object_sha256(packet)
    temporary = folder / 'packet.tmp'
    temporary.write_text(json.dumps(packet, allow_nan=False), encoding='utf8')
    temporary.replace(folder / 'packet.json')
    return {**packet, 'cache_hit': False,
            'invocation': {'wall_seconds': time.perf_counter() - started,
                           'hash_seconds': hash_seconds, 'index_seconds': index_seconds, **counts}}


def validate_story(story, sources, packets):
    """Return canonical-compiler inputs plus an exact, honest source/output audit.

    All selected moments need sampled beginning/middle/end coverage. This verifies
    *coverage*, not the truth of arbitrary descriptive text or whole-action review.
    `continuous_review` remains an explicit actor attestation; the service must
    expose source playback to enable it. No autonomous provider calls occur here.
    """
    story = EditorialStory.model_validate(story)
    sources = [s.model_dump(mode='json') if hasattr(s, 'model_dump') else s for s in sources]
    assets = {a['media_id']: a for a in sources}
    if len(assets) != len(sources):
        raise ValueError('Registered story source identities must be unique')
    packets = packets if isinstance(packets, dict) else {p['packet_id']: p for p in packets}
    moments = {m.moment_id: m for m in story.moments}
    checked = {}
    current_implementation = implementation()

    def cited(ids, media_id):
        found = []
        for pid in ids:
            if pid not in packets:
                raise ValueError('Story cites an unknown source review packet')
            packet = packets[pid]
            if packet['packet_id'] != pid or packet['source']['media_id'] != media_id:
                raise ValueError('Story packet belongs to a different source')
            asset = assets.get(media_id)
            if not asset or packet['source_sha256'] != asset['fingerprint']:
                raise ValueError('Story packet original identity changed')
            if packet['implementation'] != current_implementation:
                raise ValueError('Story source-evidence implementation changed; prepare current pixels')
            if pid not in checked:
                _check_packet(packet)
                checked[pid] = packet
            found.append(packet)
        return found

    shots, mapping = [], []
    cursor = 0
    for mid in story.order:
        moment = moments[mid]
        asset = assets.get(moment.media_id)
        if not asset or moment.end_us > asset['duration_us']:
            raise ValueError('Reviewed moment is outside the registered original source')
        rows = cited(moment.packet_ids, moment.media_id)
        frames = {f['id']: f for p in rows for f in p['frames']}
        duration = moment.end_us - moment.start_us
        if duration < 500_000:
            raise ValueError('Reviewed shot is too short for the existing bounded Reel scope')
        tolerance = max(1, duration // 10)
        relevant = [f for f in frames.values()
                    if moment.start_us - tolerance <= f['source_pts_us'] < moment.end_us]
        stamps = {f['source_pts_us'] for f in relevant}
        if len(stamps) < 2 or not (
            any(abs(t - moment.start_us) <= tolerance for t in stamps)
            and any(abs(t - (moment.start_us + duration // 2)) <= max(1, duration // 4) for t in stamps)
            and any(moment.end_us - tolerance <= t < moment.end_us for t in stamps)
        ):
            raise ValueError('Reviewed moment needs distinct sampled beginning, middle and ending coverage')
        for fact in moment.observed:
            if any(i not in frames or frames[i] not in relevant for i in fact.image_ids):
                raise ValueError('Visible fact cites a frame outside its reviewed source moment')
            if fact.temporal and len({frames[i]['source_pts_us'] for i in fact.image_ids}) < 2:
                raise ValueError('Temporal fact needs distinct timestamped source frames')
        image_ids = sorted({i for fact in moment.observed for i in fact.image_ids}
                           | {f['id'] for f in relevant})
        # Existing ReelShot admits <=20 citations. The coverage audit retains all
        # frames, while compiled shots use bounded evenly spaced exact evidence.
        if len(image_ids) > 20:
            sorted_ids = sorted(image_ids, key=lambda i: (frames[i]['source_pts_us'], i))
            image_ids = [sorted_ids[i * (len(sorted_ids) - 1) // 19] for i in range(20)]
        shot = {'media_id': moment.media_id, 'start_us': moment.start_us,
                'end_us': moment.end_us, 'image_ids': image_ids,
                'reason': moment.interpretation, 'framing_mode': moment.framing_mode, 'color': None}
        if moment.transform is not None:
            shot['transform'] = moment.transform.model_dump(mode='json')
        shots.append(shot)
        mapping.append({'moment_id': mid, 'media_id': moment.media_id,
                        'source_in_us': moment.start_us, 'source_out_us': moment.end_us,
                        'output_start_us': cursor, 'output_end_us': cursor + duration,
                        'packet_ids': moment.packet_ids, 'role': moment.role,
                        'continuous_review': moment.continuous_review,
                        'review_assessment': moment.review_assessment})
        cursor += duration
    if not 5_000_000 <= cursor <= 60_000_000:
        raise ValueError('Reviewed candidate duration must be five to sixty seconds')
    selected_sources = {m.media_id for m in story.moments}
    if set(assets) - selected_sources != {o.media_id for o in story.omissions}:
        raise ValueError('Record exactly every unused original source omission')
    for omission in story.omissions:
        cited(omission.packet_ids, omission.media_id)
    rejection_audit = []
    for rejection in story.rejected_moments:
        asset = assets.get(rejection.media_id)
        if not asset or rejection.end_us > asset['duration_us']:
            raise ValueError('Rejected moment is outside the registered original source')
        if any(m.media_id == rejection.media_id and m.start_us < rejection.end_us
               and m.end_us > rejection.start_us for m in story.moments):
            raise ValueError('Rejected source interval intersects a selected moment')
        rows = cited(rejection.packet_ids, rejection.media_id)
        frames = {f['id']: f for p in rows for f in p['frames']}
        duration = rejection.end_us - rejection.start_us
        tolerance = max(1, duration // 10)
        relevant = [f for f in frames.values()
                    if rejection.start_us - tolerance <= f['source_pts_us'] < rejection.end_us]
        stamps = {f['source_pts_us'] for f in relevant}
        if len(stamps) < 2 or not (
            any(abs(t - rejection.start_us) <= tolerance for t in stamps)
            and any(abs(t - (rejection.start_us + duration // 2)) <= max(1, duration // 4) for t in stamps)
            and any(rejection.end_us - tolerance <= t < rejection.end_us for t in stamps)
        ):
            raise ValueError('Rejected moment needs distinct sampled beginning, middle and ending coverage')
        for fact in rejection.observed:
            if any(i not in frames or frames[i] not in relevant for i in fact.image_ids):
                raise ValueError('Rejected visible fact cites a frame outside its reviewed source interval')
            if fact.temporal and len({frames[i]['source_pts_us'] for i in fact.image_ids}) < 2:
                raise ValueError('Rejected temporal fact needs distinct timestamped source frames')
        rejection_audit.append({**rejection.model_dump(mode='json'),
                                'actor': story.actor.model_dump(mode='json'),
                                'sampled_source_pts_us': sorted(stamps),
                                'basis': 'Cited sampled observation and authored editorial rejection; no autonomous judgment'})
    for relation in story.relationships:
        left, right = moments[relation.from_moment_id], moments[relation.to_moment_id]
        if not set(relation.packet_ids) <= set(left.packet_ids + right.packet_ids):
            raise ValueError('Relationship cites evidence outside its adjacent moments')
        if not (set(relation.packet_ids) & set(left.packet_ids)
                and set(relation.packet_ids) & set(right.packet_ids)):
            raise ValueError('Relationship must cite reviewed packets from both adjacent moments')
        if relation.kind == 'same_source_continuity' and not (
            left.media_id == right.media_id and left.end_us == right.start_us
        ):
            raise ValueError('Source continuity requires the same original and contiguous source bounds')
    # Fresh source bytes, independently of mutable cache metadata or operator text.
    for media_id in (selected_sources | {o.media_id for o in story.omissions if o.packet_ids}
                     | {m.media_id for m in story.rejected_moments}):
        asset = assets[media_id]
        if content_sha256(resolve_canonical_media(asset['resolver_uri'])) != asset['fingerprint']:
            raise ValueError('Story original source bytes changed')
    return {'shots': shots, 'mapping': mapping, 'total_duration_us': cursor,
            'rejection_audit': rejection_audit,
            'story': story.model_dump(mode='json'),
            'provenance': {'policy': POLICY, 'actor': story.actor.model_dump(mode='json'),
                           'sampled_packets': sorted(checked),
                           'rejected_moments': rejection_audit,
                           'continuous_review_basis': 'Explicit operator attestation, never inferred from still samples',
                           'autonomous_creative_calls': 0, 'human_acceptance': False}}
