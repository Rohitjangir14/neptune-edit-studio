"""Smart Reframe and Aspect Ratio Preservation Engine for Neptune.

Ensures source footage is NEVER non-uniformly stretched or distorted when
placed onto target canvases (e.g. 16:9 landscape footage onto 9:16 vertical reels).
Provides intelligent subject/face-aware framing, safe center-crop cover,
contain with background fill, and user-editable transform composition data.
"""
from __future__ import annotations

import enum
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

from editing_core.models import MediaAsset, Transform

_CASCADE_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "editing_knowledge_base", "color_grading", "models", "haarcascade_frontalface_default.xml")
)


class FramingMode(str, enum.Enum):
    AUTO_REFRAME = "AUTO_REFRAME"
    COVER = "COVER"
    CONTAIN = "CONTAIN"
    MANUAL = "MANUAL"


def _get_face_detector() -> Optional[cv2.CascadeClassifier]:
    if os.path.isfile(_CASCADE_PATH):
        detector = cv2.CascadeClassifier(_CASCADE_PATH)
        if not detector.empty():
            return detector
    return None


def detect_faces_in_clip(
    video_path: str,
    start_us: int,
    end_us: int,
    sample_count: int = 5,
) -> List[Tuple[float, float, float, float]]:
    """Detects frontal faces across sampled timestamps in a clip interval.

    Returns a list of normalized bounding boxes [x, y, w, h] in [0, 1].
    """
    abs_path = os.path.abspath(video_path)
    if not os.path.exists(abs_path):
        return []

    detector = _get_face_detector()
    if detector is None:
        return []

    cap = cv2.VideoCapture(abs_path)
    if not cap.isOpened():
        return []

    detected_faces: List[Tuple[float, float, float, float]] = []
    try:
        duration_us = max(1, end_us - start_us)
        fractions = (
            [0.2, 0.5, 0.8]
            if sample_count <= 3
            else [(i + 0.5) / sample_count for i in range(sample_count)]
        )

        for frac in fractions:
            sample_time_ms = (start_us + int(frac * duration_us)) / 1000.0
            cap.set(cv2.CAP_PROP_POS_MSEC, sample_time_ms)
            ret, frame = cap.read()
            if not ret or frame is None or frame.size == 0:
                continue

            fh, fw = frame.shape[:2]
            # Downscale frame for fast, low-overhead detection
            scale = 640.0 / max(fw, 1)
            small_w = 640
            small_h = max(1, int(fh * scale))
            small = cv2.resize(frame, (small_w, small_h))
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)

            faces = detector.detectMultiScale(
                gray,
                scaleFactor=1.1,
                minNeighbors=4,
                minSize=(24, 24),
            )

            for (x, y, w, h) in faces:
                norm_x = (x / scale) / fw
                norm_y = (y / scale) / fh
                norm_w = (w / scale) / fw
                norm_h = (h / scale) / fh
                detected_faces.append((norm_x, norm_y, norm_w, norm_h))
    finally:
        cap.release()

    return detected_faces


