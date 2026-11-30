"""Bounded motion proofs of the real canonical picture at global output times.

This adapter does not rebase a project, invent a compositor or grant an apply
receipt. The owning Director supervises its process and performs project gates.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import time
import uuid
import wave
from fractions import Fraction
from pathlib import Path

import av

from editing_core.media import resolve_canonical_media
from editing_core.provenance import content_sha256, object_sha256
from editing_core.rendering import output_dimensions
from editing_core.timebase import FRAME_POLICY, output_frame_count, output_frame_time_us
from ffmpeg_runtime import ffmpeg_executable
from hw_encoder import build_rawvideo_pipe_cmd
from performance_pipeline.runtime import Runtime

POLICY = 'director-global-window-proof-1'
_CACHE_BYTES = 256 * 1024 * 1024
_CACHE_ENTRIES = 64


def _round(value):
    return (2 * value.numerator + value.denominator) // (2 * value.denominator)


def _indices(timeline, start_us, end_us):
    if isinstance(start_us, bool) or isinstance(end_us, bool) or not isinstance(start_us, int) or not isinstance(end_us, int):
        raise ValueError('Local motion interval requires integer microseconds')
    if start_us < 0 or end_us <= start_us or end_us > timeline.duration_us or end_us - start_us > 15_000_000:
        raise ValueError('Local motion interval must be inside the candidate and at most fifteen seconds')
    count = output_frame_count(timeline.duration_us, timeline.fps_num, timeline.fps_den)
    # Ceiling boundaries on the canonical quantized CFR clock, not float FPS.
    def ceiling(stamp):
        lo, hi = 0, count
        while lo < hi:
            middle = (lo + hi) // 2
            if output_frame_time_us(middle, timeline.fps_num, timeline.fps_den) < stamp:
                lo = middle + 1
            else:
                hi = middle
        return lo
    first, stop = ceiling(start_us), ceiling(end_us)
    if stop - first < 2:
        raise ValueError('Local motion proof requires at least two canonical frames')
    return list(range(first, stop))


def _supported(state):
    heading = state.get('heading') or {}
    has_heading = bool(heading.get('title') or heading.get('subtitle'))
    if (state.get('color_grading') or {}).get('enabled'):
        raise ValueError('Local motion proof does not support legacy post-composition global grading')
    if state.get('subtitles') or state.get('overlays') or (has_heading and heading.get('enabled', has_heading)):
        raise ValueError('Local motion proof requires canonical composition; legacy headings/subtitles/overlays are unsupported')


def _implementation(runtime):
    folder = Path(__file__).resolve().parent
    # New Director adapters also participate, even though the frozen Runtime's
    # fingerprint intentionally covers only its existing execution packages.
    files = {p.name: content_sha256(p) for p in sorted(folder.glob('*.py'))}
    return object_sha256({'runtime': runtime.implementation, 'director': files,
                          'av_version': av.__version__, 'policy': POLICY})


def _identity(state):
    value = copy.deepcopy(state)
    value.pop('revision', None)
    value.pop('last_modified', None)
    value.get('canonical_timeline', {}).pop('project_revision', None)
    return value


def _fresh(runtime, snapshot, implementation):
    if not runtime.valid_media(snapshot):
        raise ValueError('Local motion proof source/dependency bytes changed; unpublished')
    if _implementation(runtime) != implementation:
        raise ValueError('Local motion proof implementation changed; unpublished')


def _seal(path, record):
    data = json.dumps({'record': record, 'sha256': object_sha256(record)},
                      sort_keys=True, allow_nan=False).encode('utf8')
    stage = path.parent / ('.receipt_' + uuid.uuid4().hex + '.tmp')
    try:
        with stage.open('xb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(stage, path)
    finally:
        stage.unlink(missing_ok=True)


def _load(folder, recipe, key):
    try:
        envelope = json.loads((folder / 'receipt.json').read_text(encoding='utf8'))
        record = envelope['record']
        if envelope['sha256'] != object_sha256(record) or record['recipe_sha256'] != key or record['recipe'] != recipe:
            raise ValueError('manifest identity')
        if content_sha256(folder / 'window.mp4') != record['window_sha256']:
            raise ValueError('movie bytes')
        return record
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError('Local motion preview cache corrupt; exact artifact rejected') from exc


def _decode_check(path, record):
    expected_rate = Fraction(record['fps_num'], record['fps_den'])
    frames = 0
    with av.open(str(path)) as container:
        video = container.streams.video
        audio = container.streams.audio
        if len(video) != 1 or bool(audio) != record['audio']['included']:
            raise ValueError('Local motion artifact stream layout changed')
        stream = video[0]
        if (stream.width, stream.height) != (record['width'], record['height']) or stream.average_rate != expected_rate:
            raise ValueError('Local motion artifact geometry/FPS changed')
        origin = None
        for frame in container.decode(stream):
            if frame.pts is None:
                raise ValueError('Local motion artifact has missing PTS')
            stamp = Fraction(frame.pts) * frame.time_base
            if origin is None:
                origin = stamp
            if stamp - origin != Fraction(frames, 1) / expected_rate:
                raise ValueError('Local motion artifact has a noncanonical CFR clock')
            frames += 1
        if frames != record['frame_count']:
            raise ValueError('Local motion artifact frame count changed')
    samples = 0
    if record['audio']['included']:
        with av.open(str(path)) as container:
            stream = container.streams.audio[0]
            if stream.codec_context.sample_rate != 48000 or len(stream.codec_context.layout.channels) != 2:
                raise ValueError('Local motion artifact audio profile changed')
            for frame in container.decode(stream):
                samples += frame.samples
        if samples < record['audio']['sample_count']:
            raise ValueError('Local motion artifact audio is truncated')
    return {'decoded_frames': frames, 'decoded_audio_samples': samples,
            'clock': 'segment CFR; exact global indices retained in receipt',
            'audio_padding': 'AAC decode may contain end padding; exact pre-codec slice is separately bound'}


def _audio_slice(runtime, snapshot, indices, directory):
    started = time.perf_counter()
    master = runtime.audio_future(snapshot).result(timeout=900)
    if not master:
        return None, {'included': False, 'requested': True, 'policy': 'Canonical full master has no audible tracks',
                      'master_prepare_seconds': time.perf_counter() - started}
    timeline = snapshot['timeline']
    with wave.open(io.BytesIO(master), 'rb') as stream:
        rate, channels, width = stream.getframerate(), stream.getnchannels(), stream.getsampwidth()
        if (rate, channels, width) != (48000, 2, 2):
            raise ValueError('Canonical full audio master requires 48k stereo PCM16 for a local slice')
        full_samples = _round(Fraction(output_frame_count(timeline.duration_us, timeline.fps_num, timeline.fps_den)
                                       * timeline.fps_den * rate, timeline.fps_num))
        if stream.getnframes() != full_samples:
            raise ValueError('Canonical full audio master clock differs from the complete candidate')
        start = _round(Fraction(indices[0] * timeline.fps_den * rate, timeline.fps_num))
        end = _round(Fraction((indices[-1] + 1) * timeline.fps_den * rate, timeline.fps_num))
        stream.setpos(start)
        pcm = stream.readframes(end - start)
        if len(pcm) != (end - start) * channels * width:
            raise ValueError('Canonical full audio master slice is incomplete')
    path = directory / 'segment.wav'
    with wave.open(str(path), 'wb') as stream:
        stream.setnchannels(channels)
        stream.setsampwidth(width)
        stream.setframerate(rate)
        stream.writeframes(pcm)
    return path, {'included': True, 'requested': True, 'policy': 'Exact sample slice of the canonical FULL master; no independent segment normalization',
                  'sample_rate': rate, 'channels': channels, 'sample_start': start, 'sample_end': end,
                  'sample_count': end - start, 'rounding': 'half-up on exact global CFR sample clock',
                  'master_sha256': hashlib.sha256(master).hexdigest(), 'pcm_sha256': hashlib.sha256(pcm).hexdigest(),
                  'master_prepare_seconds': time.perf_counter() - started}


def _encode(reader, timeline, indices, path):
    command, encoder = build_rawvideo_pipe_cmd(str(path), reader.width, reader.height,
                                               Fraction(timeline.fps_num, timeline.fps_den))
    mapping = []
    started = time.perf_counter()
    pipe_wait = 0.
    with path.with_suffix('.encoder.log').open('wb') as log:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log)
        try:
            for local, index in enumerate(indices):
                stamp = output_frame_time_us(index, timeline.fps_num, timeline.fps_den)
                frame = reader.read(stamp)
                if frame is None or frame.shape != (reader.height, reader.width, 3):
                    raise ValueError('Canonical local motion pixels unavailable')
                raw = frame.tobytes()
                begin = time.perf_counter()
                process.stdin.write(raw)
                pipe_wait += time.perf_counter() - begin
                mapping.append({'segment_frame_index': local, 'global_frame_index': index,
                                'output_us': stamp, 'segment_time_us': output_frame_time_us(local, timeline.fps_num, timeline.fps_den),
                                'source_mapping': timeline.map_output_to_source(stamp), 'raw_bgr_sha256': hashlib.sha256(raw).hexdigest()})
            process.stdin.close()
            if process.wait(timeout=180):
                raise RuntimeError('Local motion encoder failed; no original fallback: ' + path.with_suffix('.encoder.log').read_text(errors='replace')[-2000:])
        finally:
            if process.stdin and not process.stdin.closed:
                process.stdin.close()
            if process.poll() is None:
                process.kill()
                process.wait()
    return mapping, {'encoder': encoder, 'encode_and_reader_seconds': time.perf_counter() - started,
                     'encode_pipe_wait_seconds': pipe_wait}


def _copy_atomic(source, destination, expected_sha256, validate):
    stage = destination.parent / ('.window_' + uuid.uuid4().hex + destination.suffix)
    try:
        with source.open('rb') as incoming, stage.open('xb') as outgoing:
            shutil.copyfileobj(incoming, outgoing, 1024 * 1024)
            outgoing.flush()
            os.fsync(outgoing.fileno())
        if content_sha256(stage) != expected_sha256:
            raise ValueError('Local motion artifact changed during publication')
        validate()
        os.replace(stage, destination)
    finally:
        stage.unlink(missing_ok=True)


def _prune(root, keep):
    # Only this adapter's complete two-file artifact folders are eligible.
    rows = []
    for folder in root.iterdir():
        if folder.is_symlink() or not folder.is_dir() or not re.fullmatch('[a-f0-9]{64}', folder.name):
            continue
        files = list(folder.iterdir())
        if {p.name for p in files} != {'window.mp4', 'receipt.json'} or any(p.is_symlink() or not p.is_file() for p in files):
            continue
        rows.append((folder.stat().st_mtime_ns, folder, sum(p.stat().st_size for p in files)))
    size = sum(r[2] for r in rows)
    count = len(rows)
    for _, folder, length in sorted(rows):
        if size <= _CACHE_BYTES and count <= _CACHE_ENTRIES:
            break
        if folder == keep:
            continue
        if not folder.resolve().is_relative_to(root.resolve()):
            raise ValueError('Local motion cache retention target escaped its root')
        (folder / 'window.mp4').unlink()
        (folder / 'receipt.json').unlink()
        folder.rmdir()
        size -= length
        count -= 1


def render_window(state, start_us, end_us, directory, runtime_root, max_side=640, include_audio=False):
    """Render a reviewed interval without changing the candidate or its clocks.

    A local receipt is evidence only. Canonical apply still needs the Director's
    complete candidate/movie receipt and current revision/source/lock checks.
    """
    started = time.perf_counter()
    _supported(state)
    if isinstance(max_side, bool) or not isinstance(max_side, int) or not 64 <= max_side <= 1080:
        raise ValueError('Local motion max_side must be an integer from64 through1080')
    if not isinstance(include_audio, bool):
        raise ValueError('Local motion include_audio must be explicit boolean')
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    runtime = Runtime(runtime_root, resolve=resolve_canonical_media, gpu=True)
    work = None
    reader = None
    try:
        snapshot = runtime.snapshot(state)
        timeline = snapshot['timeline']
        indices = _indices(timeline, start_us, end_us)
        for mid, asset in timeline.media.items():
            if asset.fingerprint and asset.fingerprint != snapshot['media'][mid]:
                raise ValueError('Local motion source bytes differ from registered identity')
        implementation = _implementation(runtime)
        width, height = output_dimensions(timeline, state)
        factor = min(1, max_side / max(width, height))
        width, height = max(2, round(width * factor / 2) * 2), max(2, round(height * factor / 2) * 2)
        recipe = {'policy': POLICY, 'frame_policy': FRAME_POLICY, 'candidate': _identity(state),
                  'dependencies': snapshot['media'], 'implementation': implementation,
                  'global_frame_indices': indices, 'requested_interval_us': [start_us, end_us],
                  'width': width, 'height': height, 'include_audio': include_audio,
                  'gpu_requested': runtime.gpu.enabled, 'encoding': 'existing hw_encoder automatic selection'}
        key = object_sha256(recipe)
        cache_root = Path(runtime_root).resolve() / 'local_previews'
        if directory.is_relative_to(cache_root):
            raise ValueError('Local motion delivery directory must be outside its immutable cache')
        cache_root.mkdir(parents=True, exist_ok=True)
        cached = cache_root / key
        hit = cached.exists()
        if hit:
            record = _load(cached, recipe, key)
            validation = _decode_check(cached / 'window.mp4', record)
        else:
            work = cache_root / ('.window_' + uuid.uuid4().hex)
            work.mkdir()
            audio_file, audio = _audio_slice(runtime, snapshot, indices, work) if include_audio else (None, {'included': False, 'requested': False, 'policy': 'Explicitly silent local motion proof; no audio judgment'})
            reader = runtime.reader(snapshot, width, height)
            mapping, encode_metrics = _encode(reader, timeline, indices, work / 'picture.mp4')
            finished_reader, reader = reader, None
            finished_reader.release()
            metrics = {**encode_metrics, 'frames_computed': finished_reader.computed, 'base_frames_computed': finished_reader.base_computed,
                       'frame_cache_admitted': finished_reader.persist, 'reader_seconds': finished_reader.seconds,
                       'components': {k: finished_reader.timings.get(k, 0.) + finished_reader.reader.timings.get(k, 0.) for k in
                                      ('decode_seconds', 'transform_seconds', 'color_seconds', 'cache_read_seconds', 'cache_write_seconds', 'composition_seconds')},
                       'decoders': finished_reader.reader.decoder_stats, 'gpu': runtime.gpu.status()}
            if audio_file:
                duration = Fraction(len(indices) * timeline.fps_den, timeline.fps_num)
                command = [ffmpeg_executable(), '-v', 'error', '-y', '-i', str(work / 'picture.mp4'), '-i', str(audio_file),
                           '-map', '0:v:0', '-map', '1:a:0', '-c:v', 'copy', '-c:a', 'aac', '-ar', '48000', '-ac', '2',
                           '-t', format(float(duration), '.12f'), str(work / 'window.mp4')]
                begin = time.perf_counter()
                result = subprocess.run(command, capture_output=True, timeout=180)
                if result.returncode:
                    raise RuntimeError('Local motion audio mux failed: ' + result.stderr.decode(errors='replace')[-2000:])
                metrics['audio_mux_seconds'] = time.perf_counter() - begin
            else:
                os.replace(work / 'picture.mp4', work / 'window.mp4')
            record = {'policy': POLICY, 'recipe': recipe, 'recipe_sha256': key,
                      'window_sha256': content_sha256(work / 'window.mp4'),
                      'frame_count': len(indices), 'global_frame_indices': indices,
                      'output_times_us': [r['output_us'] for r in mapping], 'segment_frame_map': mapping,
                      'fps_num': timeline.fps_num, 'fps_den': timeline.fps_den,
                      'width': width, 'height': height, 'audio': audio, 'render_metrics': metrics,
                      'dependencies': snapshot['media'], 'implementation': implementation,
                      'acceptance': 'Local evidence only; full candidate review required for apply/export',
                      'human_acceptance': False}
            validation = _decode_check(work / 'window.mp4', record)
            record['decode_validation'] = validation
            _fresh(runtime, snapshot, implementation)
            _seal(work / 'receipt.json', record)
            for path in list(work.iterdir()):
                if path.name not in ('window.mp4', 'receipt.json'):
                    path.unlink()
            try:
                os.rename(work, cached)
                work = None
            except FileExistsError:
                record = _load(cached, recipe, key)
        _fresh(runtime, snapshot, implementation)
        _copy_atomic(cached / 'window.mp4', directory / 'window.mp4', record['window_sha256'],
                     lambda: _fresh(runtime, snapshot, implementation))
        metrics = {'wall_seconds': time.perf_counter() - started, 'cache_hit': hit,
                   'frames_computed': 0 if hit else record['render_metrics']['frames_computed'],
                   'base_frames_computed': 0 if hit else record['render_metrics']['base_frames_computed']}
        receipt = {k: v for k, v in record.items() if k != 'recipe'}
        receipt.update(video_file=str(directory / 'window.mp4'), cache_hit=hit,
                       candidate_revision=snapshot['revision'], candidate_sha256=object_sha256(snapshot['state']),
                       metrics=metrics, decode_validation=validation)
        receipt['receipt_sha256'] = object_sha256(receipt)
        _seal(directory / 'receipt.json', receipt)
        _prune(cache_root, cached)
        return receipt
    finally:
        try:
            if reader is not None:
                reader.release()
        finally:
            try:
                runtime.close()
            finally:
                if work is not None and work.exists():
                    # Only this function's own random staging directory is removed.
                    for path in work.iterdir():
                        if path.is_file() and not path.is_symlink():
                            path.unlink()
                    work.rmdir()
