"""Hardware Video Encoder Detection and Management Engine for Aura Studio.
Provides automatic detection, validation, and transparent fallback across:
1. h264_nvenc (NVIDIA Dedicated Silicon)
2. h264_mf (Windows Media Foundation DirectX / GPU)
3. h264_qsv (Intel QuickSync Video)
4. libx264 (CPU Software Fallback)
"""

import os
import sys
import subprocess
import shutil
from ffmpeg_runtime import ffmpeg_executable

# In-memory cached detection results
_PROBE_CACHE = {}
_ACTIVE_ENCODER = None
_HARDWARE_INFO = None

HARDWARE_ENCODERS = ["h264_nvenc", "h264_mf", "h264_qsv"]
SOFTWARE_ENCODERS = ["libx264"]

def detect_hardware_info() -> dict:
    """Queries OS and GPU drivers for available hardware acceleration."""
    global _HARDWARE_INFO
    if _HARDWARE_INFO is not None:
        return _HARDWARE_INFO

    info = {
        "os": sys.platform,
        "gpu_nvidia": None,
        "gpu_intel": None,
        "nvidia_driver": None,
        "ffmpeg_path": ffmpeg_executable()
    }

    # Query nvidia-smi if available
    try:
        res = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader,nounits"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=2
        )
        if res.returncode == 0 and res.stdout.strip():
            parts = [p.strip() for p in res.stdout.strip().split(",")]
            info["gpu_nvidia"] = parts[0] if len(parts) > 0 else "NVIDIA GPU"
            info["nvidia_driver"] = parts[1] if len(parts) > 1 else "Unknown"
            info["nvidia_vram_mb"] = parts[2] if len(parts) > 2 else "4096"
    except Exception:
        pass

    _HARDWARE_INFO = info
    return info

def probe_encoder(encoder_name: str) -> bool:
    """
    Tests whether a specific video encoder can successfully initialize and encode
    a test frame on the current system and driver without crashing.
    Result is cached for sub-millisecond future lookups.
    """
    if encoder_name in _PROBE_CACHE:
        return _PROBE_CACHE[encoder_name]


    cmd = [
        ffmpeg_executable(), "-y", "-loglevel", "error",
        "-f", "lavfi",
        "-i", "color=c=black:s=64x64:d=0.04",
        "-c:v", encoder_name,
        "-f", "null", "-"
    ]

    if encoder_name == "h264_mf":
        cmd[cmd.index("-f", cmd.index("-c:v")) : cmd.index("-f", cmd.index("-c:v"))] = ["-hw_encoding", "1"]

    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
        is_ok = (res.returncode == 0)
    except Exception:
        is_ok = False

    _PROBE_CACHE[encoder_name] = is_ok
    return is_ok

def get_best_video_encoder(preferred: str = None) -> tuple[str, list[str]]:
    """
    Selects the fastest functional video encoder available.
    Returns:
        tuple (encoder_name, cli_args_list)
    """
    global _ACTIVE_ENCODER

    if preferred == "libx264":
        return "libx264", get_encoder_cli_args("libx264")

    # Candidate evaluation order
    candidates = []
    if preferred:
        candidates.append(preferred)

    # Auto priority: NVENC -> Windows Media Foundation GPU -> Intel QSV -> CPU libx264
    candidates.extend(["h264_nvenc", "h264_mf", "h264_qsv", "libx264"])

    # Deduplicate while preserving order
    seen = set()
    unique_candidates = []
    for c in candidates:
        if c not in seen:
            seen.add(c)
            unique_candidates.append(c)

    chosen = None
    for cand in unique_candidates:
        if probe_encoder(cand):
            chosen = cand
            break

    if not chosen:
        chosen = "libx264"

    _ACTIVE_ENCODER = chosen
    return chosen, get_encoder_cli_args(chosen)

