"""Smart Chunking Whisper AI Transcription Service for AI Video Studio.
Splits audio at natural silence pauses near ~30-35s, transcribes with large-v3/medium models,
automatically offsets & merges timestamps, and reports detailed per-chunk progress.
"""
import os
import sys
import re
import json
import time
import subprocess
from owned_process import run as owned_run
import tempfile
import threading
import hashlib
import math
from pathlib import Path
from ffmpeg_runtime import ffmpeg_executable
from faster_whisper import WhisperModel
from substile.src import grouping_core as caption_grouping
from caption_recognition_evidence import (Context as RecognitionContext,
    RAW_KEY as RECOGNITION_KEY, digest as recognition_digest, score as recognition_score, raw_evidence)

sys.stdout.reconfigure(encoding='utf-8')

# Keep the legacy single-status service bounded. Its worker runs independently
# of visual preview, while unique scratch directories also protect direct calls.
_TRANSCRIPTION_LOCK = threading.Lock()
_MODEL = None
_MODEL_SIZE = None

# Global transcription status
transcribe_state = {
    "status": "idle", # idle, processing, completed, failed
    "progress": 0,
    "message": "Ready",
    "current_chunk": 0,
    "total_chunks": 0,
    "chunks_info": []
}

def get_audio_duration(video_or_audio_path):
    # Use the installed decoder instead of treating an unavailable ffprobe
    # executable as a zero-duration song. A failed probe must remain an error.
    import av
    with av.open(video_or_audio_path) as container:
        if container.duration is not None:
            return float(container.duration / av.time_base)
        durations = [float(s.duration * s.time_base) for s in container.streams if s.duration is not None]
        if durations:return max(durations)
    raise RuntimeError('Cannot determine transcription source duration')

def find_smart_silence_splits(audio_path, target_chunk_sec=32.0, min_chunk_sec=22.0, max_chunk_sec=38.0, noise_db="-28dB", min_silence=0.25):
    """Finds natural speech pause split points near ~30-35 seconds."""
    total_dur = get_audio_duration(audio_path)
    if total_dur <= max_chunk_sec:
        return [(0.0, total_dur)]

    # Detect silences with FFmpeg
    detect_cmd = [
        ffmpeg_executable(), "-i", audio_path,
        "-af", f"silencedetect=noise={noise_db}:d={min_silence}",
        "-f", "null", "-"
    ]
    res = owned_run(detect_cmd, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True, errors="ignore")
    
    silence_starts = [float(x) for x in re.findall(r'silence_start: ([\d\.]+)', res.stderr)]
    silence_ends = [float(x) for x in re.findall(r'silence_end: ([\d\.]+)', res.stderr)]
    
    # Silence midpoints
    silence_points = []
    for s, e in zip(silence_starts, silence_ends):
        mid = round((s + e) / 2.0, 2)
        if 0 < mid < total_dur:
            silence_points.append(mid)

    chunks = []
    current_start = 0.0

    while current_start < total_dur:
        target_split = current_start + target_chunk_sec
        if target_split >= total_dur - 8.0:
            chunks.append((current_start, total_dur))
            break

        # Look for the best silence point in the [min_chunk_sec, max_chunk_sec] window
        valid_candidates = [
            p for p in silence_points 
            if (current_start + min_chunk_sec) <= p <= (current_start + max_chunk_sec)
        ]

        if valid_candidates:
            # Pick the candidate closest to target_chunk_sec
            best_split = min(valid_candidates, key=lambda p: abs(p - target_split))
        else:
            # Fallback: exact target_chunk_sec
            best_split = min(total_dur, current_start + target_chunk_sec)

        chunks.append((current_start, best_split))
        current_start = best_split

    return chunks

def extract_audio_chunk(src_video, start_sec, end_sec, output_wav):
    """Extracts high quality 16kHz mono audio slice."""
    dur = end_sec - start_sec
    cmd = [
        ffmpeg_executable(), "-y",
        "-ss", f"{start_sec:.3f}",
        "-t", f"{dur:.3f}",
        "-i", src_video,
        "-ar", "16000",
        "-ac", "1",
        "-c:a", "pcm_s16le",
        output_wav
    ]
    owned_run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)
    return output_wav

def caption_grouping_signature():
    """Bind source-analysis caches to the reused policy and main adapter limits."""
    import caption_recognition_evidence as diagnostics
    source = Path(caption_grouping.__file__).read_bytes()
    policy = b'neptune-substile-grouping-v1;words=4;gap=.5;duration=7;chars=42;merge_punctuation=false;' + diagnostics.POLICY.encode('utf8')
    return hashlib.sha256(source + b'\0' + policy + b'\0' + Path(diagnostics.__file__).read_bytes()).hexdigest()


