"""Neptune Media Prober & Authoritative Color Profile Extractor.

Extracts ITU-T H.273 color metadata, bit depth, range, transfer curves, and HDR side data
using a unified ffprobe parser with path/mtime caching.
"""

from __future__ import annotations

import copy
import json
import math
import os
import shutil
import subprocess
from typing import Any, Dict, Optional, Tuple

from enum import Enum
import re
from fractions import Fraction

from core_contracts import (
    ColorMatrix, ColorPrimaries, ColorRange, ColorSourceProfile,
    ColorTransfer, HDRClassification, ProfileStatus
)

class AudioStreamStatus(str, Enum):
    NO_AUDIO = "no_audio"           # No audio stream found in container
    SILENT_AUDIO = "silent_audio"   # Audio stream present, but contains silence / no audible speech
    NORMAL_AUDIO = "normal_audio"   # Audio stream present with audible content

# Global in-memory cache: (filepath, mtime) -> ColorSourceProfile
_PROBE_CACHE: Dict[Tuple[str, float], ColorSourceProfile] = {}
# Global in-memory cache: (filepath, mtime) -> dict
_META_CACHE: Dict[Tuple[str, int, int], Dict[str, Any]] = {}


class MediaProbeError(ValueError):
    """Media properties could not be verified; do not invent import geometry."""


def validate_video_metadata(metadata: Dict[str, Any]) -> Dict[str, Any]:
    """Require measured video properties before admitting a source to a project."""
    if metadata.get("error"):
        raise MediaProbeError(str(metadata["error"]))
    for name in ("width", "height", "fps", "duration"):
        try:
            value = float(metadata.get(name, 0))
        except (TypeError, ValueError):
            value = 0
        if not math.isfinite(value) or value <= 0:
            raise MediaProbeError(f"Video {name} could not be verified. Import was not applied.")
    return metadata


def _positive_number(value: Any) -> float:
    try:
        number = float(value)
        return number if math.isfinite(number) and number > 0 else 0.0
    except (ValueError, TypeError, OverflowError):
        return 0.0


def _metadata_from_ffmpeg_text(raw: str) -> Dict[str, Any]:
    """Parse only the input header emitted by an actual FFmpeg probe."""
    if not re.search(r"^Input #\d+", raw, re.MULTILINE):
        return {}
    line = next((line for line in raw.splitlines() if re.search(r"Stream #.*Video:", line)), "")
    size = re.search(r"\b([1-9]\d{0,4})x([1-9]\d{0,4})\b", line)
    rate = re.search(r"\b(\d+(?:/\d+|\.\d+)?)\s+fps\b", line)
    length = re.search(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)", raw)
    duration = float(length[1]) * 3600 + float(length[2]) * 60 + float(length[3]) if length else 0.0
    try:
        fps = float(Fraction(rate[1])) if rate else 0.0
    except (ValueError, ZeroDivisionError):
        fps = 0.0
    return {
        "width": int(size[1]) if size else 0,
        "height": int(size[2]) if size else 0,
        "fps": fps,
        "duration": duration,
        "has_audio": bool(re.search(r"Stream #.*Audio:", raw)),
        "has_video": bool(line),
        "metadata_source": "ffmpeg_text_fallback",
    }


def probe_audio_stream_status(filepath: str, max_check_seconds: float = 30.0) -> AudioStreamStatus:
    """Classifies media audio into NO_AUDIO, SILENT_AUDIO, or NORMAL_AUDIO."""
    abs_path = os.path.abspath(filepath)
    if not os.path.exists(abs_path):
        return AudioStreamStatus.NO_AUDIO

    raw_probe = _run_ffprobe(abs_path)
    streams = raw_probe.get("streams", [])
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not a_stream:
        # Check raw stderr if ffprobe json didn't show streams
        raw_err = raw_probe.get("raw_stderr", "")
        if "Audio:" not in raw_err:
            return AudioStreamStatus.NO_AUDIO

    # Fast volume detection on a bounded window (up to max_check_seconds)
    try:
        from ffmpeg_runtime import ffmpeg_executable
        cmd = [ffmpeg_executable(), "-v", "info", "-t", f"{max_check_seconds:.1f}", "-i", abs_path, "-af", "volumedetect", "-f", "null", "-"]
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=8)
        m = re.search(r'max_volume:\s*([-\d\.]+)\s*dB', res.stderr or "")
        if m:
            max_vol = float(m.group(1))
            if max_vol < -45.0:
                return AudioStreamStatus.SILENT_AUDIO
            return AudioStreamStatus.NORMAL_AUDIO
    except Exception:
        pass
    return AudioStreamStatus.NORMAL_AUDIO


