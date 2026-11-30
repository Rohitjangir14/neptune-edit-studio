"""Canonical EditPlan builder for Neptune Multi-Source Selects Engine V1.

Translates an OrderedSelectSequence into an authoritative canonical EditPlan using
additive ADD_SOURCE_CLIP actions without bypassing EditEngine or CanonicalTimeline.
"""
from __future__ import annotations

import uuid
from typing import Dict, List, Optional

from core_contracts import TimeDomain
from editing_core.actions import ActionInterval, ActionType, EditAction, EditPlan, PlanOrigin
from editing_core.models import CanonicalTimeline, MediaAsset
from .models import OrderedSelectSequence


from editing_core.smart_reframe import compute_clip_framing, FramingMode
from editing_core.rendering import output_dimensions


class SelectsPlanBuilder:
    """Compiles ordered selects into an authoritative canonical EditPlan."""

    def build_plan(
        self,
        sequence: OrderedSelectSequence,
        media_assets: Dict[str, MediaAsset],
        expected_revision: int,
        current_timeline: Optional[CanonicalTimeline] = None,
        *,
        clear_existing: bool = True,
        plan_id: Optional[str] = None,
        default_framing_mode: FramingMode = FramingMode.AUTO_REFRAME,
        include_audio: bool = True,
    ) -> EditPlan:
        """Constructs an EditPlan that assembles the multi-source reel onto the canonical timeline."""
        if not isinstance(include_audio, bool):
            raise ValueError("include_audio must be an explicit boolean")
        actions: List[EditAction] = []
        pid = plan_id or f"plan_selects_{uuid.uuid4().hex[:8]}"

        # 1. Optionally clear existing timeline track if requested and non-empty
        cursor_us = 0
        if current_timeline and current_timeline.duration_us > 0:
            if clear_existing:
                # Check for locked items
                video_track = current_timeline.track("video")
                if not video_track.locked and not any(it.locked for it in video_track.items):
                    actions.append(
                        EditAction(
                            action_id=f"{pid}_clear_existing",
                            action_type=ActionType.REMOVE_RANGE,
                            interval=ActionInterval(
                                start_us=0,
                                end_us=current_timeline.duration_us,
                                time_domain=TimeDomain.OUTPUT_TIMELINE_TIME,
                            ),
                            parameters={"ripple": True},
                            reason="Clear existing timeline items to initialize multi-source reel",
                            origin=PlanOrigin.RULE,
                        )
                    )
            else:
                cursor_us = current_timeline.duration_us

        # 2. Append each selected moment sequentially as ADD_SOURCE_CLIP
        for idx, moment in enumerate(sequence.items):
            asset = media_assets.get(moment.media_id)
            if not asset:
                raise ValueError(f"Selected moment references unregistered media: {moment.media_id}")

            output_start_us = cursor_us
            output_end_us = cursor_us + moment.duration_us
            cursor_us = output_end_us

            has_audio = asset.has_audio is True

            # Compute aspect-preserving smart reframe transform
            target_w, target_h = output_dimensions(current_timeline, {})
            transform, framing_mode = compute_clip_framing(
                asset=asset,
                source_in_us=moment.source_start_us,
                source_out_us=moment.source_end_us,
                target_w=target_w,
                target_h=target_h,
                mode=default_framing_mode,
                video_path=asset.resolver_uri,
            )

            actions.append(
                EditAction(
                    action_id=f"{pid}_clip_{idx}_{moment.moment_id[:12]}",
                    action_type=ActionType.ADD_SOURCE_CLIP,
                    interval=ActionInterval(
                        start_us=output_start_us,
                        end_us=output_end_us,
                        time_domain=TimeDomain.OUTPUT_TIMELINE_TIME,
                    ),
                    parameters={
                        "media_id": moment.media_id,
                        "media": asset.model_dump(),
                        "source_in_us": moment.source_start_us,
                        "source_out_us": moment.source_end_us,
                        "include_audio": has_audio and include_audio,
                        "ripple": False,
                        "transform": transform.model_dump(),
                        "framing_mode": framing_mode.value,
                    },
                    reason=(
                        moment.score_breakdown.explanation
                        if moment.score_breakdown
                        else f"Add select from {asset.original_name}"
                    ),
                    confidence=moment.confidence,
                    evidence=moment.evidence,
                    metadata={
                        "moment_id": moment.moment_id,
                        "source_name": asset.original_name,
                        "sequence_index": idx,
                        "framing_mode": framing_mode.value,
                        "source_audio_policy": "preserve" if include_audio else "music_only",
                    },
                    origin=PlanOrigin.RULE,
                )
            )

        return EditPlan(
            plan_id=pid,
            contract_version="1.0.0",
            project_id="default_project",
            expected_revision=expected_revision,
            actions=actions,
            origin=PlanOrigin.RULE,
            summary=f"Multi-source reel with {len(sequence.items)} shots ({sequence.total_duration_us / 1e6:.1f}s)",
            relevant_media_ids=list(media_assets.keys()),
            requires_user_approval=False,
            validation_status="proposed",
        )