def group_words_into_phrases(words, max_words_per_group=4, max_gap_sec=0.5):
    """Reuse Substile grouping while retaining original dictionary word records."""
    if not words:
        return []
    words = list(words)
    if isinstance(max_gap_sec, bool) or not isinstance(max_gap_sec, (int, float)) or not math.isfinite(max_gap_sec) or max_gap_sec < 0:
        raise ValueError('Caption grouping requires a finite nonnegative gap limit')
    previous_start = -1
    for word in words:
        if not isinstance(word, dict) or not isinstance(word.get('word'), str) or not word['word'].strip():
            raise ValueError('Caption grouping requires nonempty word text')
        for field in ('start', 'end'):
            value = word.get(field)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError('Caption grouping requires finite nonnegative word timestamps')
        if word['end'] < word['start'] or word['start'] < previous_start:
            raise ValueError('Caption grouping requires ordered words with valid intervals')
        previous_start = word['start']
    groups = caption_grouping.group_records(
        words, text_of=lambda word: word['word'], start_of=lambda word: word['start'],
        end_of=lambda word: word['end'], max_words=max(1, int(max_words_per_group)),
        max_duration=7.0, max_chars=42, max_gap=max_gap_sec, merge_punctuation=False)
    return [{'id': f'sub_{index+1:03d}', 'start': group[0]['start'], 'end': group[-1]['end'],
             'text': ' '.join(word['word'] for word in group), 'words': group, 'style': {}}
            for index, group in enumerate(groups)]