def probe_media_metadata(filepath: str) -> Dict[str, Any]:
    """Authoritatively probes container/video duration, fps, width, height, and audio status.
    
    Never relies on transcript or audio stream to determine video duration.
    """
    abs_path = os.path.abspath(filepath)
    if not os.path.exists(abs_path):
        return {
            "duration": 0.0, "width": 0, "height": 0, "fps": 0.0,
            "has_audio": False, "audio_status": AudioStreamStatus.NO_AUDIO,
            "error": f"File not found: {abs_path}"
        }
    stat = os.stat(abs_path)
    cache_key = (abs_path, stat.st_mtime_ns, stat.st_size)
    if cache_key in _META_CACHE:
        return copy.deepcopy(_META_CACHE[cache_key])

    raw_probe = _run_ffprobe(abs_path)
    streams = raw_probe.get("streams", [])
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = raw_probe.get("format", {})

    width = 0
    height = 0
    fps = 0.0
    if v_stream:
        width = int(v_stream.get("width", 0) or 0)
        height = int(v_stream.get("height", 0) or 0)
        for fps_str in (v_stream.get("avg_frame_rate"), v_stream.get("r_frame_rate")):
            try:
                fps = _positive_number(Fraction(str(fps_str)))
            except (ValueError, ZeroDivisionError):
                fps = 0.0
            if fps:
                break

    duration = 0.0
    # 1. Format duration (authoritative container header)
    if fmt.get("duration"):
        try:
            duration = _positive_number(fmt["duration"])
        except (ValueError, TypeError):
            pass
    # 2. Video stream duration
    if duration <= 0.0 and v_stream and v_stream.get("duration"):
        try:
            duration = _positive_number(v_stream["duration"])
        except (ValueError, TypeError):
            pass
    # 3. Video frame count fallback
    if duration <= 0.0 and v_stream and v_stream.get("nb_frames") and fps > 0:
        try:
            duration = _positive_number(v_stream["nb_frames"]) / fps
        except (ValueError, TypeError):
            pass

    fallback = _metadata_from_ffmpeg_text(raw_probe.get("raw_stderr", ""))
    if not v_stream and fallback:
        width, height, fps = fallback["width"], fallback["height"], fallback["fps"]
        duration = fallback["duration"]
    has_audio = (a_stream is not None)
    if not has_audio and "Audio:" in raw_probe.get("raw_stderr", ""):
        has_audio = True

    if not has_audio:
        audio_status = AudioStreamStatus.NO_AUDIO
    else:
        audio_status = probe_audio_stream_status(abs_path)

    result = {
        "duration": round(duration, 3),
        "width": width,
        "height": height,
        "fps": fps,
        "has_audio": has_audio,
        "audio_status": audio_status,
        "has_video": v_stream is not None or fallback.get("has_video", False),
        "metadata_source": "ffprobe_json" if streams else fallback.get("metadata_source", "probe_failed"),
    }
    if duration <= 0 or not streams and not fallback:
        result["error"] = "Media metadata could not be verified by FFprobe or FFmpeg. Import was not applied."
    else:
        _META_CACHE[cache_key] = copy.deepcopy(result)
    return result


def check_has_audio(filepath: str) -> bool:
    """Returns True if the media contains an audio stream, False otherwise."""
    return probe_media_metadata(filepath)["has_audio"]