def get_encoder_cli_args(encoder_name: str, bitrate: str = "14M", crf: int = 18) -> list[str]:
    """Returns optimal CLI flags tailored to the specified encoder."""
    if encoder_name == "h264_nvenc":
        return [
            "-c:v", "h264_nvenc",
            "-preset", "p4",
            "-cq", str(crf + 1),
            "-b:v", bitrate,
            "-maxrate", "20M",
            "-pix_fmt", "yuv420p"
        ]
    elif encoder_name == "h264_mf":
        # Windows Media Foundation GPU Hardware Encoder
        return [
            "-c:v", "h264_mf",
            "-hw_encoding", "1",
            "-b:v", bitrate,
            "-pix_fmt", "yuv420p"
        ]
    elif encoder_name == "h264_qsv":
        # Intel QuickSync Video
        return [
            "-c:v", "h264_qsv",
            "-global_quality", str(crf + 2),
            "-b:v", bitrate,
            "-pix_fmt", "nv12"
        ]
    else:
        # Default high-performance multi-threaded CPU fallback
        return [
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", str(crf),
            "-threads", "0",
            "-pix_fmt", "yuv420p"
        ]

def is_hardware_accelerated(encoder_name: str) -> bool:
    """Returns True if the encoder executes on GPU/dedicated silicon."""
    return encoder_name in HARDWARE_ENCODERS

def build_rawvideo_pipe_cmd(
    output_file: str,
    width: int,
    height: int,
    fps: float,
    preferred_encoder: str = None,
    color_metadata: dict = None,
    decoded_rec709_input: bool = False
) -> tuple[list[str], str]:
    """
    Constructs the complete FFmpeg rawvideo pipe command with the best available encoder
    and authoritative ITU-T H.273 color tagging.
    Returns:
        tuple (ffmpeg_cmd_list, active_encoder_name)
    """
    encoder, enc_args = get_best_video_encoder(preferred=preferred_encoder)

    cmd = [
        ffmpeg_executable(), "-y", "-loglevel", "error",
        "-f", "rawvideo",
        "-vcodec", "rawvideo",
        "-s", f"{width}x{height}",
        "-pix_fmt", "bgr24",
        "-r", str(fps),
        "-i", "-"
    ]
    if decoded_rec709_input:
        # Explicitly interpreted BGR24 carries full-range Rec.709 pixels. On
        # FFmpeg 7/libx264 the raw input's unspecified frame properties can
        # override output-only primaries/transfer flags. Declare that existing
        # interpretation on input as well; no pixel filter or LUT is introduced.
        if color_metadata != {"color_primaries": "bt709", "color_trc": "bt709",
                              "colorspace": "bt709", "color_range": "tv"}:
            raise ValueError("Decoded Rec.709 input requires SDR Rec.709 output metadata")
        at = cmd.index("-i")
        cmd[at:at] = ["-color_primaries", "bt709", "-color_trc", "bt709",
                      "-colorspace", "bt709", "-color_range", "pc"]
    cmd.extend(enc_args)

    # Inject ITU-T H.273 container color metadata flags if provided
    # Default to standard broadcast SDR Rec.709 if not specified
    if color_metadata is None:
        color_metadata = {
            "color_primaries": "bt709",
            "color_trc": "bt709",
            "colorspace": "bt709",
            "color_range": "tv"
        }

    if "color_primaries" in color_metadata:
        cmd.extend(["-color_primaries", str(color_metadata["color_primaries"])])
    if "color_trc" in color_metadata:
        cmd.extend(["-color_trc", str(color_metadata["color_trc"])])
    if "colorspace" in color_metadata:
        cmd.extend(["-colorspace", str(color_metadata["colorspace"])])
    if "color_range" in color_metadata:
        cmd.extend(["-color_range", str(color_metadata["color_range"])])

    cmd.append(output_file)

    return cmd, encoder

def get_status_report(*, exhaustive: bool = True) -> dict:
    """Select a verified encoder; optionally enumerate diagnostics.

    Export admission only needs the first working encoder. Driver inventory and
    probing unused fallback codecs belong to explicit diagnostic requests.
    """
    best_enc, _ = get_best_video_encoder()
    if exhaustive:
        hw_info = detect_hardware_info()
        probes = {enc: probe_encoder(enc) for enc in ["h264_nvenc", "h264_mf", "h264_qsv", "libx264"]}
    else:
        hw_info = _HARDWARE_INFO
        probes = dict(_PROBE_CACHE)

    return {
        "active_encoder": best_enc,
        "is_hardware_accelerated": is_hardware_accelerated(best_enc),
        "hardware_info": hw_info,
        "encoder_probes": probes
    }

if __name__ == "__main__":
    report = get_status_report()
    import json
    print(json.dumps(report, indent=2))
