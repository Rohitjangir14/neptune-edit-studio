"""Video rendering: read frames with OpenCV, composite cached overlays,
write a silent intermediate video, then mux the original audio with FFmpeg.

Key correctness points:
- OpenCV reads BGR; we convert to RGB for Pillow, then back to BGR for writing.
- Rotation: phone videos with 90/270 rotation metadata are rotated so frames
  match the displayed orientation before compositing.
- We stream frames (read/process/write one at a time) — the whole video is
  never loaded into RAM.
- Final audio comes from the ORIGINAL source video, not the Whisper WAV.
"""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Callable

import cv2
import numpy as np
from PIL import Image

from . import ffmpeg_utils, video_utils
from .subtitle_renderer import CaptionRenderer
from .transcription import CaptionGroup

log = logging.getLogger("substile.video")

# Progress callback signature: (phase: str, fraction: float 0..1) -> None
ProgressFn = Callable[[str, float], None]


def _rotate_frame(frame: np.ndarray, rotation: int) -> np.ndarray:
    """Rotate frame based on display rotation metadata.

    Handles 90, 270, -90, -270, 180, -180 degrees.
    Note: Some OpenCV builds auto-apply rotation, so this may be a no-op
    if the frame is already in the correct orientation.
    """
    if rotation in (90, -270):
        return cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
    if rotation in (270, -90):
        return cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE)
    if rotation in (180, -180):
        return cv2.rotate(frame, cv2.ROTATE_180)
    return frame


def render_video(
    input_video: str,
    groups: list[CaptionGroup],
    renderer: CaptionRenderer,
    metadata: dict,
    silent_out: str,
    *,
    progress: ProgressFn | None = None,
) -> str:
    """Render captions into a silent intermediate MP4. Returns its path."""
    width = int(metadata["width"])
    height = int(metadata["height"])
    fps = float(metadata["fps"])
    rotation = int(metadata.get("rotation", 0))
    needs_fix = bool(metadata.get("needs_rotation_fix", False))
    video_duration = float(metadata.get("duration", 0.0))

    # Diagnostic logging
    log.info("Render: %dx%d @ %.3f fps, duration=%.2fs, rotation=%d, needs_fix=%s",
             width, height, fps, video_duration, rotation, needs_fix)

    # Check if OpenCV already auto-applies the rotation.
    # Some OpenCV builds read rotated frames in display orientation, making
    # our manual rotation redundant (and causing dimension mismatches).
    cap_check = cv2.VideoCapture(input_video)
    if cap_check.isOpened():
        ok_check, first_frame = cap_check.read()
        cap_check.release()
        if ok_check and first_frame is not None:
            fh, fw = first_frame.shape[:2]
            # If the raw frame dimensions already match the target (display)
            # dimensions, OpenCV has auto-applied the rotation.
            if fw == width and fh == height:
                if needs_fix:
                    log.info("Render: OpenCV already auto-applied rotation %d; "
                             "skipping manual rotation", rotation)
                    needs_fix = False
            elif needs_fix and rotation in (90, 270, -90, -270):
                # Raw frame is in storage orientation; we need to rotate.
                log.info("Render: OpenCV did NOT auto-apply rotation; "
                         "will rotate manually")
    if groups:
        log.info("Render: %d caption groups, first=%.2fs, last=%.2fs",
                 len(groups), groups[0].start, groups[-1].end)
    else:
        log.warning("Render: NO caption groups to render!")

    # Use mp4v for the intermediate; final encode to H.264 happens in mux step.
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(silent_out, fourcc, fps, (width, height))
    if not writer.isOpened():
        raise RuntimeError(f"OpenCV could not open video writer for {silent_out}")

    cap = cv2.VideoCapture(input_video)
    if not cap.isOpened():
        writer.release()
        raise RuntimeError(f"OpenCV could not open input video: {input_video}")

    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    frame_idx = 0
    time_base = 1.0 / fps if fps > 0 else 1.0 / 30.0

    # Track caption visibility for diagnostics
    caption_visible_count = 0

    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break

            if needs_fix:
                frame = _rotate_frame(frame, rotation)

            # BGR -> RGB for Pillow.
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            pil = Image.fromarray(rgb)

            t = frame_idx * time_base
            composited = renderer.composite(pil, t)

            # Track if a caption was visible
            gi = renderer.group_index_at(t)
            if gi >= 0:
                caption_visible_count += 1

            # RGBA -> RGB -> BGR for OpenCV writer.
            composited_rgb = composited.convert("RGB")
            out_bgr = cv2.cvtColor(np.array(composited_rgb), cv2.COLOR_RGB2BGR)
            writer.write(out_bgr)

            frame_idx += 1
            if progress and total > 0 and (frame_idx % 30 == 0 or frame_idx == total):
                progress("Rendering captions", frame_idx / total)
    finally:
        cap.release()
        writer.release()

    log.info("Rendered %d frames to %s (captions visible on %d frames, %.1f%%)",
             frame_idx, silent_out, caption_visible_count,
             100.0 * caption_visible_count / max(1, frame_idx))
    if groups:
        log.info("Final caption ends at %.2fs / video duration %.2fs",
                 groups[-1].end, video_duration)
    return silent_out


