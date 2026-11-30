"""Silence-aware audio chunking for transcription.

Splits a complete WAV into ~30-second chunks, preferring to cut at silence
midpoints near the 30-second target. This improves Whisper transcription
reliability on long videos without splitting the video itself.

Pipeline:
  detect_silence_regions(full_audio.wav) -> [SilenceRegion]
  plan_chunks(duration, silences) -> [AudioChunk]
  extract_chunk(full_audio.wav, chunk, out_path) -> chunk WAV file
"""
from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import List

from . import config

log = logging.getLogger("substile.chunking")


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class SilenceRegion:
    """A detected silence region in the audio."""
    start: float
    end: float

    @property
    def midpoint(self) -> float:
        return (self.start + self.end) / 2

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass
class AudioChunk:
    """A planned audio chunk for transcription.

    `start`/`end` are the actual audio segment boundaries.
    `transcription_start` is the offset to add to local Whisper timestamps
    to get global timestamps (accounts for overlap on forced cuts).
    """
    index: int
    start: float
    end: float
    transcription_start: float
    split_reason: str  # "silence", "forced", "final", "single"


# ---------------------------------------------------------------------------
# Silence detection
# ---------------------------------------------------------------------------

def detect_silence_regions(
    audio_path: str,
    *,
    silence_db: float = config.SILENCE_DB,
    min_duration: float = config.MIN_SILENCE_DURATION,
) -> List[SilenceRegion]:
    """Detect silence regions using FFmpeg's silencedetect filter.

    Returns a list of SilenceRegion objects sorted by start time.
    """
    cmd = [
        "ffmpeg", "-i", audio_path,
        "-af", f"silencedetect=noise={silence_db}dB:d={min_duration}",
        "-f", "null", "-",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)

    regions: List[SilenceRegion] = []
    pending_start: float | None = None

    for line in result.stderr.splitlines():
        line = line.strip()
        if "silence_start:" in line:
            try:
                val = line.split("silence_start:")[1].strip().split()[0]
                pending_start = float(val)
            except (ValueError, IndexError):
                pass
        elif "silence_end:" in line and pending_start is not None:
            try:
                val = line.split("silence_end:")[1].strip().split()[0]
                end = float(val)
                regions.append(SilenceRegion(start=pending_start, end=end))
                pending_start = None
            except (ValueError, IndexError):
                pass

    log.info("Detected %d silence regions (threshold=%sdB, min_dur=%.2fs)",
             len(regions), silence_db, min_duration)
    for r in regions:
        log.debug("  silence: %.2f -> %.2f (mid=%.2f, dur=%.2f)",
                  r.start, r.end, r.midpoint, r.duration)
    return regions


# ---------------------------------------------------------------------------
# Chunk planning
# ---------------------------------------------------------------------------

