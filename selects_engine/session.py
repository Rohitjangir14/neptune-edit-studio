"""Autonomous orchestration session for Neptune Multi-Source Selects Engine V1.

Coordinates the complete multi-source selects pipeline:
Media Registration -> Segmentation -> Sampled Analysis -> Conservative Bad Footage Filtering ->
Perceptual Duplicate Detection -> Explainable Scoring -> Budget & Diversity Allocation ->
Arc Ordering -> Canonical EditPlan Compilation.
"""
from __future__ import annotations

import hashlib
import os
import uuid
from typing import Any, Dict, List, Optional, Tuple, Union

from core_contracts import EditorialSignal
from editing_core.actions import EditPlan
from editing_core.models import CanonicalTimeline, MediaAsset
from media_probe import probe_media_metadata, validate_video_metadata, MediaProbeError

from .analyzer import MomentAnalyzer
from .budget import SelectBudgetSelector
from .duplicates import DuplicateDetector
from .filter import BadFootageFilter
from .models import (
    DuplicateGroup,
    OrderedSelectSequence,
    SelectScoreBreakdown,
    SelectsBudget,
    SelectsReport,
    SourceMoment,
)
from .orderer import SelectOrderer
from .plan_builder import SelectsPlanBuilder
from .segmenter import SourceSegmenter


def to_managed_relative_uri(filepath: str) -> str:
    """Converts a filepath to a managed relative URI compliant with MediaAsset validation."""
    norm = filepath.replace("\\", "/")
    parts = norm.split("/")
    if not norm.startswith("/") and ":" not in parts[0] and ".." not in parts:
        return norm

    try:
        rel = os.path.relpath(filepath, os.getcwd()).replace("\\", "/")
        rel_parts = rel.split("/")
        if not rel.startswith("/") and ":" not in rel_parts[0] and ".." not in rel_parts:
            return rel
    except Exception:
        pass

    raise ValueError("Media must be imported into the managed project before selecting it")


def register_media_path(filepath: str) -> MediaAsset:
    """Probes a video file and constructs an authoritative MediaAsset with a stable media_id."""
    abs_path = os.path.abspath(filepath)
    meta = probe_media_metadata(abs_path)
    # ffprobe is optional on desktop installations. Probe the actual stream via
    # the bundled decoding dependency instead of inventing zero-duration media.
    try:
        validate_video_metadata(meta)
    except MediaProbeError:
        import av
        with av.open(abs_path) as container:
            if not container.streams.video:
                raise ValueError("Source has no playable video stream")
            video = container.streams.video[0]
            rate = video.average_rate or video.base_rate
            duration = float(video.duration * video.time_base) if video.duration is not None else (
                float(container.duration / av.time_base) if container.duration is not None else 0)
            if duration <= 0 or rate is None or rate <= 0:
                raise ValueError("Source video duration/frame rate is unavailable")
            meta.update(duration=duration, fps=float(rate), width=video.width, height=video.height,
                        fps_num=rate.numerator, fps_den=rate.denominator,
                        has_audio=bool(container.streams.audio),
                        audio_status="normal_audio" if container.streams.audio else "no_audio",
                        metadata_source="verified_pyav_stream_fallback")
            meta.pop("error", None)
        validate_video_metadata(meta)
    rel_uri = to_managed_relative_uri(filepath)

    # Content identity survives moves, timestamps and probe/FFmpeg version changes.
    from editing_core.provenance import content_sha256
    fingerprint = content_sha256(abs_path)
    media_id = f"media_{fingerprint[:16]}"

    duration_sec = float(meta.get("duration", 0.0) or 0.0)
    duration_us = int(round(duration_sec * 1_000_000))
    fps = float(meta["fps"])

    # Calculate fps numerator / denominator
    from editing_core.timebase import fps_fraction
    rate = fps_fraction(fps)
    fps_num, fps_den = int(meta.get("fps_num") or rate.numerator), int(meta.get("fps_den") or rate.denominator)

    has_audio = bool(meta.get("has_audio"))
    if meta.get("audio_status") == "no_audio":
        has_audio = False

    return MediaAsset(
        media_id=media_id,
        resolver_uri=rel_uri,
        original_name=os.path.basename(filepath),
        fingerprint=fingerprint,
        duration_us=duration_us,
        width=int(meta["width"]),
        height=int(meta["height"]),
        fps_num=fps_num,
        fps_den=fps_den,
        has_audio=has_audio,
        probe_status="probed_valid" if duration_us > 0 else "probe_failed",
    )