def compute_clip_framing(
    asset: MediaAsset,
    source_in_us: int,
    source_out_us: int,
    target_w: int = 1080,
    target_h: int = 1920,
    mode: FramingMode = FramingMode.AUTO_REFRAME,
    video_path: Optional[str] = None,
) -> Tuple[Transform, FramingMode]:
    """Computes an aspect-preserving Transform and framing mode for a clip.

    Ensures zero non-uniform stretch or squeeze.
    - If source matches target aspect: retains full frame (crop=None).
    - If source is landscape and target is vertical:
      - AUTO_REFRAME: centers on detected subject/face, or falls back to center crop.
      - COVER: safe center crop to target aspect ratio.
      - CONTAIN: uniform fit inside canvas without crop.
    """
    src_w = max(1, asset.width or 1920)
    src_h = max(1, asset.height or 1080)

    # Use actual decoded video dimensions if file is accessible (handles rotated videos)
    media_file = video_path or asset.resolver_uri
    if media_file and os.path.exists(media_file):
        try:
            cap = cv2.VideoCapture(media_file)
            if cap.isOpened():
                dw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                dh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                if dw > 0 and dh > 0:
                    src_w = dw
                    src_h = dh
            cap.release()
        except Exception:
            pass

    source_aspect = src_w / src_h
    target_aspect = target_w / target_h

    # 1. Matching aspect ratio (e.g. 9:16 into 9:16)
    if abs(source_aspect - target_aspect) < 0.02:
        return Transform(scale=1.0, x=0.0, y=0.0, crop=None), FramingMode.COVER

    # 2. Manual mode requested
    if mode == FramingMode.MANUAL:
        return Transform(scale=1.0, x=0.0, y=0.0, crop=None), FramingMode.MANUAL

    # 3. Contain mode requested
    if mode == FramingMode.CONTAIN:
        return Transform(scale=1.0, x=0.0, y=0.0, crop=None), FramingMode.CONTAIN

    # 4. Landscape -> Vertical (source_aspect > target_aspect)
    # E.g. 16:9 source (3840x2160) into 9:16 target (2160x3840)
    # Vertical crop window spans full source height (crop_h = src_h),
    # with width crop_w = src_h * target_aspect.
    if source_aspect > target_aspect:
        crop_w_px = src_h * target_aspect
        crop_w_norm = crop_w_px / src_w
        half_w = crop_w_norm / 2.0

        target_center_x = 0.5  # default center crop
        has_reliable_face = False

        if mode == FramingMode.AUTO_REFRAME and media_file and os.path.exists(media_file):
            faces = detect_faces_in_clip(media_file, source_in_us, source_out_us, sample_count=5)
            if faces:
                # Check if multiple faces span wider than the vertical crop window
                min_face_left = min(fx for (fx, fy, fw, fh) in faces)
                max_face_right = max(fx + fw for (fx, fy, fw, fh) in faces)
                face_span = max_face_right - min_face_left

                if face_span > crop_w_norm:
                    # Requirement 7: Cannot survive vertical crop without cutting off subjects -> CONTAIN fallback
                    return Transform(scale=1.0, x=0.0, y=0.0, crop=None), FramingMode.CONTAIN

                # Calculate horizontal centers of detected faces
                face_centers_x = [fx + fw / 2.0 for (fx, fy, fw, fh) in faces]
                target_center_x = float(np.median(face_centers_x))

                # Ensure crop window does not cut off face margins
                if target_center_x - half_w > min_face_left:
                    target_center_x = min_face_left + half_w
                elif target_center_x + half_w < max_face_right:
                    target_center_x = max_face_right - half_w

                has_reliable_face = True

        # Clamp center so crop window stays strictly inside [0.0, 1.0]
        min_center = half_w
        max_center = 1.0 - half_w
        clamped_center_x = max(min_center, min(max_center, target_center_x))

        left = max(0.0, round(clamped_center_x - half_w, 6))
        right = max(0.0, round(1.0 - (clamped_center_x + half_w), 6))

        crop = {
            "left": left,
            "right": right,
            "top": 0.0,
            "bottom": 0.0,
        }
        resolved_mode = FramingMode.AUTO_REFRAME if mode == FramingMode.AUTO_REFRAME and has_reliable_face else FramingMode.COVER
        return Transform(scale=1.0, x=0.0, y=0.0, crop=crop), resolved_mode

    # 5. Vertical -> Landscape (source_aspect < target_aspect)
    # Horizontal crop window spans full source width, with height crop_h = src_w / target_aspect.
    crop_h_px = src_w / target_aspect
    crop_h_norm = crop_h_px / src_h
    half_h = crop_h_norm / 2.0

    target_center_y = 0.5
    min_center_y = half_h
    max_center_y = 1.0 - half_h
    clamped_center_y = max(min_center_y, min(max_center_y, target_center_y))

    top = max(0.0, round(clamped_center_y - half_h, 6))
    bottom = max(0.0, round(1.0 - (clamped_center_y + half_h), 6))

    crop = {
        "left": 0.0,
        "right": 0.0,
        "top": top,
        "bottom": bottom,
    }
    return Transform(scale=1.0, x=0.0, y=0.0, crop=crop), FramingMode.COVER
