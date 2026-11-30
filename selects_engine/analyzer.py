"""Lightweight sampled moment analyzer for Neptune Multi-Source Selects Engine V1.

Inspects candidate moments using low-overhead OpenCV frame sampling, evaluating sharpness,
luminance, exposure, motion dynamics, and visual stability without heavy neural networks.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import uuid
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

from core_contracts import ObservationState
from editing_core.models import MediaAsset
from editing_core.provenance import content_sha256, object_sha256
from .models import QualitySignals, SourceMoment


class MomentAnalyzer:
    """Fast, deterministic sampled analyzer for SourceMoments."""

    def __init__(self, *, sample_count: int = 3, analysis_width: int = 320, cache_dir=None):
        self.sample_count = max(2, sample_count)
        self.analysis_width = analysis_width
        self.cache_dir = Path(cache_dir).resolve() if cache_dir is not None else None
        self._cache = {}
        self._implementation = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        self.cache_stats = {"hits": 0, "misses": 0, "invalid_records": 0}

    def _restore(self, moment, key):
        record = self._cache.get(key)
        if record is None and self.cache_dir is not None:
            path = self.cache_dir / (key + ".json")
            if path.exists():
                try:
                    sealed = json.loads(path.read_text(encoding="utf-8"))
                    record = sealed["record"]
                    if sealed["sha256"] != object_sha256(record) or record["key"] != key:
                        raise ValueError("Analysis cache identity changed")
                    QualitySignals.model_validate(record["quality_signals"])
                except (OSError, ValueError, KeyError, TypeError):
                    record = None
                    self.cache_stats["invalid_records"] += 1
        if record is None:
            self.cache_stats["misses"] += 1
            return False
        moment.quality_signals = QualitySignals.model_validate(record["quality_signals"])
        # Audio availability belongs to the current authoritative asset, not the
        # picture cache. Callers fill it after restoring this source evidence.
        moment.metadata.update(copy.deepcopy(record["metadata"]))
        moment.analysis_states["technical_quality"] = ObservationState.AVAILABLE
        moment.analysis_states["motion"] = ObservationState.AVAILABLE
        moment.evidence.append(copy.deepcopy(record["evidence"]))
        self._cache[key] = copy.deepcopy(record)
        self.cache_stats["hits"] += 1
        return True

    def _remember(self, key, moment):
        record = {"key": key, "quality_signals": moment.quality_signals.model_dump(),
                  "metadata": {k: copy.deepcopy(moment.metadata[k]) for k in
                               ("perceptual_hash", "color_hist_16") if k in moment.metadata},
                  "evidence": copy.deepcopy(moment.evidence[-1])}
        self._cache[key] = record
        if self.cache_dir is None:
            return
        # A failed optional cache write must not become a media failure. No
        # ProjectManager state or history is involved in this cache boundary.
        stage = None
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            stage = self.cache_dir / (".analysis_" + uuid.uuid4().hex)
            stage.write_text(json.dumps({"record": record, "sha256": object_sha256(record)},
                                       allow_nan=False), encoding="utf-8")
            os.replace(stage, self.cache_dir / (key + ".json"))
        except OSError:
            pass
        finally:
            if stage is not None and stage.exists():
                try:
                    stage.unlink()
                except OSError:
                    pass

    def analyze_moment(
        self,
        moment: SourceMoment,
        asset: MediaAsset,
        media_filepath: str,
        *,
        source_sha256: Optional[str] = None,
    ) -> SourceMoment:
        """Analyzes a single moment and updates its quality signals."""
        abs_path = os.path.abspath(media_filepath)
        if not os.path.exists(abs_path):
            moment.analysis_states["technical_quality"] = ObservationState.FAILED
            moment.metadata["read_error"] = f"File not found: {abs_path}"
            return moment

        # Content hashes, not names/mtime/consumer framing, identify perception.
        # A batch computes each source hash once; direct calls verify it here.
        digest = source_sha256 or content_sha256(abs_path)
        cache_key = object_sha256({"source_sha256": digest,
                                  "start_us": moment.source_start_us,
                                  "end_us": moment.source_end_us,
                                  "samples": self.sample_count, "width": self.analysis_width,
                                  "implementation": self._implementation,
                                  "opencv": cv2.__version__, "numpy": np.__version__})
        if self._restore(moment, cache_key):
            moment.quality_signals.audio_available = bool(asset.has_audio)
            return moment

        cap = cv2.VideoCapture(abs_path)
        if not cap.isOpened():
            moment.analysis_states["technical_quality"] = ObservationState.FAILED
            moment.metadata["read_error"] = f"Could not open media: {abs_path}"
            return moment

        try:
            # Sample timestamps across moment interval (e.g. 15%, 50%, 85%)
            duration_us = moment.source_end_us - moment.source_start_us
            fractions = [0.15, 0.50, 0.85] if self.sample_count == 3 else [
                (i + 0.5) / self.sample_count for i in range(self.sample_count)
            ]
            sample_times_ms = [
                (moment.source_start_us + int(f * duration_us)) / 1000.0 for f in fractions
            ]

            grays: List[np.ndarray] = []
            sharpness_scores: List[float] = []
            luminances: List[float] = []

            for t_ms in sample_times_ms:
                cap.set(cv2.CAP_PROP_POS_MSEC, t_ms)
                ret, frame = cap.read()
                if not ret or frame is None or frame.size == 0:
                    continue

                # Resize to compact thumbnail for fast metrics
                h, w = frame.shape[:2]
                scale = self.analysis_width / max(w, 1)
                thumb = cv2.resize(frame, (self.analysis_width, max(1, int(h * scale))))
                gray = cv2.cvtColor(thumb, cv2.COLOR_BGR2GRAY)
                grays.append(gray)

                # 1. Laplacian variance for sharpness
                lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
                sharpness_scores.append(lap_var)

                # 2. Mean luminance
                luminances.append(float(np.mean(gray)))

            if not grays:
                moment.analysis_states["technical_quality"] = ObservationState.FAILED
                moment.metadata["read_error"] = "Failed to decode sampled frames"
                return moment

            avg_sharpness = float(np.mean(sharpness_scores))
            avg_luminance = float(np.mean(luminances))

            # Exposure quality score: penalizes extreme underexposure or overexposure
            # Ideal mean luminance ~ 60..180
            if avg_luminance < 25.0:
                exposure_score = max(0.0, avg_luminance / 25.0)
            elif avg_luminance > 225.0:
                exposure_score = max(0.0, (255.0 - avg_luminance) / 30.0)
            else:
                exposure_score = 1.0 - (abs(avg_luminance - 120.0) / 200.0)
            exposure_score = max(0.0, min(1.0, exposure_score))

            # Motion score: normalized frame difference between consecutive samples
            motion_scores: List[float] = []
            for i in range(len(grays) - 1):
                diff = np.mean(np.abs(grays[i + 1].astype(float) - grays[i].astype(float)))
                motion_scores.append(min(1.0, float(diff / 45.0)))
            avg_motion = float(np.mean(motion_scores)) if motion_scores else 0.2

            is_static = avg_motion < 0.02
            is_blurry = avg_sharpness < 15.0
            is_black = avg_luminance < 8.0

            # Visual stability: low luminance variance across samples
            lum_std = float(np.std(luminances)) if len(luminances) > 1 else 0.0
            visual_stability = max(0.0, min(1.0, 1.0 - (lum_std / 50.0)))

            signals = QualitySignals(
                sharpness=round(avg_sharpness, 2),
                mean_luminance=round(avg_luminance, 2),
                exposure_score=round(exposure_score, 4),
                motion_score=round(avg_motion, 4),
                is_static=is_static,
                is_blurry=is_blurry,
                is_black=is_black,
                audio_available=bool(asset.has_audio),
                visual_stability=round(visual_stability, 4),
                face_presence=None,   # Honestly NOT_ANALYZED
                speech_presence=None, # Honestly NOT_ANALYZED
            )

            # Compact perceptual hash for duplicate detection (8x8 thumbnail average hash)
            if grays:
                mid_gray = grays[len(grays) // 2]
                tiny = cv2.resize(mid_gray, (8, 8), interpolation=cv2.INTER_AREA)
                avg_val = np.mean(tiny)
                bit_string = "".join("1" if pixel > avg_val else "0" for pixel in tiny.flatten())
                moment.metadata["perceptual_hash"] = bit_string

                # Color histogram for color variety / diversity
                hist = cv2.calcHist([mid_gray], [0], None, [16], [0, 256])
                cv2.normalize(hist, hist)
                moment.metadata["color_hist_16"] = hist.flatten().tolist()

            moment.quality_signals = signals
            moment.analysis_states["technical_quality"] = ObservationState.AVAILABLE
            moment.analysis_states["motion"] = ObservationState.AVAILABLE

            # Add evidence item
            moment.evidence.append({
                "type": "sampled_analysis",
                "samples_analyzed": len(grays),
                "sharpness": round(avg_sharpness, 2),
                "luminance": round(avg_luminance, 2),
                "motion": round(avg_motion, 4),
                "source_sha256": digest,
                "source_interval_us": [moment.source_start_us, moment.source_end_us],
                "analysis_cache_key": cache_key,
                "method": "sampled_pixel_metrics_not_semantic_action_understanding",
            })
            self._remember(cache_key, moment)

        finally:
            cap.release()

        return moment

    def analyze_moments(
        self,
        moments: List[SourceMoment],
        assets_by_id: Dict[str, MediaAsset],
        path_resolver: Optional[callable] = None,
    ) -> List[SourceMoment]:
        """Analyzes a batch of moments against their respective media files."""
        hashes = {}
        for moment in moments:
            asset = assets_by_id.get(moment.media_id)
            if not asset:
                continue
            path = path_resolver(asset.resolver_uri) if path_resolver else asset.resolver_uri
            if os.path.exists(path) and path not in hashes:
                hashes[path] = content_sha256(path)
            self.analyze_moment(moment, asset, path, source_sha256=hashes.get(path))
        return moments