def probe_video_color_profile(filepath: str, user_override: Optional[str] = None) -> ColorSourceProfile:
    """Extracts authoritative color metadata from a media file via ffprobe.
    
    Args:
        filepath: Absolute or relative path to video file.
        user_override: Optional user-specified profile override (e.g. "APPLE_LOG", "REC709", "HLG", "PQ").
    
    Returns:
        ColorSourceProfile with normalized primaries, transfer, matrix, range, and bit depth.
    """
    abs_path = os.path.abspath(filepath)
    if not os.path.exists(abs_path):
        return ColorSourceProfile(
            status=ProfileStatus.UNKNOWN,
            detection_confidence=0.0,
            metadata_source="missing_file",
            details={"error": f"File not found: {abs_path}"}
        )

    mtime = os.path.getmtime(abs_path)
    cache_key = (abs_path, mtime)

    if not user_override and cache_key in _PROBE_CACHE:
        return _PROBE_CACHE[cache_key].model_copy(deep=True)

    raw_probe = _run_ffprobe(abs_path)
    profile = _parse_probe_data(raw_probe, abs_path, user_override)

    if not user_override:
        _PROBE_CACHE[cache_key] = profile.model_copy(deep=True)

    return profile


def _run_ffprobe(filepath: str) -> Dict[str, Any]:
    """Runs ffprobe JSON probe across streams and format."""
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_streams",
        "-show_format",
        "-of", "json",
        filepath
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10)
        if res.returncode == 0 and res.stdout.strip():
            return json.loads(res.stdout)
    except Exception:
        pass

    # Fallback to standard ffmpeg stderr parse if ffprobe JSON fails
    try:
        executable = shutil.which('ffmpeg')
        if executable is None:
            import imageio_ffmpeg
            executable = imageio_ffmpeg.get_ffmpeg_exe()
        proc = subprocess.run([executable, "-i", filepath], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=10)
        return {"raw_stderr": proc.stderr or ""}
    except Exception:
        return {}