class MultiSourceSelectsSession:
    """High-level autonomous multi-source reel planner."""

    def __init__(
        self,
        *,
        budget: Optional[SelectsBudget] = None,
        segmenter: Optional[SourceSegmenter] = None,
        analyzer: Optional[MomentAnalyzer] = None,
        bad_filter: Optional[BadFootageFilter] = None,
        duplicate_detector: Optional[DuplicateDetector] = None,
        scorer: Optional[Any] = None,
        orderer: Optional[SelectOrderer] = None,
        plan_builder: Optional[SelectsPlanBuilder] = None,
    ):
        self.budget = budget or SelectsBudget()
        self.segmenter = segmenter or SourceSegmenter()
        self.analyzer = analyzer or MomentAnalyzer()
        self.bad_filter = bad_filter or BadFootageFilter()
        self.duplicate_detector = duplicate_detector or DuplicateDetector()
        if scorer is None:
            from .scorer import SelectScorer
            self.scorer = SelectScorer()
        else:
            self.scorer = scorer
        self.orderer = orderer or SelectOrderer()
        self.plan_builder = plan_builder or SelectsPlanBuilder()

    def run(
        self,
        sources: List[Union[str, MediaAsset]],
        *,
        transcripts: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        editorial_signals: Optional[List[EditorialSignal]] = None,
        expected_revision: int = 1,
        current_timeline: Optional[CanonicalTimeline] = None,
        clear_existing: bool = True,
        path_resolver: Optional[callable] = None,
    ) -> Tuple[SelectsReport, EditPlan, OrderedSelectSequence]:
        """Executes the autonomous multi-source selects pipeline."""
        session_id = f"sess_{uuid.uuid4().hex[:8]}"

        # 1. Register media assets
        media_assets: Dict[str, MediaAsset] = {}
        for item in sources:
            if isinstance(item, str):
                asset = register_media_path(item)
            elif isinstance(item, MediaAsset):
                asset = item
            else:
                raise TypeError(f"Unsupported source item type: {type(item)}")
            media_assets[asset.media_id] = asset

        assets_list = list(media_assets.values())

        # 2. Segment into candidate moments
        all_moments = self.segmenter.segment_assets(assets_list, transcripts)

        # 3. Analyze moments with low-overhead sampling
        self.analyzer.analyze_moments(all_moments, media_assets, path_resolver)

        # 4. Conservative bad footage filter
        usable_candidates, rejected_moments = self.bad_filter.filter_moments(all_moments)

        # 5. Duplicate and near-duplicate detection
        annotated_candidates, duplicate_groups = self.duplicate_detector.detect_duplicates(usable_candidates)

        # 6. Score candidate moments
        self.scorer.score_moments(annotated_candidates, editorial_signals)

        # 7. Select moments within duration & diversity budget
        budget_selector = SelectBudgetSelector(self.budget)
        accepted_selects, source_coverage, warnings = budget_selector.select(annotated_candidates)

        # 8. Order accepted selects into narrative sequence
        ordered_sequence = self.orderer.order(accepted_selects, editorial_signals)

        # 9. Build canonical EditPlan
        plan = self.plan_builder.build_plan(
            sequence=ordered_sequence,
            media_assets=media_assets,
            expected_revision=expected_revision,
            current_timeline=current_timeline,
            clear_existing=clear_existing,
            plan_id=f"plan_{session_id}",
        )

        # 10. Assemble inspectable report
        score_breakdowns: Dict[str, SelectScoreBreakdown] = {
            m.moment_id: m.score_breakdown
            for m in all_moments
            if m.score_breakdown is not None
        }

        report = SelectsReport(
            session_id=session_id,
            policy_version="selects_engine_v1",
            target_duration_us=self.budget.target_duration_us,
            selected_total_duration_us=ordered_sequence.total_duration_us,
            all_moments=all_moments,
            accepted_selects=accepted_selects,
            rejected_moments=rejected_moments,
            duplicate_groups=duplicate_groups,
            score_breakdowns=score_breakdowns,
            source_coverage=source_coverage,
            source_diversity_count=len(source_coverage),
            warnings=warnings,
        )

        return report, plan, ordered_sequence