def _run_transcription(video_path, model_size="large-v3", language=None, progress_cb=None):
    """
    Main chunked transcription pipeline:
    1. Detects natural silence pauses near ~30-35s.
    2. Slices audio into smart chunks.
    3. Transcribes each chunk with word-level timestamps using Whisper large-v3.
    4. Auto-offsets and merges all chunks into one timeline.
    5. Groups into subtitle captions.
    """
    global transcribe_state
    start_time = time.time()
    temp_work = None
    temp_master_wav = None
    temp_chunk_files = []

    # Resolve video path with fallback candidates
    if not os.path.exists(video_path):
        candidates = [
            os.path.join("uploads", os.path.basename(video_path)),
            os.path.join("input_videos", os.path.basename(video_path)),
            os.path.join("input", os.path.basename(video_path)),
            os.path.basename(video_path)
        ]
        for c in candidates:
            if os.path.exists(c):
                video_path = c
                break

    if not os.path.exists(video_path):
        err = f"Video file not found: {video_path}"
        transcribe_state["status"] = "failed"
        transcribe_state["progress"] = 0
        transcribe_state["message"] = err
        if progress_cb:
            progress_cb(0, err)
        raise FileNotFoundError(err)

    # Check if media contains an audio stream
    from media_probe import probe_media_metadata
    meta = probe_media_metadata(video_path)
    if not meta.get("has_audio", False):
        transcribe_state["status"] = "completed"
        transcribe_state["progress"] = 100
        transcribe_state["message"] = "Media has no audio stream. Transcription skipped cleanly."
        transcribe_state["current_chunk"] = 0
        transcribe_state["total_chunks"] = 0
        transcribe_state["chunks_info"] = []
        if progress_cb:
            progress_cb(100, transcribe_state["message"])
        return {
            "status": "completed",
            "has_audio": False,
            "phrases": [],
            "words": [],
            "total_words": 0,
            "duration": meta.get("duration", 0.0),
            "language": "none",
            "message": "Media has no audio stream."
        }

    try:
        temp_work = tempfile.TemporaryDirectory(prefix='neptune_transcribe_')
        temp_master_wav = os.path.join(temp_work.name, 'master.wav')
        # 1. Prepare master 16kHz audio for analysis
        extract_audio_chunk(video_path, 0.0, get_audio_duration(video_path), temp_master_wav)

        # 2. Compute silence-based chunks (~30-35s)
        chunks = find_smart_silence_splits(temp_master_wav, target_chunk_sec=32.0, min_chunk_sec=22.0, max_chunk_sec=38.0)
        total_chunks = len(chunks)

        chunks_info = [
            {"index": i+1, "start": c[0], "end": c[1], "duration": round(c[1]-c[0], 2), "status": "pending"}
            for i, c in enumerate(chunks)
        ]

        transcribe_state["status"] = "processing"
        transcribe_state["progress"] = 5
        transcribe_state["current_chunk"] = 0
        transcribe_state["total_chunks"] = total_chunks
        transcribe_state["chunks_info"] = chunks_info
        transcribe_state["message"] = f"Detected {total_chunks} silence-split chunks (~30-35s each). Loading Whisper {model_size}..."

        if progress_cb:
            progress_cb(5, transcribe_state["message"])

        # 3. Load High-Accuracy Whisper Model
        global _MODEL, _MODEL_SIZE
        if _MODEL is None or _MODEL_SIZE != model_size:
            _MODEL = None
            _MODEL = WhisperModel(model_size, device="cpu", compute_type="int8")
            _MODEL_SIZE = model_size
        model = _MODEL

        all_master_words = []
        recognition_words, recognition_contexts = [], {}

        for idx, (c_start, c_end) in enumerate(chunks):
            chunk_num = idx + 1
            chunks_info[idx]["status"] = "processing"
            
            chunk_dur = c_end - c_start
            pct_base = 10 + int((idx / total_chunks) * 80)
            
            msg = f"Transcribing Chunk {chunk_num}/{total_chunks} ({c_start:.1f}s - {c_end:.1f}s, {chunk_dur:.1f}s)..."
            transcribe_state["progress"] = pct_base
            transcribe_state["current_chunk"] = chunk_num
            transcribe_state["message"] = msg
            if progress_cb:
                progress_cb(pct_base, msg)

            # Extract chunk audio
            chunk_wav = os.path.join(temp_work.name, f"chunk_{chunk_num:02d}.wav")
            temp_chunk_files.append(chunk_wav)
            extract_audio_chunk(temp_master_wav, c_start, c_end, chunk_wav)

            # Transcribe chunk
            segments, info = model.transcribe(
                chunk_wav,
                language=language if language and language != "auto" else None,
                beam_size=5,
                word_timestamps=True,
                vad_filter=True,
                condition_on_previous_text=False,
                temperature=0.0
            )

            chunk_word_count = 0
            for s in segments:
                requested = language if language and language != 'auto' else None
                context = RecognitionContext(model=str(model_size), requested_language=requested,
                    reported_language=getattr(info, 'language', None), language_mode='requested' if requested else 'automatic',
                    language_probability=None if requested else recognition_score(getattr(info, 'language_probability', None), probability=True),
                    avg_logprob=recognition_score(getattr(s, 'avg_logprob', None)),
                    no_speech_probability=recognition_score(getattr(s, 'no_speech_prob', None), probability=True))
                context_data = context.model_dump(mode='json'); context_id = recognition_digest(context_data)
                recognition_contexts[context_id] = context_data
                for w in (s.words or []):
                    w_clean = w.word.strip()
                    if w_clean:
                        # Auto-offset alignment with master timeline
                        abs_start = round(c_start + w.start, 2)
                        abs_end = round(c_start + w.end, 2)
                        all_master_words.append({
                            "word": w_clean,
                            "start": abs_start,
                            "end": abs_end
                        })
                        recognition_words.append({'word': w_clean, 'start_us': round(abs_start * 1000000),
                            'end_us': round(abs_end * 1000000), 'probability': recognition_score(getattr(w, 'probability', None), probability=True),
                            'context_id': context_id})
                        chunk_word_count += 1

            chunks_info[idx]["status"] = "completed"
            chunks_info[idx]["words_count"] = chunk_word_count

        # 4. Format & Group Subtitle Phrases
        transcribe_state["progress"] = 92
        transcribe_state["message"] = f"Auto-merging {len(all_master_words)} words across {total_chunks} chunks..."
        if progress_cb:
            progress_cb(92, transcribe_state["message"])

        phrases = group_words_into_phrases(all_master_words, max_words_per_group=4)
        position = 0
        for phrase in phrases:
            count = len(phrase['words'])
            phrase[RECOGNITION_KEY] = raw_evidence(recognition_words[position:position + count], recognition_contexts)
            position += count

        elapsed = time.time() - start_time
        transcribe_state["progress"] = 100
        transcribe_state["status"] = "completed"
        transcribe_state["message"] = f"✓ Complete in {elapsed:.1f}s! ({len(phrases)} phrases across {total_chunks} chunks)"
        if progress_cb:
            progress_cb(100, transcribe_state["message"])

        return {
            "model": model_size,
            "total_chunks": total_chunks,
            "chunks": chunks_info,
            "total_words": len(all_master_words),
            "phrases": phrases
        }

    except Exception as e:
        transcribe_state["status"] = "failed"
        transcribe_state["progress"] = 0
        transcribe_state["message"] = f"Transcription error: {str(e)}"
        if progress_cb:
            progress_cb(0, transcribe_state["message"])
        raise e
    finally:
        # Cleanup temporary audio files
        if temp_work is not None:
            temp_work.cleanup()

def run_smart_chunked_transcription(video_path, model_size="large-v3", language=None, progress_cb=None):
    with _TRANSCRIPTION_LOCK:
        return _run_transcription(video_path, model_size, language, progress_cb)

# Canonical alias
transcribe_video = run_smart_chunked_transcription