def _parse_probe_data(probe_data: Dict[str, Any], filepath: str, user_override: Optional[str] = None) -> ColorSourceProfile:
    """Parses ffprobe output into ColorSourceProfile."""
    streams = probe_data.get("streams", [])
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    format_info = probe_data.get("format", {})

    if not v_stream:
        # Check raw stderr if present
        raw_err = probe_data.get("raw_stderr", "")
        return _parse_from_raw_text(raw_err, user_override)

    # 1. Color tags
    raw_primaries = str(v_stream.get("color_primaries") or "unspecified").lower().strip()
    raw_transfer = str(v_stream.get("color_transfer") or v_stream.get("color_trc") or "unspecified").lower().strip()
    raw_matrix = str(v_stream.get("color_space") or "unspecified").lower().strip()
    raw_range = str(v_stream.get("color_range") or "unspecified").lower().strip()

    # 2. Pixel format & bit depth
    pix_fmt = str(v_stream.get("pix_fmt") or "yuv420p").lower().strip()
    bits_raw = v_stream.get("bits_per_raw_sample")
    bit_depth = 8
    if bits_raw is not None:
        try:
            bit_depth = int(bits_raw)
        except (ValueError, TypeError):
            bit_depth = 8
    elif any(x in pix_fmt for x in ("10le", "10be", "p010", "yuv420p10")):
        bit_depth = 10
    elif any(x in pix_fmt for x in ("12le", "12be", "yuv420p12")):
        bit_depth = 12

    chroma = "4:2:0"
    if "422" in pix_fmt:
        chroma = "4:2:2"
    elif "444" in pix_fmt:
        chroma = "4:4:4"

    # 3. HDR side data (Mastering display & Content light level)
    mastering_meta = None
    max_cll = None
    max_fall = None
    side_data_list = v_stream.get("side_data_list", [])
    for sd in side_data_list:
        sd_type = str(sd.get("side_data_type", "")).lower()
        if "mastering display" in sd_type:
            mastering_meta = sd
        elif "content light" in sd_type:
            max_cll = float(sd.get("max_content", 0.0)) or None
            max_fall = float(sd.get("max_average", 0.0)) or None

    # 4. Map Enums
    # Primaries
    primaries = ColorPrimaries.UNSPECIFIED
    if "bt2020" in raw_primaries:
        primaries = ColorPrimaries.BT2020
    elif "709" in raw_primaries:
        primaries = ColorPrimaries.BT709
    elif "smpte170m" in raw_primaries or "601" in raw_primaries:
        primaries = ColorPrimaries.BT601_NTSC
    elif "bt470bg" in raw_primaries:
        primaries = ColorPrimaries.BT601_PAL
    elif "srgb" in raw_primaries:
        primaries = ColorPrimaries.SRGB
    elif "p3" in raw_primaries:
        primaries = ColorPrimaries.DISPLAY_P3

    # Transfer
    transfer = ColorTransfer.UNSPECIFIED
    if "arib-std-b67" in raw_transfer or "hlg" in raw_transfer:
        transfer = ColorTransfer.HLG
    elif "smpte2084" in raw_transfer or "pq" in raw_transfer:
        transfer = ColorTransfer.PQ
    elif "709" in raw_transfer:
        transfer = ColorTransfer.BT709
    elif "iec61966-2-1" in raw_transfer or "srgb" in raw_transfer:
        transfer = ColorTransfer.SRGB
    elif "linear" in raw_transfer:
        transfer = ColorTransfer.LINEAR
    elif "smpte170m" in raw_transfer or "601" in raw_transfer:
        transfer = ColorTransfer.BT601

    # Matrix
    matrix = ColorMatrix.UNSPECIFIED
    if "bt2020" in raw_matrix:
        matrix = ColorMatrix.BT2020_NC
    elif "709" in raw_matrix:
        matrix = ColorMatrix.BT709
    elif "smpte170m" in raw_matrix:
        matrix = ColorMatrix.BT601_NTSC
    elif "bt470bg" in raw_matrix:
        matrix = ColorMatrix.BT601_PAL

    # Color Range
    color_range = ColorRange.LIMITED
    if raw_range in ("pc", "full", "jpeg"):
        color_range = ColorRange.FULL
    elif raw_range in ("tv", "limited", "mpeg"):
        color_range = ColorRange.LIMITED

    # 5. HDR Classification
    hdr = HDRClassification.SDR
    if transfer == ColorTransfer.HLG:
        hdr = HDRClassification.HDR_HLG
    elif transfer == ColorTransfer.PQ:
        hdr = HDRClassification.HDR_PQ
    elif primaries == ColorPrimaries.BT2020:
        hdr = HDRClassification.WIDE_GAMUT_SDR

    # 6. Apple Log & Camera Log detection
    camera_log = None
    tags = {**format_info.get("tags", {}), **v_stream.get("tags", {})}
    for k, v in tags.items():
        val = str(v).lower()
        if "apple log" in val:
            camera_log = "APPLE_LOG"
            primaries = ColorPrimaries.BT2020
            transfer = ColorTransfer.APPLE_LOG
            break

    # 7. Confidence & Status
    has_explicit_tags = (
        raw_primaries != "unspecified" and
        raw_transfer != "unspecified" and
        raw_matrix != "unspecified"
    )

    if has_explicit_tags:
        status = ProfileStatus.TAGGED
        confidence = 1.0
    elif raw_primaries != "unspecified" or raw_transfer != "unspecified":
        status = ProfileStatus.INFERRED
        confidence = 0.75
        # Conservative inference
        if primaries == ColorPrimaries.UNSPECIFIED:
            primaries = ColorPrimaries.BT709
        if transfer == ColorTransfer.UNSPECIFIED:
            if primaries in (ColorPrimaries.BT601_NTSC, ColorPrimaries.BT601_PAL) or matrix in (ColorMatrix.BT601_NTSC, ColorMatrix.BT601_PAL):
                transfer = ColorTransfer.BT601
            else:
                transfer = ColorTransfer.BT709
        if matrix == ColorMatrix.UNSPECIFIED:
            matrix = ColorMatrix.BT709
    else:
        status = ProfileStatus.UNKNOWN
        confidence = 0.0
        # Default fallback to Rec.709 SDR limited while honestly reporting UNKNOWN status
        primaries = ColorPrimaries.BT709
        transfer = ColorTransfer.BT709
        matrix = ColorMatrix.BT709
        color_range = ColorRange.LIMITED

    # 8. User Override application
    if user_override:
        uo = str(user_override).upper().strip()
        status = ProfileStatus.USER_SELECTED
        confidence = 1.0
        if uo in ("APPLE_LOG", "APPLE LOG"):
            camera_log = "APPLE_LOG"
            primaries = ColorPrimaries.BT2020
            transfer = ColorTransfer.APPLE_LOG
            matrix = ColorMatrix.BT2020_NC
            color_range = ColorRange.FULL
            hdr = HDRClassification.WIDE_GAMUT_SDR
        elif uo in ("REC709", "REC.709", "BT709", "BT.709", "SDR"):
            primaries = ColorPrimaries.BT709
            transfer = ColorTransfer.BT709
            matrix = ColorMatrix.BT709
            color_range = ColorRange.LIMITED
            hdr = HDRClassification.SDR
            camera_log = None
        elif uo in ("HLG", "REC2100_HLG"):
            primaries = ColorPrimaries.BT2020
            transfer = ColorTransfer.HLG
            matrix = ColorMatrix.BT2020_NC
            hdr = HDRClassification.HDR_HLG
            camera_log = None
        elif uo in ("PQ", "REC2100_PQ", "HDR10"):
            primaries = ColorPrimaries.BT2020
            transfer = ColorTransfer.PQ
            matrix = ColorMatrix.BT2020_NC
            hdr = HDRClassification.HDR_PQ
            camera_log = None
        elif uo in ("BT601", "REC601", "NTSC"):
            primaries = ColorPrimaries.BT601_NTSC
            transfer = ColorTransfer.BT601
            matrix = ColorMatrix.BT601_NTSC
            color_range = ColorRange.LIMITED
            hdr = HDRClassification.SDR
            camera_log = None

    return ColorSourceProfile(
        primaries=primaries,
        transfer=transfer,
        matrix=matrix,
        color_range=color_range,
        bit_depth=bit_depth,
        pixel_format=pix_fmt,
        chroma_subsampling=chroma,
        hdr_classification=hdr,
        mastering_display=mastering_meta,
        max_cll=max_cll,
        max_fall=max_fall,
        camera_log_profile=camera_log,
        metadata_source="ffprobe_json",
        detection_confidence=confidence,
        user_override=user_override,
        status=status,
        details={
            "raw_primaries": raw_primaries,
            "raw_transfer": raw_transfer,
            "raw_matrix": raw_matrix,
            "raw_range": raw_range,
            "codec_name": v_stream.get("codec_name", ""),
        }
    )


