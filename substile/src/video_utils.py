"""Video metadata helpers built on ffprobe: dimensions, fps, rotation, audio."""
from __future__ import annotations

import logging
from fractions import Fraction
from typing import Any

from . import ffmpeg_utils

log = logging.getLogger("substile.video")


def parse_fps(rate_str: str) -> float:
    """Parse an ffprobe rational fps string like '30000/1001' -> 29.97."""
    if not rate_str:
        return 30.0
    try:
        if "/" in rate_str:
            num, den = rate_str.split("/", 1)
            return float(Fraction(int(num), int(den)))
        return float(rate_str)
    except (ValueError, ZeroDivisionError):
        return 30.0


def _stream_rotation(stream: dict[str, Any]) -> int:
    """Return rotation degrees for a video stream (handles display matrix)."""
    side_data = stream.get("side_data_list") or []
    for sd in side_data:
        if sd.get("rotation") is not None:
            return int(sd["rotation"])
    tags = stream.get("tags", {}) or {}
    if "rotate" in tags:
        try:
            return int(tags["rotate"])
        except (TypeError, ValueError):
            pass
    return 0


def get_video_metadata(path: str) -> dict[str, Any]:
    """Return normalized metadata dict.

    Keys: width, height, fps, duration, has_audio, video_codec, rotation,
    needs_rotation_fix (True if rotation in {90, 270} and not already applied).
    """
    probe = ffmpeg_utils.probe(path)
    streams = probe.get("streams", []) or []
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    if vstream is None:
        raise ValueError("No video stream found in input file.")

    rotation = _stream_rotation(vstream)
    # OpenCV ignores rotation metadata, so for 90/270 we must rotate frames.
    needs_fix = rotation in (90, 270, -90, -270)

    width = int(vstream.get("width", 0))
    height = int(vstream.get("height", 0))
    # If a 90/270 rotation is needed, the displayed dims are swapped.
    if needs_fix:
        width, height = height, width

    fps = parse_fps(vstream.get("r_frame_rate") or vstream.get("avg_frame_rate") or "30")

    fmt = probe.get("format", {}) or {}
    duration = float(fmt.get("duration", 0.0) or vstream.get("duration", 0.0) or 0.0)

    return {
        "width": width,
        "height": height,
        "fps": fps,
        "duration": duration,
        "has_audio": astream is not None,
        "video_codec": vstream.get("codec_name", "unknown"),
        "rotation": rotation,
        "needs_rotation_fix": needs_fix,
    }