def plan_chunks(
    duration: float,
    silences: List[SilenceRegion],
    *,
    target: float = config.TARGET_CHUNK_SECONDS,
    min_chunk: float = config.MIN_CHUNK_SECONDS,
    max_chunk: float = config.MAX_CHUNK_SECONDS,
    min_final: float = config.MIN_FINAL_CHUNK_SECONDS,
) -> List[AudioChunk]:
    """Plan audio chunks of ~target seconds, preferring silence boundaries.

    Algorithm:
    1. If duration <= max_chunk, return a single chunk.
    2. From the current position, search for silence midpoints in
       [current + min_chunk, current + max_chunk].
    3. Pick the silence closest to current + target.
    4. If no silence found, force-cut at current + target.
    5. After all chunks are planned, rebalance if the last chunk is too small.
    """
    if duration <= max_chunk:
        log.info("Duration %.2fs <= max_chunk %.1fs -> single chunk", duration, max_chunk)
        return [AudioChunk(
            index=0, start=0.0, end=duration,
            transcription_start=0.0, split_reason="single",
        )]

    # Search window for silence: [target - search_before, target + search_after]
    search_before = target - min_chunk  # how early before target to look
    search_after = max_chunk - target   # how late after target to look

    boundaries: List[tuple[float, str]] = []  # (cut_time, reason)
    pos = 0.0

    while pos < duration:
        ideal = pos + target
        window_start = pos + min_chunk
        window_end = min(pos + max_chunk, duration)

        if window_end <= window_start:
            # Remaining audio is too short for another chunk
            break

        # Find silence midpoints in the search window
        candidates = []
        for s in silences:
            mid = s.midpoint
            if window_start <= mid <= window_end:
                candidates.append((mid, abs(mid - ideal)))

        if candidates:
            # Pick silence closest to the ideal target
            candidates.sort(key=lambda c: c[1])
            cut, _ = candidates[0]
            boundaries.append((cut, "silence"))
            pos = cut
        else:
            # No silence found — force cut at target (or end if close)
            force_cut = min(pos + target, duration)
            if force_cut >= duration:
                break
            boundaries.append((force_cut, "forced"))
            pos = force_cut

    # Build chunks from boundaries
    raw_chunks: List[tuple[float, float, str]] = []
    prev_start = 0.0
    for cut, reason in boundaries:
        raw_chunks.append((prev_start, cut, reason))
        prev_start = cut
    # Final chunk
    if prev_start < duration:
        raw_chunks.append((prev_start, duration, "final"))

    # Rebalance: if last chunk is too short, merge with previous or move boundary
    if len(raw_chunks) >= 2:
        last_start, last_end, last_reason = raw_chunks[-1]
        last_dur = last_end - last_start
        if last_dur < min_final and len(raw_chunks) >= 2:
            # Try to extend the last chunk by moving the previous boundary earlier
            prev_start, prev_end, prev_reason = raw_chunks[-2]
            prev_dur = prev_end - prev_start
            # Check if merging would be reasonable (not exceeding max_chunk)
            merged_dur = last_end - prev_start
            if merged_dur <= max_chunk:
                # Merge last two chunks
                raw_chunks[-2] = (prev_start, last_end, prev_reason)
                raw_chunks.pop()
                log.info("Rebalanced: merged last two chunks (was %.1fs + %.1fs -> %.1fs)",
                         prev_dur, last_dur, merged_dur)
            else:
                # Try moving the boundary to a silence earlier
                # Find a silence between prev_start + min_chunk and prev_end
                move_window_start = prev_start + min_chunk
                move_window_end = prev_end
                move_candidates = []
                for s in silences:
                    mid = s.midpoint
                    if move_window_start <= mid <= move_window_end:
                        # Prefer silence that makes both chunks balanced
                        new_prev_dur = mid - prev_start
                        new_last_dur = last_end - mid
                        score = abs(new_prev_dur - target) + abs(new_last_dur - target)
                        move_candidates.append((mid, score))
                if move_candidates:
                    move_candidates.sort(key=lambda c: c[1])
                    new_boundary, _ = move_candidates[0]
                    raw_chunks[-2] = (prev_start, new_boundary, "silence")
                    raw_chunks[-1] = (new_boundary, last_end, "final")
                    log.info("Rebalanced: moved boundary from %.2f to %.2f",
                             prev_end, new_boundary)

    # Build AudioChunk objects with transcription_start
    chunks: List[AudioChunk] = []
    for i, (start, end, reason) in enumerate(raw_chunks):
        # For chunks following a forced cut, add overlap to transcription start
        # This gives Whisper extra audio context to avoid losing words at the boundary
        trans_start = start
        if i > 0:
            prev_reason = raw_chunks[i - 1][2]
            if prev_reason == "forced":
                trans_start = max(0.0, start - config.FORCED_CUT_OVERLAP)
        chunks.append(AudioChunk(
            index=i, start=start, end=end,
            transcription_start=trans_start,
            split_reason=reason,
        ))

    log.info("Planned %d chunks:", len(chunks))
    for c in chunks:
        log.info("  Chunk %d: %.2f -> %.2f [trans_start=%.2f] [%s] (%.1fs)",
                 c.index, c.start, c.end, c.transcription_start,
                 c.split_reason, c.end - c.start)

    return chunks


# ---------------------------------------------------------------------------
# Chunk extraction
# ---------------------------------------------------------------------------

def extract_chunk(
    full_audio_path: str,
    chunk: AudioChunk,
    out_path: str,
) -> str:
    """Extract a chunk of the full audio WAV to a separate WAV file.

    Uses the transcription_start (which may include overlap) as the extraction
    start, and chunk.end as the extraction end.
    """
    duration = chunk.end - chunk.transcription_start
    cmd = [
        "ffmpeg", "-y",
        "-ss", f"{chunk.transcription_start:.3f}",
        "-t", f"{duration:.3f}",
        "-i", full_audio_path,
        "-vn", "-ac", "1", "-ar", "16000",
        "-f", "wav", out_path,
    ]
    subprocess.run(cmd, capture_output=True, timeout=60, check=True)
    return out_path
