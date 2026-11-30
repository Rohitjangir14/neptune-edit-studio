from __future__ import annotations

import copy
import hashlib
import uuid
from typing import Any, Dict, Iterable, List, Optional

from pydantic import ValidationError

from core_contracts import TimeDomain
from project_manager import StaleRevisionError
from .actions import ActionType, EditAction, EditPlan
from .adapters import legacy_state_to_timeline, timeline_to_legacy_state
from .capabilities import capability_registry
from .models import CanonicalTimeline, MediaAsset, Provenance, TimelineItem, TimelineTrack, TimelineWord, Transform
from .composition import AnimatedProperty, CompositionLayer, DerivedVisualAsset, Keyframe, LayerType, Transform2D, VisualTrack
from .migrations import migrate_timeline_dict


class PlanApplyError(ValueError):
    def __init__(self, message: str, *, code: str = "invalid_edit_plan", details: Optional[dict] = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


class PlanConflictError(PlanApplyError):
    def __init__(self, expected: int, current: int):
        super().__init__(
            f"Edit plan targets revision {expected}, but the project is at revision {current}.",
            code="stale_revision", details={"expected_revision": expected, "current_revision": current},
        )


def _new_id(base: str, action_id: str, suffix: str) -> str:
    return f"{base}_{suffix}_{action_id[-6:]}"


def _copy_item(item: TimelineItem, **changes) -> TimelineItem:
    data = item.model_dump()
    data.update(changes)
    return TimelineItem.model_validate(data)


def _source_delta(item: TimelineItem, timeline_delta_us: int) -> int:
    return int(round(timeline_delta_us * item.speed_num / item.speed_den))


def _require_output_domain(action: EditAction) -> None:
    if action.interval and action.interval.time_domain != TimeDomain.OUTPUT_TIMELINE_TIME:
        raise PlanApplyError(
            f"{action.action_type.value} requires output timeline time; received {action.interval.time_domain.value}.",
            code="wrong_time_domain", details={"action_id": action.action_id},
        )


def _provenance(action: EditAction) -> Provenance:
    return Provenance(origin=action.origin.value, reason=action.reason,
                      confidence=action.confidence, evidence=copy.deepcopy(action.evidence), priority=action.priority)


class EditEngine:
    """Pure action executor plus one-shot ProjectManager transaction integration."""

    def __init__(self):
        self.capabilities = capability_registry()

    def dry_run(self, state: Dict[str, Any], plan: EditPlan) -> Dict[str, Any]:
        current_revision = int(state.get("revision", 1))
        if plan.expected_revision != current_revision:
            raise PlanConflictError(plan.expected_revision, current_revision)
        timeline = legacy_state_to_timeline(state)
        before = timeline.model_dump(mode="json")
        applied: list[dict] = []
        rejected: list[dict] = []
        unsupported = [name for name in plan.required_capabilities if name not in self.capabilities["actions"]]
        if unsupported:
            rejected.append({"action_id": None, "action_type": None, "code": "capability_unavailable",
                             "message": f"Required capabilities are unavailable: {unsupported}",
                             "details": {"unsupported_capabilities": unsupported}})
        work = timeline.model_copy(deep=True)
        completed_ids: set[str] = set()
        for action in plan.actions:
            try:
                missing = [item for item in action.preconditions if item not in completed_ids]
                if missing:
                    raise PlanApplyError(f"Action preconditions were not satisfied: {missing}", code="precondition_failed",
                                         details={"missing_action_ids": missing})
                work = self.apply_action(work, action)
                applied.append({"action_id": action.action_id, "action_type": action.action_type.value})
                completed_ids.add(action.action_id)
            except (PlanApplyError, KeyError, ValidationError, ValueError) as exc:
                rejected.append({
                    "action_id": action.action_id, "action_type": action.action_type.value,
                    "code": getattr(exc, "code", "action_rejected"), "message": str(exc),
                    "details": getattr(exc, "details", {}),
                })
        from sequence_color.contracts import validate_stack
        try:validate_stack(state,work)
        except ValueError as exc:rejected.append({"action_id":None,"code":"color_stack_conflict","message":str(exc)})
        after = work.model_dump(mode="json")
        return {
            "valid": not rejected, "plan_id": plan.plan_id,
            "expected_revision": plan.expected_revision, "applied_actions": applied,
            "rejected_actions": rejected, "conflicts": [item for item in rejected if item["code"] in ("locked_target", "overlap")],
            "unsupported_capabilities": unsupported,
            "transition_reconciliation": {"removed": sorted({e["transition_id"] for e in before.get("composition",{}).get("transitions",[])}-{e["transition_id"] for e in after.get("composition",{}).get("transitions",[])})},
            "diff": self._diff_summary(before, after), "timeline": after if not rejected else None,
        }

    def validate(self, state: Dict[str, Any], plan: EditPlan) -> Dict[str, Any]:
        report = self.dry_run(state, plan)
        report.pop("timeline", None)
        return report

    def apply_plan(self, project_manager, plan: EditPlan, description: Optional[str] = None) -> Dict[str, Any]:
        state = project_manager.get_state()
        report = self.dry_run(state, plan)
        if not report["valid"]:
            raise PlanApplyError("Edit plan was rejected; no changes were committed.", details=report)
        timeline = CanonicalTimeline.model_validate(migrate_timeline_dict(report["timeline"]))
        from .caption_editing import CaptionEditError, validate_bound_media
        from .media import resolve_canonical_media
        caption_targets = set()
        for action in plan.actions:
            if action.action_type in (ActionType.UPDATE_CAPTION_TEXT, ActionType.REVISE_CAPTION_ALIGNMENT, ActionType.SPLIT_CAPTION, ActionType.MERGE_CAPTIONS,
                                      ActionType.UPDATE_CAPTION_ACCESSIBILITY, ActionType.UPDATE_SOUND_EVENT):
                caption_targets.update(action.target_ids)
                if action.action_type == ActionType.SPLIT_CAPTION and action.target_ids:
                    caption_targets.add(f'{action.target_ids[0]}_split_{action.action_id}')
            elif action.action_type == ActionType.ADD_CAPTION:
                caption_targets.add(str(action.parameters.get("item_id") or f"caption_{action.action_id}"))
            elif action.action_type == ActionType.ADD_SOUND_EVENT:
                caption_targets.add(str(action.parameters.get('item_id')))
        try:
            validate_bound_media(timeline, resolve_canonical_media, caption_targets)
            from .caption_annotations import validate_media
            annotation_targets={str(a.parameters['item_id']) if a.action_type==ActionType.ADD_SOUND_EVENT else a.target_ids[0]
                for a in plan.actions if a.action_type in (ActionType.UPDATE_CAPTION_ACCESSIBILITY,ActionType.ADD_SOUND_EVENT,ActionType.UPDATE_SOUND_EVENT)}
            validate_media(timeline,resolve_canonical_media,annotation_targets)
        except CaptionEditError as exc:
            raise PlanApplyError(str(exc), code=exc.code) from exc
        from .source_normalization import validate_media as validate_normalized_media
        try:
            validate_normalized_media(timeline,resolve_canonical_media)
        except (ValueError,OSError) as exc:
            raise PlanApplyError(str(exc),code='source_normalization_invalid') from exc
        timeline.project_revision = plan.expected_revision + 1
        projected = timeline_to_legacy_state(timeline, state)
        try:
            from .write_safety import validated_engine_commit
            with validated_engine_commit():
                updated = project_manager.update_state(
                    projected, description=description or f"Apply edit plan {plan.plan_id}",
                    expected_revision=plan.expected_revision,
                )
        except StaleRevisionError:
            current = int(project_manager.get_state().get("revision", 1))
            raise PlanConflictError(plan.expected_revision, current)
        # Persisted project revision is the source of truth inside the embedded timeline too.
        return {"status": "success", "plan_id": plan.plan_id, "revision": updated.get("revision"),
                "state": updated, "report": {k: v for k, v in report.items() if k != "timeline"}}

    def apply_action(self, timeline: CanonicalTimeline, action: EditAction) -> CanonicalTimeline:
        _require_output_domain(action)
        work = timeline.model_copy(deep=True)
        from .caption_annotations import apply_annotation
        from sequence_color.contracts import set_grade
        from .caption_operations import revise as revise_caption, split as split_caption, merge as merge_captions
        handlers = {
            ActionType.SET_SEQUENCE_COLOR: set_grade,
            ActionType.SPLIT_CLIP: self._split,
            ActionType.TRIM_CLIP_START: lambda t, a: self._trim(t, a, True),
            ActionType.TRIM_CLIP_END: lambda t, a: self._trim(t, a, False),
            ActionType.REMOVE_RANGE: self._remove_range,
            ActionType.MOVE_CLIP: self._move,
            ActionType.SET_TRANSFORM: self._set_transform,
            ActionType.SET_TRANSITION: self._set_transition,
            ActionType.RETIME_CLIP: self._retime_clip,
            ActionType.REPROFILE_RETIME_GROUP: self._reprofile_retime_group,
            ActionType.REMOVE_TRANSITION: self._remove_transition,
            ActionType.UNLOCK_TRANSITION: self._unlock_transition,
            ActionType.ADD_CAPTION: self._add_caption,
            ActionType.ADD_BROLL: self._add_broll,
            ActionType.UPDATE_CAPTION_STYLE: self._update_caption_style,
            ActionType.UPDATE_CAPTION_TEXT: self._update_caption_text,
            ActionType.REVISE_CAPTION_ALIGNMENT: revise_caption,
            ActionType.SPLIT_CAPTION: split_caption,
            ActionType.MERGE_CAPTIONS: merge_captions,
            ActionType.UPDATE_CAPTION_ACCESSIBILITY: apply_annotation,
            ActionType.ADD_SOUND_EVENT: apply_annotation,
            ActionType.UPDATE_SOUND_EVENT: apply_annotation,
            ActionType.UPDATE_OVERLAY: self._update_overlay,
            ActionType.SET_AUDIO_LEVEL: self._set_audio_level,
            ActionType.ADD_AUDIO_ITEM: self._add_audio_item,
            ActionType.UPDATE_AUDIO_ITEM: self._update_audio_item,
            ActionType.SET_AUDIO_MIX: self._set_audio_mix,
            ActionType.LOCK_TRACK: lambda t, a: self._set_track_lock(t, a, True),
            ActionType.UNLOCK_TRACK: lambda t, a: self._set_track_lock(t, a, False),
            ActionType.LOCK_ITEM: lambda t, a: self._set_item_lock(t, a, True),
            ActionType.UNLOCK_ITEM: lambda t, a: self._set_item_lock(t, a, False),
            ActionType.REMOVE_ITEM: self._remove_item,
            ActionType.UPDATE_PROJECT_SETTINGS: self._update_project_settings,
            ActionType.SET_OUTPUT_FORMAT: self._set_output_format,
            ActionType.CLEAR_UNUSED_MEDIA: self._clear_unused_media,
            ActionType.ADD_COMPOSITION_LAYER: self._add_composition_layer,
            ActionType.UPDATE_COMPOSITION_LAYER: self._update_composition_layer,
            ActionType.REMOVE_COMPOSITION_LAYER: self._remove_composition_layer,
            ActionType.ADD_SOURCE_CLIP: self._add_source_clip,
        }
        handlers[action.action_type](work, action)
        if action.action_type not in (ActionType.SET_TRANSITION,ActionType.REMOVE_TRANSITION):
            from .transitions import reconcile_transitions
            reconcile_transitions(work,timeline)
        result = CanonicalTimeline.model_validate(work.model_dump())
        # Bound captions retain their existing source/output mapping. This is a
        # rejection gate, not automatic caption alignment during timeline edits.
        from .caption_editing import CaptionEditError, validate_bound_captions
        source_actions = {
            ActionType.SPLIT_CLIP, ActionType.TRIM_CLIP_START, ActionType.TRIM_CLIP_END,
            ActionType.MOVE_CLIP, ActionType.REMOVE_RANGE, ActionType.RETIME_CLIP,
            ActionType.REPROFILE_RETIME_GROUP, ActionType.ADD_SOURCE_CLIP,
            ActionType.REMOVE_ITEM, ActionType.SET_TRANSFORM, ActionType.CLEAR_UNUSED_MEDIA,
            ActionType.REVISE_CAPTION_ALIGNMENT, ActionType.SPLIT_CAPTION, ActionType.MERGE_CAPTIONS,
        }
        if action.action_type in source_actions:
            try:
                validate_bound_captions(result)
            except CaptionEditError as exc:
                raise PlanApplyError(str(exc), code=exc.code) from exc
        from .write_safety import assert_locks
        assert_locks(timeline, result,
                     unlock_tracks=action.target_ids if action.action_type == ActionType.UNLOCK_TRACK else (),
                     unlock_items=action.target_ids if action.action_type == ActionType.UNLOCK_ITEM else (),
                     unlock_transitions=action.target_ids if action.action_type == ActionType.UNLOCK_TRANSITION else ())
        return result

    def _reprofile_retime_group(self, timeline, action):
        # Only an intact generated group can be recompiled. Never erase manual work.
        if len(action.target_ids) != 1:
            raise PlanApplyError("Reprofile requires one group member", code="invalid_target")
        track, member = timeline.item(action.target_ids[0])
        group = member.properties.get("retime_group")
        if track.kind != "video" or not group:
            raise PlanApplyError("Generated retime group required", code="invalid_target")
        pieces = [c for c in track.items if c.properties.get("retime_group") == group]
        self._assert_unlocked(track, pieces)
        pieces.sort(key=lambda c:c.timeline_start_us)
        first,last = pieces[0],pieces[-1]
        for a,b in zip(pieces,pieces[1:]):
            if a.media_id != b.media_id or a.source_out_us != b.source_in_us or a.timeline_end_us != b.timeline_start_us:
                raise PlanApplyError("Manually edited group cannot be reprofiled", code="protected_timing")
        if any(c.transform != first.transform or c.properties != first.properties or c.enabled != first.enabled for c in pieces):
            raise PlanApplyError("Manually edited group cannot be reprofiled", code="protected_timing")
        from .temporal import retime_segments
        from fractions import Fraction
        ratio=Fraction(last.source_out_us-first.source_in_us,last.timeline_end_us-first.timeline_start_us)
        restored=first.model_copy(deep=True)
        restored.item_id=first.item_id.rsplit("_retime_",1)[0]
        restored.timeline_end_us=last.timeline_end_us; restored.source_out_us=last.source_out_us
        restored.speed_num=ratio.numerator;restored.speed_den=ratio.denominator
        restored.properties={k:v for k,v in restored.properties.items() if k not in ("retime_group","retime_profile")}
        expected=retime_segments(restored,timeline.fps_num,timeline.fps_den,EditAction(action_id=group,action_type="RETIME_CLIP",parameters=first.properties["retime_profile"]))
        signature=lambda c:(c.item_id,c.timeline_start_us,c.timeline_end_us,c.source_in_us,c.source_out_us,c.speed_num,c.speed_den)
        if [signature(c) for c in expected] != [signature(c) for c in pieces]:
            raise PlanApplyError("Manually edited group cannot be reprofiled", code="protected_timing")
        if any(c.item_id==restored.item_id and c not in pieces for c in track.items):
            raise PlanApplyError("Restored clip identity conflicts", code="invalid_target")
        if any(e.from_item_id in {c.item_id for c in pieces} or e.to_item_id in {c.item_id for c in pieces} for e in timeline.composition.transitions):
            raise PlanApplyError("Existing transition protects retime group", code="protected_timing")
        track.items=[c for c in track.items if c not in pieces]+[restored]
        # Shared retime handler retains the audio/caption/composition protections.
        self._retime_clip(timeline, action.model_copy(update={"action_type":ActionType.RETIME_CLIP,"target_ids":[restored.item_id]}))

    def _retime_clip(self,timeline,action):
        from .temporal import retime_segments
        targets=self._find_targets(timeline,action,"video")
        if len(targets)!=1:raise PlanApplyError("Retime requires one video clip",code="invalid_target")
        track,item=targets[0];self._assert_unlocked(track,[item])
        if any(item.item_id in (e.from_item_id,e.to_item_id) for e in timeline.composition.transitions):
            raise PlanApplyError("Existing transition protects its boundary source mapping; remove it before retiming",code="protected_timing")
        if item.properties.get("retime_group"):raise PlanApplyError("Already retimed; undo before replanning",code="protected_timing")
        for other in timeline.track("audio").items:
            if other.enabled and other.media_id==item.media_id and other.timeline_start_us<item.timeline_end_us and other.timeline_end_us>item.timeline_start_us:
                raise PlanApplyError("Retiming would desynchronize original audio",code="protected_timing")
        if any(c.timeline_start_us<item.timeline_end_us and c.timeline_end_us>item.timeline_start_us for c in timeline.track("caption").items):
            raise PlanApplyError("Captions protect source timing",code="protected_timing")
        if any(layer.timeline_start_us<item.timeline_end_us and layer.timeline_end_us>item.timeline_start_us for layer in timeline.composition.layers):
            raise PlanApplyError("Existing composition protects source timing",code="protected_timing")
        pieces=retime_segments(item,timeline.fps_num,timeline.fps_den,action)
        track.items=[c for c in track.items if c.item_id!=item.item_id]+pieces
        track.items.sort(key=lambda c:c.timeline_start_us)

    def _set_transition(self,timeline,action):
        from .transitions import BoundaryTransition,validate_transition
        effect=BoundaryTransition.model_validate(action.parameters.get("transition",{}))
        track=timeline.track("video")
        self._assert_unlocked(track,[timeline.item(effect.from_item_id)[1],timeline.item(effect.to_item_id)[1]])
        existing=next((e for e in timeline.composition.transitions if e.transition_id==effect.transition_id),None)
        if existing and existing.locked:raise PlanApplyError("Transition is locked",code="locked_target")
        effect.provenance={"origin":action.origin.value,"reason":action.reason,"evidence":action.evidence}
        validate_transition(timeline,effect)
        timeline.composition.transitions=[e for e in timeline.composition.transitions if e.transition_id!=effect.transition_id]+[effect]

    def _unlock_transition(self, timeline, action):
        targets = [e for e in timeline.composition.transitions if e.transition_id in action.target_ids]
        if not targets or len(targets) != len(set(action.target_ids)):
            raise PlanApplyError("Transition not found", code="target_not_found")
        for effect in targets:
            self._assert_unlocked(timeline.track("video"), [timeline.item(effect.from_item_id)[1], timeline.item(effect.to_item_id)[1]])
            effect.locked = False

    def _remove_transition(self,timeline,action):
        targets=[e for e in timeline.composition.transitions if e.transition_id in action.target_ids]
        if not targets:raise PlanApplyError("Transition not found",code="target_not_found")
        for effect in targets:
            self._assert_unlocked(timeline.track("video"),[timeline.item(effect.from_item_id)[1],timeline.item(effect.to_item_id)[1]])
            if effect.locked:raise PlanApplyError("Transition is locked",code="locked_target")
        timeline.composition.transitions=[e for e in timeline.composition.transitions if e not in targets]

    @staticmethod
    def _assert_unlocked(track: TimelineTrack, items: Iterable[TimelineItem] = ()) -> None:
        if track.locked or any(item.locked for item in items):
            raise PlanApplyError(f"Track or item is locked: {track.track_id}", code="locked_target",
                                 details={"track_id": track.track_id})

    def _find_targets(self, timeline: CanonicalTimeline, action: EditAction, kind: Optional[str] = None):
        found = []
        for target in action.target_ids:
            try:
                track, item = timeline.item(target)
            except KeyError:
                continue
            if kind is None or track.kind == kind:
                found.append((track, item))
        if not found:
            raise PlanApplyError(f"No matching target for action {action.action_id}", code="target_not_found")
        return found

    def _split_item(self, track: TimelineTrack, item: TimelineItem, at_us: int, action_id: str) -> None:
        if not item.timeline_start_us < at_us < item.timeline_end_us:
            raise PlanApplyError("Split point must be strictly inside the target clip", code="invalid_split")
        self._assert_unlocked(track, [item])
        offset = at_us - item.timeline_start_us
        left_changes = {"timeline_end_us": at_us, "item_id": _new_id(item.item_id, action_id, "L")}
        right_changes = {"timeline_start_us": at_us, "item_id": _new_id(item.item_id, action_id, "R")}
        if item.item_type in ("video", "audio"):
            left_changes["source_out_us"] = item.source_in_us + _source_delta(item, offset)
            right_changes["source_in_us"] = item.source_in_us + _source_delta(item, offset)
        left = _copy_item(item, **left_changes)
        right = _copy_item(item, **right_changes)
        track.items = [candidate for candidate in track.items if candidate.item_id != item.item_id] + [left, right]
        track.items.sort(key=lambda candidate: candidate.timeline_start_us)

    def _split(self, timeline: CanonicalTimeline, action: EditAction) -> None:
        at_us = action.time_us if action.time_us is not None else (action.interval.start_us if action.interval else None)
        if at_us is None:
            raise PlanApplyError("SPLIT_CLIP requires time_us", code="missing_parameter")
        targets = self._find_targets(timeline, action) if action.target_ids else []
        if any(item.item_type != "video" and not (item.item_type == "audio" and item.audio) for _, item in targets):
            raise PlanApplyError("Split requires video or typed audio targets", code="invalid_parameter")
        if not targets:
            track = timeline.track("video")
            targets = [(track, item) for item in track.items if item.timeline_start_us < at_us < item.timeline_end_us]
        if not targets:
            raise PlanApplyError("No video clip contains the split point", code="target_not_found")
        for track, item in targets:
            if item.audio:
                item.provenance = _provenance(action)
            self._split_item(track, item, at_us, action.action_id)

    def _trim(self, timeline: CanonicalTimeline, action: EditAction, trim_start: bool) -> None:
        at_us = action.time_us
        if at_us is None:
            key = "new_start_us" if trim_start else "new_end_us"
            at_us = action.parameters.get(key)
        if at_us is None:
            raise PlanApplyError("Trim action requires a new boundary", code="missing_parameter")
        targets = self._find_targets(timeline, action) if action.target_ids else self._find_targets(timeline, action, "video")
        if any(item.item_type != "video" and not (item.item_type == "audio" and item.audio) for _, item in targets):
            raise PlanApplyError("Trim requires video or typed audio targets", code="invalid_parameter")
        for track, item in targets:
            self._assert_unlocked(track, [item])
            if not item.timeline_start_us < int(at_us) < item.timeline_end_us:
                raise PlanApplyError("Trim boundary must be inside the clip", code="invalid_trim")
            if trim_start:
                offset = int(at_us) - item.timeline_start_us
                replacement = _copy_item(item, timeline_start_us=int(at_us), source_in_us=item.source_in_us + _source_delta(item, offset))
            else:
                offset = item.timeline_end_us - int(at_us)
                replacement = _copy_item(item, timeline_end_us=int(at_us), source_out_us=item.source_out_us - _source_delta(item, offset))
            if item.audio:
                replacement.provenance = _provenance(action)
            track.items = [replacement if candidate.item_id == item.item_id else candidate for candidate in track.items]

    @staticmethod
    def _retime_words(words: List[TimelineWord], cut_start: int, cut_end: int, ripple: bool) -> List[TimelineWord]:
        delta = cut_end - cut_start
        result = []
        for word in words:
            if word.end_us <= cut_start:
                result.append(word)
            elif word.start_us >= cut_end:
                shift = delta if ripple else 0
                result.append(TimelineWord(word=word.word, start_us=word.start_us-shift, end_us=word.end_us-shift))
            elif word.start_us < cut_start and word.end_us > cut_end:
                result.append(TimelineWord(word=word.word, start_us=word.start_us, end_us=word.end_us-(delta if ripple else 0)))
            elif word.start_us < cut_start < word.end_us:
                result.append(TimelineWord(word=word.word, start_us=word.start_us, end_us=cut_start))
            elif word.start_us < cut_end < word.end_us:
                start = cut_start if ripple else cut_end
                end = word.end_us - (delta if ripple else 0)
                if end >= start:
                    result.append(TimelineWord(word=word.word, start_us=start, end_us=end))
        return result

    def _cut_av_item(self, item: TimelineItem, start: int, end: int, ripple: bool, action_id: str) -> List[TimelineItem]:
        s, e = item.timeline_start_us, item.timeline_end_us
        delta = end - start
        if e <= start:
            return [item]
        if s >= end:
            return [_copy_item(item, timeline_start_us=s-(delta if ripple else 0), timeline_end_us=e-(delta if ripple else 0))]
        if start <= s and e <= end:
            return []
        if s < start and e <= end:
            return [_copy_item(item, timeline_end_us=start, source_out_us=item.source_in_us + _source_delta(item, start-s))]
        if start <= s and end < e:
            consumed = end-s
            new_start = start if ripple else end
            return [_copy_item(item, timeline_start_us=new_start, timeline_end_us=e-(delta if ripple else 0),
                               source_in_us=item.source_in_us + _source_delta(item, consumed))]
        # The removal is strictly inside the item: split into two source-contiguous survivors.
        left = _copy_item(item, item_id=_new_id(item.item_id, action_id, "L"), timeline_end_us=start,
                          source_out_us=item.source_in_us + _source_delta(item, start-s))
        right = _copy_item(item, item_id=_new_id(item.item_id, action_id, "R"),
                           timeline_start_us=start if ripple else end,
                           timeline_end_us=e-(delta if ripple else 0),
                           source_in_us=item.source_in_us + _source_delta(item, end-s))
        return [left, right]

    def _cut_visual_item(self, item: TimelineItem, start: int, end: int, ripple: bool, action_id: str) -> List[TimelineItem]:
        s, e = item.timeline_start_us, item.timeline_end_us
        delta = end - start
        if e <= start:
            return [item]
        if s >= end:
            return [_copy_item(item, timeline_start_us=s-(delta if ripple else 0), timeline_end_us=e-(delta if ripple else 0),
                               words=self._retime_words(item.words, start, end, ripple))]
        if start <= s and e <= end:
            return []
        words = self._retime_words(item.words, start, end, ripple)
        if s < start and e <= end:
            return [_copy_item(item, timeline_end_us=start, words=words)]
        if start <= s and end < e:
            return [_copy_item(item, timeline_start_us=start if ripple else end,
                               timeline_end_us=e-(delta if ripple else 0), words=words)]
        if ripple:
            return [_copy_item(item, timeline_end_us=e-delta, words=words)]
        left = _copy_item(item, item_id=_new_id(item.item_id, action_id, "L"), timeline_end_us=start, words=words)
        right = _copy_item(item, item_id=_new_id(item.item_id, action_id, "R"), timeline_start_us=end, words=words)
        return [left, right]

    def _remove_range(self, timeline: CanonicalTimeline, action: EditAction) -> None:
        if not action.interval:
            raise PlanApplyError("REMOVE_RANGE requires an interval", code="missing_parameter")
        start, end = action.interval.start_us, action.interval.end_us
        if start >= timeline.duration_us or end > timeline.duration_us:
            raise PlanApplyError("REMOVE_RANGE must be within the current output duration", code="invalid_time",
                                 details={"duration_us": timeline.duration_us, "start_us": start, "end_us": end})
        ripple = bool(action.parameters.get("ripple", True))
        for track in timeline.tracks:
            affected = [item for item in track.items if item.timeline_start_us < end and item.timeline_end_us > start]
            if affected:
                self._assert_unlocked(track, affected)
            updated = []
            for item in track.items:
                cutter = self._cut_av_item if item.item_type in ("video", "audio") else self._cut_visual_item
                updated.extend(cutter(item, start, end, ripple, action.action_id))
            track.items = sorted(updated, key=lambda item: (item.timeline_start_us, item.item_id))
        self._retime_composition_for_removal(timeline, start, end, ripple)

    @staticmethod
    def _retime_timestamp(timestamp_us: int, start: int, end: int, ripple: bool) -> int:
        if not ripple or timestamp_us <= start:
            return timestamp_us
        if timestamp_us >= end:
            return timestamp_us - (end - start)
        return start

    def _retime_composition_for_removal(self, timeline: CanonicalTimeline, start: int,
                                        end: int, ripple: bool) -> None:
        """Keep OUTPUT_TIMELINE_TIME composition data aligned with ripple edits.

        A keyframe inside a removed interval collapses to the edit boundary. The
        value at the old interval end wins there, which makes the first retained
        frame after the cut equal the pre-edit composition at that source moment.
        """
        if not ripple:
            return
        delta = end - start
        layers = []
        for layer in timeline.composition.layers:
            s, e = layer.timeline_start_us, layer.timeline_end_us
            if start <= s and e <= end:
                continue
            if e <= start:
                new_start, new_end = s, e
            elif s >= end:
                new_start, new_end = s - delta, e - delta
            else:
                new_start = s if s < start else start
                new_end = e - delta if e > end else start
                if new_end <= new_start:
                    continue
            animations = {}
            for name, animation in layer.animations.items():
                boundary_value = (animation.evaluate(end)
                                  if s < end < e and animation.keyframes[0].timestamp_us < end <=
                                  animation.keyframes[-1].timestamp_us else None)
                by_time = {}
                for frame in animation.keyframes:
                    if start < frame.timestamp_us < end:
                        continue
                    mapped = self._retime_timestamp(frame.timestamp_us, start, end, True)
                    by_time[mapped] = frame.model_copy(update={"timestamp_us": mapped})
                if boundary_value is not None:
                    by_time[start] = Keyframe(timestamp_us=start, value=boundary_value,
                                              interpolation=animation.keyframes[-1].interpolation)
                if by_time:
                    animations[name] = AnimatedProperty(property_name=name,
                        keyframes=[by_time[t] for t in sorted(by_time)])
            masks = []
            for mask in layer.masks:
                mask_start = (self._retime_timestamp(mask.start_us, start, end, True)
                              if mask.start_us is not None else None)
                mask_end = (self._retime_timestamp(mask.end_us, start, end, True)
                            if mask.end_us is not None else None)
                if mask_start is not None and mask_end is not None and mask_end <= mask_start:
                    continue
                masks.append(mask.model_copy(update={"start_us": mask_start, "end_us": mask_end}))
            layers.append(layer.model_copy(update={
                "timeline_start_us": new_start, "timeline_end_us": new_end,
                "animations": animations, "masks": masks,
            }))
        retimed_tracks = []
        for track in timeline.composition.tracks:
            by_time = {}
            for sample in track.samples:
                if start < sample.timestamp_us < end:
                    continue
                mapped = self._retime_timestamp(sample.timestamp_us, start, end, True)
                by_time[mapped] = sample.model_copy(update={"timestamp_us": mapped})
            retimed_tracks.append(track.model_copy(update={"samples": [by_time[t] for t in sorted(by_time)]}))
        timeline.composition.layers = layers
        timeline.composition.tracks = retimed_tracks

    def _move(self, timeline: CanonicalTimeline, action: EditAction) -> None:
        new_start = action.parameters.get("timeline_start_us", action.time_us)
        if new_start is None:
            raise PlanApplyError("MOVE_CLIP requires timeline_start_us", code="missing_parameter")
        for track, item in self._find_targets(timeline, action):
            self._assert_unlocked(track, [item])
            duration = item.timeline_end_us - item.timeline_start_us
            replacement = _copy_item(item, timeline_start_us=int(new_start), timeline_end_us=int(new_start)+duration)
            if item.audio:
                replacement.provenance = _provenance(action)
                self._audio_bounds(timeline, replacement)
            for other in track.items:
                if other.item_id != item.item_id and (track.kind == "video" or (track.kind == "audio" and not item.audio)):
                    if replacement.timeline_start_us < other.timeline_end_us and replacement.timeline_end_us > other.timeline_start_us:
                        raise PlanApplyError("Move would overlap another clip", code="overlap",
                                             details={"target_id": item.item_id, "conflict_id": other.item_id})
            track.items = [replacement if candidate.item_id == item.item_id else candidate for candidate in track.items]
            track.items.sort(key=lambda candidate: candidate.timeline_start_us)

    def _split_track_at(self, track: TimelineTrack, at_us: int, action_id: str) -> None:
        for item in list(track.items):
            if item.timeline_start_us < at_us < item.timeline_end_us:
                self._split_item(track, item, at_us, action_id)
                break

    def _set_transform(self, timeline: CanonicalTimeline, action: EditAction) -> None:
        track = timeline.track("video")
        self._assert_unlocked(track)
        params = {key: action.parameters[key] for key in ("scale", "x", "y", "crop", "interpolation") if key in action.parameters}
        transform = Transform.model_validate(params)
        if action.interval:
            self._split_track_at(track, action.interval.start_us, action.action_id + "s")
            self._split_track_at(track, action.interval.end_us, action.action_id + "e")
            targets = [item for item in track.items if item.timeline_start_us >= action.interval.start_us and item.timeline_end_us <= action.interval.end_us]
        else:
            targets = [item for _, item in self._find_targets(timeline, action, "video")]
        if not targets:
            raise PlanApplyError("Transform interval does not cover video", code="target_not_found")
        target_ids = {item.item_id for item in targets}
        framing_mode = action.parameters.get("framing_mode")
        def _update(item):
            new_props = dict(item.properties or {})
            if framing_mode:
                new_props["framing_mode"] = framing_mode
            return _copy_item(item, transform=transform, properties=new_props, provenance=_provenance(action))

        track.items = [_update(item) if item.item_id in target_ids else item for item in track.items]

    def _materialize_composition_layer(self, timeline: CanonicalTimeline, item_id: str,
                                       action: EditAction) -> CompositionLayer:
        track, item = timeline.item(item_id)
        self._assert_unlocked(track, [item])
        type_map = {"video": LayerType.VIDEO_LAYER, "overlay": LayerType.IMAGE_LAYER,
                    "caption": LayerType.TEXT_LAYER}
        if item.item_type not in type_map:
            raise PlanApplyError("Timeline item cannot become a visual composition layer", code="invalid_target")
        transform = Transform2D(position_x=item.transform.x, position_y=item.transform.y,
                                scale_x=item.transform.scale, scale_y=item.transform.scale,
                                crop=copy.deepcopy(item.transform.crop))
        layer = CompositionLayer(
            layer_id=item.item_id, layer_type=type_map[item.item_type], source_media_id=item.media_id,
            source_item_id=item.item_id, timeline_start_us=item.timeline_start_us,
            timeline_end_us=item.timeline_end_us, z_order={"video": 0, "overlay": 100, "caption": 200}[item.item_type],
            transform=transform, content={"text": item.text, **copy.deepcopy(item.properties)},
            originating_action_id=action.action_id, originating_candidate_id=action.metadata.get("candidate_id", action.action_id),
            provenance={"origin": action.origin.value, "reason": action.reason, "evidence": copy.deepcopy(action.evidence)},
        )
        timeline.composition.layers.append(layer)
        return layer

    def _add_composition_layer(self, timeline: CanonicalTimeline, action: EditAction) -> None:
        payload = copy.deepcopy(action.parameters.get("layer", action.parameters))
        derived_payload = copy.deepcopy(action.parameters.get("derived_asset", payload.pop("derived_asset", None)))
        track_payloads = copy.deepcopy(action.parameters.get("tracks", payload.pop("tracks", [])))
        if action.interval:
            payload.setdefault("timeline_start_us", action.interval.start_us)
            payload.setdefault("timeline_end_us", action.interval.end_us)
        payload.setdefault("originating_action_id", action.action_id)
        payload.setdefault("originating_candidate_id", action.metadata.get("candidate_id", action.action_id))
        payload.setdefault("provenance", {"origin": action.origin.value, "reason": action.reason,
                                          "evidence": copy.deepcopy(action.evidence)})
        layer = CompositionLayer.model_validate(payload)
        if any(existing.layer_id == layer.layer_id for existing in timeline.composition.layers):
            raise PlanApplyError("Composition layer ID already exists", code="duplicate_id")
        if layer.source_media_id and layer.source_media_id not in timeline.media:
            raise PlanApplyError("Composition source media is not registered", code="target_not_found")
        if derived_payload:
            derived = DerivedVisualAsset.model_validate(derived_payload)
            if derived.source_media_id not in timeline.media:
                raise PlanApplyError("Derived asset source media is not registered", code="target_not_found")
            if any(item.derived_asset_id == derived.derived_asset_id for item in timeline.composition.derived_assets):
                raise PlanApplyError("Derived asset ID already exists", code="duplicate_id")
            timeline.composition.derived_assets.append(derived)
        for track_payload in track_payloads:
            track = VisualTrack.model_validate(track_payload)
            if any(item.track_id == track.track_id for item in timeline.composition.tracks):
                raise PlanApplyError("Composition track ID already exists", code="duplicate_id")
            timeline.composition.tracks.append(track)
        if layer.derived_asset_id and not any(
                item.derived_asset_id == layer.derived_asset_id for item in timeline.composition.derived_assets):
            raise PlanApplyError("Composition layer references an unknown derived asset", code="target_not_found")
        timeline.composition.layers.append(layer)
        timeline.composition.layers.sort(key=lambda item: (item.z_order, item.layer_id))

    def _update_composition_layer(self, timeline: CanonicalTimeline, action: EditAction) -> None:
        if not action.target_ids:
            raise PlanApplyError("UPDATE_COMPOSITION_LAYER requires a target layer", code="missing_parameter")
        changes = copy.deepcopy(action.parameters.get("changes", action.parameters))
        for target_id in action.target_ids:
            try:
                layer = timeline.composition.layer(target_id)
            except StopIteration:
                try:
                    layer = self._materialize_composition_layer(timeline, target_id, action)
                except KeyError:
                    raise PlanApplyError("Composition target was not found", code="target_not_found")
            if layer.locked:
                raise PlanApplyError("Composition layer is locked", code="locked_target")
            payload = layer.model_dump()
            for key, value in changes.items():
                if key == "animations" and isinstance(value, dict):
                    merged_animations = copy.deepcopy(payload.get("animations", {}))
                    for property_name, animation in value.items():
                        if property_name in merged_animations:
                            existing_frames = merged_animations[property_name].get("keyframes", [])
                            new_frames = animation.get("keyframes", [])
                            by_time = {int(frame["timestamp_us"]): frame for frame in existing_frames}
                            by_time.update({int(frame["timestamp_us"]): frame for frame in new_frames})
                            merged_animations[property_name] = {
                                "property_name": property_name,
                                "keyframes": [by_time[t] for t in sorted(by_time)],
                            }
                        else:
                            merged_animations[property_name] = animation
                    payload[key] = merged_animations
                elif key in ("transform", "content") and isinstance(value, dict):
                    payload[key] = {**payload.get(key, {}), **value}
                else:
                    payload[key] = value
            payload["originating_action_id"] = action.action_id
            payload["originating_candidate_id"] = action.metadata.get("candidate_id", action.action_id)
            payload["provenance"] = {"origin": action.origin.value, "reason": action.reason,
                                     "evidence": copy.deepcopy(action.evidence)}
            replacement = CompositionLayer.model_validate(payload)
            timeline.composition.layers = [replacement if item.layer_id == target_id else item
                                           for item in timeline.composition.layers]
        timeline.composition.layers.sort(key=lambda item: (item.z_order, item.layer_id))

    def _remove_composition_layer(self, timeline: CanonicalTimeline, action: EditAction) -> None:
        targets = set(action.target_ids)
        found = [layer for layer in timeline.composition.layers if layer.layer_id in targets]
        if not found:
            raise PlanApplyError("Composition layer was not found", code="target_not_found")
        if any(layer.locked for layer in found):
            raise PlanApplyError("Composition layer is locked", code="locked_target")
        timeline.composition.layers = [layer for layer in timeline.composition.layers if layer.layer_id not in targets]

    def _add_caption(self, timeline: CanonicalTimeline, action: EditAction) -> None:
        if not action.interval:
            raise PlanApplyError("ADD_CAPTION requires an interval", code="missing_parameter")
        track = timeline.track("caption"); self._assert_unlocked(track)
        text = str(action.parameters.get("text", "")).strip()
        if not text:
            raise PlanApplyError("Caption text cannot be empty", code="missing_parameter")
        words = [TimelineWord.model_validate(word) for word in action.parameters.get("words", [])]
        from .caption_editing import BINDING_KEY, CaptionEditError, validate_caption_binding
        metadata = action.parameters.get("metadata", {})
        from caption_recognition_evidence import KEY as RECOGNITION, Evidence as RecognitionEvidence
        if not isinstance(metadata, dict) or set(metadata) - {BINDING_KEY,RECOGNITION}:
            raise PlanApplyError("Caption creation supports only verified source binding and original recognition diagnostics", code="invalid_parameter")
        caption_style = copy.deepcopy(action.parameters.get('style', {}))
        if 'caption_design_v1' in timeline.project_settings:
            caption_style.setdefault('caption_design_v1', copy.deepcopy(timeline.project_settings['caption_design_v1']))
        caption = TimelineItem(
            item_id=str(action.parameters.get("item_id") or f"caption_{action.action_id}"), item_type="caption",
            timeline_start_us=action.interval.start_us, timeline_end_us=action.interval.end_us,
            text=text, words=words, style=caption_style,
            style_template_id=action.parameters.get("style_template_id"), provenance=_provenance(action),
            metadata=copy.deepcopy(metadata),
        )
        try:
            proof=validate_caption_binding(timeline, caption)
            if RECOGNITION in metadata:
                evidence=RecognitionEvidence.model_validate(metadata[RECOGNITION])
                if (proof is None or evidence.source_sha256!=proof['source_sha256'] or
                    [(w.word,w.start_us,w.end_us) for w in evidence.words]!=
                    [(w.word,r['start_us'],r['end_us']) for w,r in zip(caption.words,proof['source_words'])]):
                    raise PlanApplyError('New recognition diagnostics must exactly match the verified original source words',code='caption_source_invalid')
        except CaptionEditError as exc:
            raise PlanApplyError(str(exc), code=exc.code) from exc
        track.items.append(caption)
        track.items.sort(key=lambda item: item.timeline_start_us)

    def _add_broll(self, timeline: CanonicalTimeline, action: EditAction) -> None:
        if not action.interval:
            raise PlanApplyError("ADD_BROLL requires an interval", code="missing_parameter")
        track = timeline.track("overlay"); self._assert_unlocked(track)
        props = copy.deepcopy(action.parameters)
        item_id = str(props.pop("item_id", f"overlay_{action.action_id}"))
        media_id = props.pop("media_id", None)
        if media_id and media_id not in timeline.media:
            raise PlanApplyError("B-roll media_id is not registered", code="target_not_found")
        if not media_id and not props.get("file") and props.get("type") != "solid_color":
            raise PlanApplyError("B-roll requires file or solid_color type", code="missing_parameter")
        if not media_id and props.get("file") and props.get("type", "image") != "solid_color":
            raw_path = str(props["file"]).replace("\\", "/")
            managed_path = raw_path if "/" in raw_path else f"assets/{raw_path}"
            digest = hashlib.sha256(managed_path.encode("utf-8")).hexdigest()
            media_id = f"media_{digest[:16]}"
            if media_id not in timeline.media:
                timeline.media[media_id] = MediaAsset(
                    media_id=media_id, resolver_uri=managed_path, original_name=managed_path.split("/")[-1],
                    fingerprint=digest, duration_us=action.interval.end_us-action.interval.start_us,
                    fps_num=timeline.fps_num, fps_den=timeline.fps_den,
                )
        track.items.append(TimelineItem(item_id=item_id, item_type="overlay",
            timeline_start_us=action.interval.start_us, timeline_end_us=action.interval.end_us,
            media_id=media_id, properties=props, provenance=_provenance(action)))
        track.items.sort(key=lambda item: item.timeline_start_us)

    def _update_caption_style(self, timeline: CanonicalTimeline, action: EditAction) -> None:
        changes = action.parameters.get("style", action.parameters)
        for track, item in self._find_targets(timeline, action, "caption"):
            self._assert_unlocked(track, [item]); merged = {**item.style, **copy.deepcopy(changes)}
            track.items = [_copy_item(candidate, style=merged, provenance=_provenance(action)) if candidate.item_id == item.item_id else candidate for candidate in track.items]

    def _update_caption_text(self, timeline: CanonicalTimeline, action: EditAction) -> None:
        if len(action.target_ids) != 1:
            raise PlanApplyError("Caption correction requires one actual caption identity", code="invalid_target")
        try:
            track, item = timeline.item(action.target_ids[0])
        except KeyError as exc:
            raise PlanApplyError("Selected caption was not found", code="target_not_found") from exc
        if track.kind != "caption" or item.item_type != "caption":
            raise PlanApplyError("Caption correction requires a caption item", code="invalid_target")
        if track.track_id != timeline.track("caption").track_id:
            raise PlanApplyError("Only the primary caption track is rendered by the existing caption postlayer; this track requires a separate renderer integration",
                                 code="caption_track_unsupported")
        self._assert_unlocked(track, [item])
        from .caption_editing import CaptionEditError, corrected_caption
        try:
            replacement = corrected_caption(timeline, item, action)
        except CaptionEditError as exc:
            raise PlanApplyError(str(exc), code=exc.code) from exc
        track.items = [replacement if candidate.item_id == item.item_id else candidate for candidate in track.items]

    def _update_overlay(self, timeline: CanonicalTimeline, action: EditAction) -> None:
        for track, item in self._find_targets(timeline, action, "overlay"):
            self._assert_unlocked(track, [item]); merged = {**item.properties, **copy.deepcopy(action.parameters)}
            changes = {"properties": merged, "provenance": _provenance(action)}
            if action.interval:
                changes.update(timeline_start_us=action.interval.start_us, timeline_end_us=action.interval.end_us)
            if "file" in action.parameters and merged.get("type", "image") != "solid_color":
                raw_path = str(action.parameters["file"]).replace("\\", "/")
                managed_path = raw_path if "/" in raw_path else f"assets/{raw_path}"
                digest = hashlib.sha256(managed_path.encode("utf-8")).hexdigest()
                media_id = f"media_{digest[:16]}"
                duration_us = (action.interval.end_us - action.interval.start_us) if action.interval else (item.timeline_end_us - item.timeline_start_us)
                if media_id not in timeline.media:
                    timeline.media[media_id] = MediaAsset(
                        media_id=media_id, resolver_uri=managed_path, original_name=managed_path.split("/")[-1],
                        fingerprint=digest, duration_us=duration_us,
                        fps_num=timeline.fps_num, fps_den=timeline.fps_den,
                    )
                changes["media_id"] = media_id
            track.items = [_copy_item(candidate, **changes) if candidate.item_id == item.item_id else candidate for candidate in track.items]

    def _audio_bounds(self, timeline, item):
        asset = timeline.media[item.media_id]
        if asset.has_audio is False:
            raise PlanApplyError("Audio item references a source without audio", code="invalid_parameter")
        if item.timeline_end_us > timeline.duration_us:
            raise PlanApplyError("Audio must remain within the current edit duration", code="invalid_time")
        if item.source_out_us > asset.duration_us and not item.properties.get("loop", False):
            raise PlanApplyError("Audio source bounds exceed registered duration", code="invalid_time")
        if item.properties.get("loop") and (item.audio.role if item.audio else item.properties.get("role")) not in ("bgm", "ambience"):
            raise PlanApplyError("Only music/ambience beds can loop", code="invalid_parameter")

    def _add_audio_item(self, timeline, action):
        from .audio_models import AudioControls
        track = timeline.track("audio"); self._assert_unlocked(track)
        if not action.interval:
            raise PlanApplyError("Audio insertion requires an output interval")
        parameters = action.parameters
        asset = MediaAsset.model_validate(parameters["media"])
        if asset.media_id in timeline.media and timeline.media[asset.media_id] != asset:
            raise PlanApplyError("Cannot replace registered audio media", code="invalid_parameter")
        timeline.media[asset.media_id] = asset
        controls = AudioControls.model_validate(parameters["audio"])
        item = TimelineItem(item_id=parameters.get("item_id", f"audio_{action.action_id}"), item_type="audio",
            media_id=asset.media_id, timeline_start_us=action.interval.start_us, timeline_end_us=action.interval.end_us,
            source_in_us=parameters["source_in_us"], source_out_us=parameters["source_out_us"],
            speed_num=parameters.get("speed_num", 1), speed_den=parameters.get("speed_den", 1), audio=controls,
            properties={"role": controls.role, "gain": 1.0, "loop": bool(parameters.get("loop", False))},
            provenance=_provenance(action), metadata=copy.deepcopy(action.metadata))
        self._audio_bounds(timeline, item)
        track.items.append(item)

    def _update_audio_item(self, timeline, action):
        from .audio_models import AudioControls
        for track, item in self._find_targets(timeline, action, "audio"):
            self._assert_unlocked(track, [item])
            fields = {"source_in_us", "source_out_us", "speed_num", "speed_den", "enabled", "audio"}
            if set(action.parameters) - fields:
                raise PlanApplyError("Unknown audio edit parameter")
            data = item.model_dump()
            changes = copy.deepcopy(action.parameters)
            if "audio" in changes:
                old = item.audio.model_dump() if item.audio else {"role": item.properties.get("role", "voice")}
                changes["audio"] = AudioControls.model_validate({**old, **changes["audio"]}).model_dump()
            data.update(changes)
            if action.interval:
                data.update(timeline_start_us=action.interval.start_us, timeline_end_us=action.interval.end_us)
            updated = TimelineItem.model_validate(data)
            updated.provenance = _provenance(action)
            if updated.audio:
                updated.properties["role"] = updated.audio.role
            self._audio_bounds(timeline, updated)
            track.items = [updated if entry.item_id == item.item_id else entry for entry in track.items]

    def _set_audio_mix(self, timeline, action):
        from .audio_models import AudioMixControls
        for track in timeline.tracks:
            if track.kind == "audio": self._assert_unlocked(track, track.items)
        timeline.project_settings["audio_mix"] = AudioMixControls.model_validate(action.parameters).model_dump()

    def _set_audio_level(self, timeline: CanonicalTimeline, action: EditAction) -> None:
        gain = action.parameters.get("gain")
        if gain is None or not 0 <= float(gain) <= 4:
            raise PlanApplyError("Audio gain must be between 0 and 4", code="invalid_parameter")
        track = timeline.track("audio"); self._assert_unlocked(track)
        role = action.parameters.get("role")
        targets = [item for item in track.items if item.item_id in action.target_ids or (not action.target_ids and (not role or item.properties.get("role") == role))]
        if not targets:
            raise PlanApplyError("No audio target found", code="target_not_found")
        ids = {item.item_id for item in targets}
        track.items = [_copy_item(item, properties={**item.properties, "gain": float(gain)}, provenance=_provenance(action)) if item.item_id in ids else item for item in track.items]

    def _set_track_lock(self, timeline: CanonicalTimeline, action: EditAction, locked: bool) -> None:
        if not action.target_ids:
            raise PlanApplyError("Track lock action requires a track id", code="missing_parameter")
        found = False
        for track in timeline.tracks:
            if track.track_id in action.target_ids:
                track.locked = locked; found = True
        if not found:
            raise PlanApplyError("Track not found", code="target_not_found")

    def _set_item_lock(self, timeline: CanonicalTimeline, action: EditAction, locked: bool) -> None:
        if not action.target_ids:
            raise PlanApplyError("Item lock action requires an item id", code="missing_parameter")
        found = False
        for track in timeline.tracks:
            replacements = []
            for item in track.items:
                if item.item_id in action.target_ids:
                    replacements.append(_copy_item(item, locked=locked)); found = True
                else:
                    replacements.append(item)
            track.items = replacements
        if not found:
            raise PlanApplyError("Item not found", code="target_not_found")

    def _remove_item(self, timeline: CanonicalTimeline, action: EditAction) -> None:
        if not action.target_ids:
            raise PlanApplyError("REMOVE_ITEM requires an item id", code="missing_parameter")
        found = False
        for track in timeline.tracks:
            targets = [item for item in track.items if item.item_id in action.target_ids]
            if targets:
                self._assert_unlocked(track, targets)
                track.items = [item for item in track.items if item.item_id not in action.target_ids]
                found = True
        if not found:
            raise PlanApplyError("Item not found", code="target_not_found")

    def _clear_unused_media(self, timeline: CanonicalTimeline, action: EditAction) -> None:
        # Explicit metadata reset after a protected, reversible whole-edit removal.
        # Never delete source files or a registry that still supports timeline items.
        if action.parameters or any(t.items for t in timeline.tracks) or timeline.composition.layers or timeline.composition.transitions:
            raise PlanApplyError("Media catalog reset requires an empty timeline", code="protected_media")
        for track in timeline.tracks:self._assert_unlocked(track)
        timeline.media.clear()
        timeline.composition.derived_assets.clear()

    def _set_output_format(self, timeline: CanonicalTimeline, action: EditAction) -> None:
        # Assembly needs an authoritative canvas, not a legacy JSON side write.
        # Require an empty picture timeline so existing masks/frames cannot silently
        # acquire a different geometry or clock. Remove/clear remains a separate,
        # protected and reversible canonical action.
        self._assert_unlocked(timeline.track("video"))
        if any(t.items for t in timeline.tracks) or timeline.composition.layers:
            raise PlanApplyError("Output format can only be set on an empty timeline", code="protected_geometry")
        p = action.parameters
        if set(p) - {"width", "height", "fps_num", "fps_den"}:
            raise ValueError("Unsupported output format parameter")
        w, h = p.get("width"), p.get("height")
        n, d = p.get("fps_num", 30), p.get("fps_den", 1)
        if any(type(v) is not int for v in (w, h, n, d)) or not (240 <= w <= 3840 and 240 <= h <= 3840 and w % 2 == 0 and h % 2 == 0 and 1 <= n / max(d, 1) <= 60 and d > 0):
            raise ValueError("Invalid even-sized output format or rational frame rate")
        timeline.output_settings.update(width=w, height=h)
        timeline.fps_num, timeline.fps_den = n, d

    def _update_project_settings(self, timeline: CanonicalTimeline, action: EditAction) -> None:
        allowed = {"heading", "global_subtitle_style", "caption_design_v1", "caption_brands_v1", "caption_sequence_review_v1"}
        unexpected = set(action.parameters) - allowed
        if unexpected:
            raise PlanApplyError(f"Unsupported project setting keys: {sorted(unexpected)}", code="invalid_parameter")
        for key, value in action.parameters.items():
            if not isinstance(value, dict):
                raise PlanApplyError(f"Project setting {key} must be an object", code="invalid_parameter")
            if key == 'caption_sequence_review_v1':
                from .caption_sequence_review import validate_setting
                from .media import resolve_canonical_media
                validate_setting(timeline, value, resolve_canonical_media)
            timeline.project_settings[key] = copy.deepcopy(value)

    def _add_source_clip(self, timeline: CanonicalTimeline, action: EditAction) -> None:
        track = timeline.track("video")
        self._assert_unlocked(track)
        props = copy.deepcopy(action.parameters)
        item_id = str(props.pop("item_id", None) or f"clip_{action.action_id}")
        media_id = props.pop("media_id", None)
        media_payload = props.pop("media", None)

        if media_payload:
            media_asset = MediaAsset.model_validate(media_payload)
            existing = timeline.media.get(media_asset.media_id)
            if existing and existing != media_asset:
                raise PlanApplyError("Cannot replace media already referenced by the timeline", code="invalid_parameter")
            timeline.media[media_asset.media_id] = media_asset
            if not media_id:
                media_id = media_asset.media_id

        if not media_id or media_id not in timeline.media:
            raise PlanApplyError(f"ADD_SOURCE_CLIP requires registered media_id: {media_id}", code="target_not_found")

        asset = timeline.media[media_id]
        source_in_us = int(props.get("source_in_us", 0))
        source_out_us = int(props.get("source_out_us", asset.duration_us))
        if source_out_us <= source_in_us:
            raise PlanApplyError(f"ADD_SOURCE_CLIP invalid source bounds: [{source_in_us}, {source_out_us}]", code="invalid_parameter")
        if source_in_us < 0 or source_out_us > asset.duration_us:
            raise PlanApplyError("Source interval exceeds registered media duration", code="invalid_parameter")

        speed_num = int(props.get("speed_num", 1))
        speed_den = int(props.get("speed_den", 1))
        if speed_num <= 0 or speed_den <= 0:
            raise PlanApplyError("Clip speed must be positive", code="invalid_parameter")
        clip_duration_us = int(round((source_out_us - source_in_us) * speed_den / speed_num))

        if action.interval:
            timeline_start_us = action.interval.start_us
            timeline_end_us = action.interval.end_us
        else:
            timeline_start_us = max((item.timeline_end_us for item in track.items), default=0)
            timeline_end_us = timeline_start_us + clip_duration_us

        ripple = bool(props.get("ripple", False))
        # This additive action has no composition/keyframe insertion remapper.
        # Reject unsupported ripple insertions rather than moving only video/audio.
        if ripple and (timeline.composition.layers or any(item.timeline_end_us > timeline_start_us for t in timeline.tracks for item in t.items)):
            raise PlanApplyError("Ripple insertion requires coordinated track/composition remapping", code="capability_unavailable")
        if ripple and any(item.timeline_start_us >= timeline_start_us for item in track.items):
            for item in track.items:
                if item.timeline_start_us >= timeline_start_us:
                    item.timeline_start_us += clip_duration_us
                    item.timeline_end_us += clip_duration_us
            try:
                audio_track = timeline.track("audio")
                for item in audio_track.items:
                    if item.timeline_start_us >= timeline_start_us:
                        item.timeline_start_us += clip_duration_us
                        item.timeline_end_us += clip_duration_us
            except KeyError:
                pass

        transform = Transform.model_validate(props.get("transform", {}))
        framing_mode = str(props.get("framing_mode") or "COVER")
        clip_properties = dict(props.get("properties") or {})
        clip_properties["framing_mode"] = framing_mode
        video_item = TimelineItem(
            item_id=item_id,
            item_type="video",
            media_id=media_id,
            timeline_start_us=timeline_start_us,
            timeline_end_us=timeline_end_us,
            source_in_us=source_in_us,
            source_out_us=source_out_us,
            speed_num=speed_num,
            speed_den=speed_den,
            transform=transform,
            properties=clip_properties,
            provenance=_provenance(action),
            metadata=copy.deepcopy(action.metadata),
        )
        track.items.append(video_item)
        track.items.sort(key=lambda item: (item.timeline_start_us, item.item_id))

        include_audio = bool(props.get("include_audio", True))
        if include_audio and asset.has_audio is not False:
            try:
                audio_track = timeline.track("audio")
                self._assert_unlocked(audio_track)
                audio_item = TimelineItem(
                    item_id=f"audio_{item_id}",
                    item_type="audio",
                    media_id=media_id,
                    timeline_start_us=timeline_start_us,
                    timeline_end_us=timeline_end_us,
                    source_in_us=source_in_us,
                    source_out_us=source_out_us,
                    speed_num=speed_num,
                    speed_den=speed_den,
                    properties={"role": "voice", "gain": float(props.get("audio_gain", 1.0))},
                    provenance=_provenance(action),
                )
                audio_track.items.append(audio_item)
                audio_track.items.sort(key=lambda item: (item.timeline_start_us, item.item_id))
            except KeyError:
                pass

    @staticmethod
    def _diff_summary(before: dict, after: dict) -> dict:
        def counts(value):
            return {track["kind"]: len(track["items"]) for track in value["tracks"]}
        return {
            "duration_us": {"before": before["duration_us"], "after": after["duration_us"]},
            "item_counts": {"before": counts(before), "after": counts(after)},
            "changed": before != after,
        }
