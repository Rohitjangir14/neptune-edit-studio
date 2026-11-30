"""FFmpeg / ffprobe detection and low-level subprocess helpers."""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
from typing import Any

log = logging.getLogger("substile.ffmpeg")


class FFmpegNotFoundError(RuntimeError):
    """Raised when ffmpeg/ffprobe are not available on PATH."""


def check_ffmpeg_installed() -> tuple[bool, str]:
    """Return (available, message)."""
    have_ff = shutil.which("ffmpeg") is not None
    have_fp = shutil.which("ffprobe") is not None
    if have_ff and have_fp:
        return True, "FFmpeg and ffprobe detected."
    missing = []
    if not have_ff:
        missing.append("ffmpeg")
    if not have_fp:
        missing.append("ffprobe")
    msg = (
        f"{', '.join(missing)} not found on PATH. Install FFmpeg "
        "(see README.md) and restart the application."
    )
    return False, msg


def _run(cmd: list[str]) -> str:
    """Run a command list and return stdout text. Raises on non-zero exit."""
    log.debug("Running: %s", " ".join(cmd))
    proc = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr}"
        )
    return proc.stdout


def probe(path: str) -> dict[str, Any]:
    """Return ffprobe metadata dict for a media file."""
    out = _run([
        "ffprobe", "-v", "error",
        "-print_format", "json",
        "-show_format", "-show_streams",
        path,
    ])
    return json.loads(out)


def extract_audio(input_video: str, output_wav: str) -> None:
    """Extract 16 kHz mono WAV for Whisper transcription."""
    cmd = [
        "ffmpeg", "-y", "-i", input_video,
        "-vn", "-ac", "1", "-ar", "16000",
        "-f", "wav", output_wav,
    ]
    _run(cmd)


def extract_frame(input_video: str, output_path: str, timestamp: float = 1.0) -> None:
    """Extract a single PNG frame from the video at the given timestamp."""
    cmd = [
        "ffmpeg", "-y",
        "-ss", str(timestamp),
        "-i", input_video,
        "-frames:v", "1",
        "-q:v", "2",
        output_path,
    ]
    _run(cmd)


def mux_video_audio(
    silent_video: str,
    original_video: str,
    output_path: str,
    *,
    crf: str = "21",
    preset: str = "medium",
) -> None:
    """Combine the rendered (silent) video with the original audio stream.

    - Re-encodes video to H.264 yuv420p for compatibility.
    - Copies/encodes original audio to AAC. Uses `-map 1:a:0?` so videos
      without audio still produce a valid output.
    """
    cmd = [
        "ffmpeg", "-y",
        "-i", silent_video,
        "-i", original_video,
        "-map", "0:v:0",
        "-map", "1:a:0?",
        "-c:v", "libx264",
        "-crf", crf,
        "-preset", preset,
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "192k",
        "-movflags", "+faststart",
        "-shortest",
        output_path,
    ]
    _run(cmd)