def _parse_from_raw_text(err_text: str, user_override: Optional[str] = None) -> ColorSourceProfile:
    """Read the video pixel-format tuple: range, matrix/primaries/transfer.

    Reuse the JSON mapping so fallback and ffprobe agree. Do not infer the
    source gamut from resolution, codec names, or unrelated audio metadata.
    """
    line = next((line for line in err_text.splitlines() if 'Video:' in line), '')
    match = re.search(r'\b((?:yuv|yuva|gbrp|rgb|bgr|nv12|p010)[\w]+)\s*\(([^)]*)\)', line)
    stream = {'codec_type': 'video'}
    if match:
        stream['pix_fmt'] = match.group(1)
        parts = [part.strip() for part in match.group(2).split(',')]
        if parts and parts[0] in ('tv', 'pc', 'limited', 'full'):
            stream['color_range'] = parts.pop(0)
        tags = parts[0].split('/') if parts else []
        if len(tags) == 3:
            stream.update(zip(('color_space','color_primaries','color_transfer'), tags))
        elif len(tags) == 1 and tags[0] in ('bt709','smpte170m','bt470bg'):
            stream.update(color_space=tags[0], color_primaries=tags[0],
                          color_transfer='smpte170m' if tags[0]=='bt470bg' else tags[0])
    profile = _parse_probe_data({'streams':[stream]}, '', user_override)
    profile.metadata_source = 'ffmpeg_text_fallback'
    return profile
