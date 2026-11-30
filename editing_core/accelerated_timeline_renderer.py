"""Neptune Production Hardware Accelerated Timeline Renderer.

Compiles CanonicalTimeline cuts, aspect-preserving smart reframe (COVER and CONTAIN with
ambient blurred background), transforms, and dynamic voice/audio mixing directly into
a unified GPU-accelerated FFmpeg filtergraph.

Keeps video frames inside GPU device memory from hardware decode through hardware encode,
avoiding CPU-GPU PCIe memory round-trips and raw Python pipe bottlenecks.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import cv2

from editing_core.adapters import legacy_state_to_timeline
from editing_core.media import resolve_canonical_media
from editing_core.migrations import migrate_timeline_dict
from editing_core.models import CanonicalTimeline, TimelineItem
import hardware_backend


class AccelerationIncompatibleError(RuntimeError):
    """Raised when project features require CPU precision processing (e.g. 3D LUTs, alpha cutouts)."""
    pass


def probe_media_dimensions(file_path: str) -> Tuple[int, int, float, bool]:
    """Returns (width, height, fps, has_audio) for a media asset."""
    cap = cv2.VideoCapture(file_path)
    if not cap.isOpened():
        return 1080, 1920, 30.0, False
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    cap.release()

    has_audio = True
    try:
        # Quick check for audio stream via ffprobe
        res = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "a:0",
                "-show_entries", "stream=codec_type", "-of", "csv=p=0",
                file_path
            ],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=2.0
        )
        if not res.stdout.strip():
            has_audio = False
    except Exception:
        has_audio = True

    return max(1, w), max(1, h), max(1.0, fps), has_audio


def build_accelerated_filtergraph(
    timeline: CanonicalTimeline,
    target_w: int,
    target_h: int,
    fps: float,
    hw_caps: hardware_backend.HardwareCapabilities,
    resolve_media_fn: Callable[[str], str] = resolve_canonical_media,
    bgm_path: Optional[str] = None,
    bgm_volume: float = 0.35,
    bgm_offset_sec: float = 0.0,
) -> Tuple[List[str], str, Dict[str, Any]]:
    """Builds the FFmpeg command line arguments and filtergraph.

    Returns:
        tuple (input_args, filtergraph_str, metadata)
    """
    video_track = timeline.track("video")
    if not video_track or not video_track.items:
        raise ValueError("Canonical timeline contains no video clips to render.")

    # Audio items
    audio_items = []
    try:
        audio_track = timeline.track("audio")
        audio_items = [
            it for it in audio_track.items
            if it.properties.get("role") == "voice"
        ]
    except KeyError:
        audio_items = []

    # Map audio items by timeline start time to associate with video cuts
    audio_by_start = {it.timeline_start_us: it for it in audio_items}

    input_args: List[str] = []
    filter_chains: List[str] = []
    video_labels: List[str] = []
    audio_labels: List[str] = []

    media_probe_cache: Dict[str, Tuple[int, int, float, bool]] = {}

    hwaccel = hw_caps.hwaccel_decoder

    total_clips = len(video_track.items)
    for idx, clip in enumerate(video_track.items):
        media_id = clip.media_id
        if media_id not in timeline.media:
            raise KeyError(f"Media ID {media_id} not found in timeline media dictionary.")
        asset = timeline.media[media_id]
        file_path = resolve_media_fn(asset.resolver_uri)
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"Media file not found: {file_path}")

        if file_path not in media_probe_cache:
            media_probe_cache[file_path] = probe_media_dimensions(file_path)
        src_w, src_h, src_fps, src_has_audio = media_probe_cache[file_path]

        st_sec = clip.source_in_us / 1_000_000.0
        dur_sec = max(0.01, (clip.source_out_us - clip.source_in_us) / 1_000_000.0)

        input_idx = idx
        # Fast input seeking with hardware decode per clip
        clip_in_args: List[str] = []
        if hwaccel and hw_caps.is_hardware_accelerated:
            clip_in_args.extend(["-hwaccel", hwaccel])
            if hwaccel in ("qsv", "cuda"):
                clip_in_args.extend(["-hwaccel_output_format", "nv12"])
        clip_in_args.extend(["-ss", f"{st_sec:.4f}", "-t", f"{dur_sec:.4f}", "-i", file_path])
        input_args.extend(clip_in_args)

        # 1. Video Processing Chain for clip
        props = clip.properties or {}
        framing_mode = props.get("framing_mode", "COVER").upper()

        src_aspect = src_w / max(1, src_h)
        target_aspect = target_w / max(1, target_h)
        aspect_ratio_differs = abs(src_aspect - target_aspect) >= 0.05

        clip_v_in = f"[{input_idx}:v]"
        shot_v_out = f"v_shot_{idx}"

        if aspect_ratio_differs and framing_mode == "CONTAIN":
            # CONTAIN mode: Ambient blurred background + sharp centered foreground
            spl_fg = f"spl_fg_{idx}"
            spl_bg = f"spl_bg_{idx}"
            bg_blur = f"bg_blur_{idx}"
            fg_fit = f"fg_fit_{idx}"

            # Split source into two parallel streams
            filter_chains.append(f"{clip_v_in}split=2[{spl_fg}][{spl_bg}]")

            # Ambient blurred background: downsample -> blur -> dim -> upscale
            small_w = max(16, (target_w // 4) & ~1)
            small_h = max(16, (target_h // 4) & ~1)
            filter_chains.append(
                f"[{spl_bg}]scale={small_w}:{small_h}:force_original_aspect_ratio=increase,"
                f"crop={small_w}:{small_h},"
                f"gblur=sigma=19:steps=2,"
                f"colorchannelmixer=aa=1.0:rr=0.45:gg=0.45:bb=0.45,"
                f"scale={target_w}:{target_h}[{bg_blur}]"
            )

            # Foreground: aspect-preserving fit inside canvas
            filter_chains.append(
                f"[{spl_fg}]scale={target_w}:{target_h}:force_original_aspect_ratio=decrease[{fg_fit}]"
            )

            # Overlay centered
            filter_chains.append(
                f"[{bg_blur}][{fg_fit}]overlay=(W-w)/2:(H-h)/2[{shot_v_out}_base]"
            )
            v_curr = f"[{shot_v_out}_base]"

        elif aspect_ratio_differs:
            # COVER / AUTO_REFRAME mode: aspect-preserving center crop
            filter_chains.append(
                f"{clip_v_in}scale={target_w}:{target_h}:force_original_aspect_ratio=increase,"
                f"crop={target_w}:{target_h}[{shot_v_out}_base]"
            )
            v_curr = f"[{shot_v_out}_base]"

        else:
            # Matching aspect ratio: uniform scale
            filter_chains.append(
                f"{clip_v_in}scale={target_w}:{target_h}[{shot_v_out}_base]"
            )
            v_curr = f"[{shot_v_out}_base]"

        # User transform (zoom scale, pan x, y)
        t = clip.transform
        scale_val = float(getattr(t, "scale", 1.0)) if t else 1.0
        x_val = float(getattr(t, "x", 0.0)) if t else 0.0
        y_val = float(getattr(t, "y", 0.0)) if t else 0.0

        if abs(scale_val - 1.0) > 1e-4 or abs(x_val) > 1e-4 or abs(y_val) > 1e-4:
            scaled_w = int(round(target_w * scale_val)) & ~1
            scaled_h = int(round(target_h * scale_val)) & ~1
            crop_x = int((scaled_w - target_w) / 2 - x_val * target_w / 2)
            crop_y = int((scaled_h - target_h) / 2 - y_val * target_h / 2)
            crop_x = max(0, min(max(0, scaled_w - target_w), crop_x))
            crop_y = max(0, min(max(0, scaled_h - target_h), crop_y))

            filter_chains.append(
                f"{v_curr}scale={scaled_w}:{scaled_h},"
                f"crop={target_w}:{target_h}:{crop_x}:{crop_y}[{shot_v_out}_xf]"
            )
            v_curr = f"[{shot_v_out}_xf]"

        # Normalize fps and presentation timestamps
        filter_chains.append(
            f"{v_curr}fps={fps:.2f},settb=AVTB,setpts=PTS-STARTPTS[{shot_v_out}]"
        )
        video_labels.append(f"[{shot_v_out}]")

        # 2. Audio Processing Chain for clip
        shot_a_out = f"a_shot_{idx}"
        audio_item = audio_by_start.get(clip.timeline_start_us)
        gain = float(audio_item.properties.get("gain", 1.0)) if audio_item else 1.0

        if src_has_audio:
            filter_chains.append(
                f"[{input_idx}:a]aresample=48000,volume={gain:.4f},asetpts=PTS-STARTPTS[{shot_a_out}]"
            )
        else:
            # Generate silent audio chunk matching duration exactly
            filter_chains.append(
                f"anullsrc=r=48000:cl=stereo,atrim=duration={dur_sec:.4f},asetpts=PTS-STARTPTS[{shot_a_out}]"
            )
        audio_labels.append(f"[{shot_a_out}]")

    # 3. Concatenate video and audio streams across all cuts
    filter_chains.append(
        f"{''.join(video_labels)}concat=n={total_clips}:v=1:a=0[v_master]"
    )
    filter_chains.append(
        f"{''.join(audio_labels)}concat=n={total_clips}:v=0:a=1[a_voice_master]"
    )

    final_v_label = "[v_master]"
    final_a_label = "[a_voice_master]"

    # 4. Mix Background Music (BGM) if provided
    if bgm_path and os.path.exists(bgm_path):
        bgm_input_idx = len(video_track.items)
        input_args.extend(["-i", bgm_path])
        filter_chains.append(
            f"[{bgm_input_idx}:a]atrim=start={bgm_offset_sec:.4f},volume={bgm_volume:.4f},"
            f"aresample=48000,asetpts=PTS-STARTPTS[a_bgm_trimmed]"
        )
        filter_chains.append(
            f"{final_a_label}[a_bgm_trimmed]amix=inputs=2:duration=first:dropout_transition=2[a_master]"
        )
        final_a_label = "[a_master]"

    filtergraph_str = ";\n".join(filter_chains)
    metadata = {
        "clip_count": total_clips,
        "target_w": target_w,
        "target_h": target_h,
        "fps": fps,
        "hw_caps": hw_caps.to_dict(),
        "final_v_label": final_v_label,
        "final_a_label": final_a_label,
    }
    return input_args, filtergraph_str, metadata


def render_accelerated_project(
    project_state: Dict[str, Any],
    output_filepath: str,
    canonical_timeline: Optional[CanonicalTimeline] = None,
    preferred_backend: Optional[str] = None,
    progress_callback: Optional[Callable[[float], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> str:
    """Renders the project via unified hardware filtergraph.

    Raises:
        AccelerationIncompatibleError: If project requires CPU precision processing.
        RuntimeError: If FFmpeg hardware execution fails.
    """
    # 1. Compatibility Check
    is_compat, reason, reasons = hardware_backend.check_project_acceleration_compatibility(project_state)
    if not is_compat:
        raise AccelerationIncompatibleError(f"Project requires CPU rendering: {reason}")

    # 2. Hardware Capability Discovery
    hw_caps = hardware_backend.detect_hardware_capabilities()

    # 3. Canonical Timeline Resolution
    if canonical_timeline is None and project_state.get("canonical_timeline"):
        canonical_timeline = CanonicalTimeline.model_validate(
            migrate_timeline_dict(project_state["canonical_timeline"])
        )
    if canonical_timeline is None:
        canonical_timeline = legacy_state_to_timeline(project_state)

    if not canonical_timeline or not canonical_timeline.track("video") or not canonical_timeline.track("video").items:
        raise ValueError("No valid video track found in canonical timeline.")

    # 4. Canvas Dimensions and Frame Rate
    render_cfg = project_state.get("render_config", {})
    fps = float(render_cfg.get("fps") or (canonical_timeline.fps_num / max(1, canonical_timeline.fps_den)) or 30.0)

    # Determine canvas dimensions: priority render_cfg -> first source clip dimensions -> 1080x1920
    first_item = canonical_timeline.track("video").items[0]
    first_asset = canonical_timeline.media[first_item.media_id]
    first_path = resolve_canonical_media(first_asset.resolver_uri)
    src_w, src_h, _, _ = probe_media_dimensions(first_path)

    target_w = int(render_cfg.get("width") or src_w or 1080)
    target_h = int(render_cfg.get("height") or src_h or 1920)
    # Ensure even dimensions for video codecs
    target_w = target_w & ~1
    target_h = target_h & ~1

    # BGM Configuration
    audio_cfg = project_state.get("audio", {})
    bgm_path = audio_cfg.get("background_music_path") or audio_cfg.get("music_path")
    bgm_volume = float(audio_cfg.get("background_music_volume", 0.35))
    bgm_offset = float(audio_cfg.get("bgm_start_offset", 0.0))

    # 5. Build Unified Filtergraph
    input_args, filtergraph_str, meta = build_accelerated_filtergraph(
        timeline=canonical_timeline,
        target_w=target_w,
        target_h=target_h,
        fps=fps,
        hw_caps=hw_caps,
        bgm_path=bgm_path,
        bgm_volume=bgm_volume,
        bgm_offset_sec=bgm_offset,
    )

    out_dir = os.path.dirname(os.path.abspath(output_filepath))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    # Build FFmpeg command
    cmd: List[str] = ["ffmpeg", "-y"]
    cmd.extend(input_args)
    cmd.extend(["-filter_complex", filtergraph_str])
    cmd.extend(["-map", meta["final_v_label"]])
    cmd.extend(["-map", meta["final_a_label"]])

    # Encoder Selection and Parameters
    encoder = hw_caps.h264_encoder
    if "qsv" in encoder:
        cmd.extend([
            "-c:v", "h264_qsv",
            "-b:v", "18M",
            "-maxrate", "24M",
            "-bufsize", "36M",
            "-pix_fmt", "nv12",
            "-r", f"{fps:.2f}",
        ])
    elif "mf" in encoder:
        cmd.extend([
            "-c:v", "h264_mf",
            "-b:v", "18M",
            "-pix_fmt", "yuv420p",
            "-r", f"{fps:.2f}",
        ])
    elif "nvenc" in encoder:
        cmd.extend([
            "-c:v", "h264_nvenc",
            "-preset", "p4",
            "-b:v", "18M",
            "-maxrate", "24M",
            "-bufsize", "36M",
            "-pix_fmt", "yuv420p",
            "-r", f"{fps:.2f}",
        ])
    elif "amf" in encoder:
        cmd.extend([
            "-c:v", "h264_amf",
            "-b:v", "18M",
            "-pix_fmt", "yuv420p",
            "-r", f"{fps:.2f}",
        ])
    else:
        cmd.extend([
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-b:v", "18M",
            "-pix_fmt", "yuv420p",
            "-r", f"{fps:.2f}",
        ])

    cmd.extend([
        "-c:a", "aac",
        "-b:a", "192k",
        "-ar", "48000",
        "-progress", "pipe:1",
        output_filepath,
    ])

    total_duration_sec = canonical_timeline.duration_us / 1_000_000.0
    total_frames = max(1, int(round(total_duration_sec * fps)))

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        universal_newlines=True,
    )

    stderr_lines: List[str] = []

    def _drain_stderr():
        try:
            for line in proc.stderr:
                stderr_lines.append(line)
                if len(stderr_lines) > 50:
                    stderr_lines.pop(0)
        except Exception:
            pass

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stderr_thread.start()

    try:
        if proc.stdout:
            for line in proc.stdout:
                if cancel_check and cancel_check():
                    proc.kill()
                    if os.path.exists(output_filepath):
                        try:
                            os.remove(output_filepath)
                        except Exception:
                            pass
                    raise RuntimeError("Export cancelled by user")

                if line.startswith("frame="):
                    val_str = line.split("=")[1].strip()
                    try:
                        cur_frame = int(val_str)
                        if progress_callback:
                            prog = min(0.99, cur_frame / max(1, total_frames))
                            progress_callback(prog)
                    except ValueError:
                        pass
                elif line.startswith("progress=end"):
                    if progress_callback:
                        progress_callback(1.0)

        proc.wait()
        stderr_thread.join(timeout=2.0)

    except Exception:
        proc.kill()
        raise
    finally:
        try:
            if proc.stdout:
                proc.stdout.close()
        except Exception:
            pass
        try:
            if proc.stderr:
                proc.stderr.close()
        except Exception:
            pass

    if proc.returncode != 0:
        err_msg = "".join(stderr_lines)[-1500:]
        raise RuntimeError(f"FFmpeg accelerated export failed with code {proc.returncode}: {err_msg}")

    if not os.path.exists(output_filepath) or os.path.getsize(output_filepath) < 1000:
        raise RuntimeError(f"Render output file was not produced or is empty: {output_filepath}")

    return output_filepath