def finalize(
    silent_video: str,
    original_video: str,
    output_path: str,
    *,
    quality: str = "Balanced",
) -> str:
    """Mux rendered video with original audio and encode final H.264/AAC MP4."""
    from . import config

    preset = config.QUALITY_PRESETS.get(quality, config.QUALITY_PRESETS[config.DEFAULT_QUALITY])
    ffmpeg_utils.mux_video_audio(
        silent_video, original_video, output_path,
        crf=preset["crf"], preset=preset["preset"],
    )
    log.info("Final video written to %s", output_path)
    return output_path


def _normalize_to_cfr(
    input_video: str,
    metadata: dict,
    work_dir: Path,
) -> tuple[str, dict]:
    """Normalize a potentially VFR video to constant frame rate.

    Phone videos often have variable frame rates (e.g. avg_frame_rate=29.976
    but r_frame_rate=30/1). OpenCV reads frames at a fixed FPS, so VFR causes
    the computed timestamp (frame_idx / fps) to drift from the actual
    presentation time, making subtitles appear out of sync.

    This function uses FFmpeg to re-encode the video with a constant frame
    rate, ensuring every frame is exactly 1/fps seconds apart. The audio is
    copied from the original.

    Returns (normalized_video_path, updated_metadata).
    """
    fps = float(metadata["fps"])
    # Check if the video is already CFR by comparing r_frame_rate and avg_frame_rate
    probe = ffmpeg_utils.probe(input_video)
    vstream = next((s for s in probe.get("streams", []) if s.get("codec_type") == "video"), None)
    if vstream:
        r_rate = vstream.get("r_frame_rate", "30/1")
        avg_rate = vstream.get("avg_frame_rate", "30/1")
        from .video_utils import parse_fps
        r_fps = parse_fps(r_rate)
        avg_fps = parse_fps(avg_rate)
        # If they're very close, no normalization needed
        if abs(r_fps - avg_fps) < 0.01:
            log.info("Video is already CFR (%.3f fps), skipping normalization", r_fps)
            return input_video, metadata

        log.info("VFR detected: r_frame_rate=%.3f, avg_frame_rate=%.3f -> normalizing to CFR %.3f",
                 r_fps, avg_fps, r_fps)
        # Use the r_frame_rate as the target CFR
        target_fps = r_fps
    else:
        return input_video, metadata

    normalized = str(work_dir / "normalized_cfr.mp4")
    # Re-encode video with constant fps, copy audio
    cmd = [
        "ffmpeg", "-y", "-i", input_video,
        "-r", f"{target_fps:.3f}",
        "-c:v", "libx264", "-preset", "fast", "-crf", "18",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        normalized,
    ]
    subprocess.run(cmd, capture_output=True, timeout=600, check=True)
    log.info("Normalized to CFR: %s", normalized)

    # Update metadata for the normalized video
    new_meta = dict(metadata)
    new_meta["fps"] = target_fps
    # Re-probe to get accurate duration and dimensions
    new_probe = ffmpeg_utils.probe(normalized)
    new_vstream = next((s for s in new_probe.get("streams", []) if s.get("codec_type") == "video"), None)
    if new_vstream:
        new_meta["duration"] = float(new_probe["format"].get("duration", metadata["duration"]))
        # Check rotation of normalized video
        from .video_utils import _stream_rotation
        new_rotation = _stream_rotation(new_vstream)
        new_meta["rotation"] = new_rotation
        new_meta["needs_rotation_fix"] = new_rotation in (90, 270, -90, -270)
        if new_meta["needs_rotation_fix"]:
            new_meta["width"] = int(new_vstream.get("height", 0))
            new_meta["height"] = int(new_vstream.get("width", 0))
        else:
            new_meta["width"] = int(new_vstream.get("width", 0))
            new_meta["height"] = int(new_vstream.get("height", 0))

    return normalized, new_meta


def render_full_pipeline(
    input_video: str,
    groups: list[CaptionGroup],
    renderer: CaptionRenderer,
    metadata: dict,
    output_path: str,
    *,
    quality: str = "Balanced",
    work_dir: Path,
    progress: ProgressFn | None = None,
) -> str:
    """Run the full render+mux pipeline. Returns the final MP4 path.

    Steps:
    1. Normalize VFR video to CFR (if needed) for accurate frame timing.
    2. Render captions into a silent intermediate video.
    3. Mux with original audio.
    """
    # Step 1: Normalize to CFR if the video is variable frame rate.
    if progress:
        progress("Normalizing video", 0.0)
    render_source, render_meta = _normalize_to_cfr(input_video, metadata, work_dir)

    # Step 2: Render captions.
    silent = str(work_dir / "rendered_silent.mp4")
    if progress:
        progress("Rendering captions", 0.0)
    render_video(render_source, groups, renderer, render_meta, silent, progress=progress)

    # Step 3: Mux with original audio from the ORIGINAL video (not normalized).
    if progress:
        progress("Encoding video", 0.5)
    finalize(silent, input_video, output_path, quality=quality)
    if progress:
        progress("Finalizing", 1.0)
    return output_path
