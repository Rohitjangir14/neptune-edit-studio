from __future__ import annotations

import os

import cv2
from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response, FileResponse
from pydantic import ValidationError

from .actions import EditAction, EditPlan
from .adapters import legacy_state_to_timeline
from .capabilities import capability_registry
from .engine import EditEngine, PlanApplyError, PlanConflictError
from .rendering import TimelineFrameReader, output_dimensions
from .timebase import output_frame_count, output_frame_time_us, us_to_frames
from fractions import Fraction


def _error(exc: Exception, status: int = 400) -> JSONResponse:
    return JSONResponse(status_code=status, content={
        "status": "error", "error": {
            "code": getattr(exc, "code", "invalid_request"), "message": str(exc),
            "details": getattr(exc, "details", {}),
        }
    })


def _schema_error(exc: ValidationError, subject: str) -> PlanApplyError:
    errors = exc.errors(include_url=False)
    locations = [tuple(str(part) for part in item.get("loc", ())) for item in errors]
    if any("action_type" in location for location in locations):
        code = "unsupported_action"
    elif any(any(part in ("interval", "start_us", "end_us", "time_us") for part in location) for location in locations):
        code = "invalid_time"
    else:
        code = "schema_validation_failed"
    return PlanApplyError(f"{subject} schema validation failed", code=code, details={"errors": errors})


class CompositionPreviewResources:
    """One immutable, owned native window; not a cross-request media cache.

    The trusted window owner validates source bytes before work and publication.
    Ordinary HTTP stills continue creating and releasing their own resources.
    """
    def __init__(self):
        self.identity=None;self.timeline=None;self.reader=None;self.postlayers=None
        self.closed=False;self.metrics={}

    def bind(self,state,options):
        from .provenance import object_sha256
        identity=object_sha256([state,options])
        if self.closed:raise ValueError('Native preview resources are closed')
        if self.identity is not None and identity!=self.identity:
            raise ValueError('Native preview window state or monitor choices changed')
        self.identity=identity

    def __enter__(self):return self

    def __exit__(self,*_):self.close()

    def close(self):
        if self.closed:return
        self.closed=True
        try:
            if self.reader is not None:
                self.reader.release()
                self.metrics['decoder']=dict(getattr(self.reader,'decoder_stats',{}))
        finally:
            if self.postlayers is not None:
                visual,_,_,_=self.postlayers
                for overlay in visual:
                    if overlay.get('cap') is not None:overlay['cap'].release()
            self.reader=None;self.postlayers=None;self.timeline=None


def render_composition_preview(project_manager, time_us: int, bypass_color: bool = False, revision: int | None = None, scopes: bool = False, include_captions: bool = False, *, performance_runtime=None, captions_visible=True, overlays_visible=True, _resources=None):
    """Render one browser-preview frame with authoritative export semantics."""
    state = project_manager.get_state()
    if revision is not None and revision != state.get("revision", 1):
        return _error(PlanConflictError(revision, state.get("revision", 1)), 409)
    if _resources is not None:
        try:_resources.bind(state,[bypass_color,include_captions,captions_visible,overlays_visible])
        except ValueError as exc:return _error(PlanApplyError(str(exc),code='preview_failed'))
    timeline = _resources.timeline if _resources is not None and _resources.timeline is not None else legacy_state_to_timeline(state)
    if include_captions and not overlays_visible:
        timeline.track('overlay').muted = True
    if time_us < 0 or time_us > timeline.duration_us:
        return _error(PlanApplyError("Preview time is outside the timeline", code="invalid_time",
                                     details={"time_us": time_us, "duration_us": timeline.duration_us}))
    output = timeline.output_settings
    source_width, source_height = output_dimensions(timeline, state)
    scale = min(1.0, 720 / max(source_width, source_height))
    preview_width, preview_height = max(1, round(source_width * scale)), max(1, round(source_height * scale))
    # Native-text review must measure text on the export canvas before
    # downsampling. The default picture/scopes contract stays unchanged.
    width, height = (source_width, source_height) if include_captions else (preview_width, preview_height)

    def resolve_media(uri: str) -> str:
        if os.path.isabs(uri):
            return uri
        return os.path.abspath(uri.replace("/", os.sep))

    # Audio-label evidence gates the text that is actually displayed. Picture
    # scopes and caption-hidden monitors retain the existing speech/source gates
    # without becoming unavailable after an unrelated audio edit.
    preparing=_resources is None or _resources.reader is None
    if preparing and include_captions and captions_visible:
        from .caption_annotations import validate_media as validate_caption_audio
        try:
            track=timeline.track('caption')
            selected={i.item_id for i in track.items if i.enabled and not track.muted}
            validate_caption_audio(timeline,resolve_media,selected)
        except (OSError,ValueError) as exc:
            return _error(PlanApplyError(str(exc),code=getattr(exc,'code','preview_failed')))

    from sequence_color.contracts import validate_stack
    try:
        if preparing and not bypass_color:validate_stack(state,timeline)
    except ValueError as exc:return _error(PlanApplyError(str(exc),code="color_stack_conflict"))
    if bypass_color:
        for clip in timeline.track("video").items:clip.properties.pop("sequence_color",None)
    # Reuse immutable picture work for normal managed-media projects. The
    # existing explicit resolver remains for legacy local-path projects.
    managed=all(not os.path.isabs(a.resolver_uri) for a in timeline.media.values())
    if not preparing:
        reader=_resources.reader
    elif managed and performance_runtime is not None:
        runtime=performance_runtime() if callable(performance_runtime) else performance_runtime
        preview_state=dict(state,canonical_timeline=timeline.model_dump(mode='json'))
        try:
            snapshot=runtime.snapshot(preview_state)
            reader=runtime.reader(snapshot,width,height,lambda:project_manager.get_state().get('revision',1)!=state.get('revision',1))
        except (OSError,ValueError) as exc:
            return _error(PlanApplyError(str(exc),code='preview_failed'))
    else:
        try:
            reader = TimelineFrameReader(timeline, resolve_media, width, height,
                                         **({'decode_backend': 'pts'} if include_captions else {}))
        except (OSError,ValueError,RuntimeError) as exc:
            return _error(PlanApplyError(str(exc),code='preview_failed'))
    if _resources is not None:
        _resources.reader=reader;_resources.timeline=timeline
    try:
        index = min(max(0, output_frame_count(timeline.duration_us, timeline.fps_num, timeline.fps_den) - 1), us_to_frames(time_us, Fraction(timeline.fps_num, timeline.fps_den)))
        frame = reader.read(output_frame_time_us(index, timeline.fps_num, timeline.fps_den))
        color = state.get('color_grading', {})
        if color.get('curated') and color.get('enabled') and not bypass_color:
            from editing_knowledge_base.color_grading.color_engine import FastColorGradeProcessor
            from editing_knowledge_base.color_grading.curated_director import validate_render_media
            primary = timeline.track('video').items
            if primary:
                validate_render_media(color, resolve_media(timeline.media[primary[0].media_id].resolver_uri), timeline)
            frame = FastColorGradeProcessor(color, width=width, height=height).process_bgr(frame)
        if include_captions:
            from .caption_quality import rendered_caption_state
            from export_engine import (build_caption_postlayers, create_heading_banner, fast_alpha_blend,
                                       build_visual_postlayers, apply_visual_postlayer)
            from performance_pipeline.raster_states import IntervalIndex
            if _resources is not None and _resources.postlayers is not None:
                visual,captions,rasters,heading_rgba=_resources.postlayers
            else:
                projected = rendered_caption_state(state, timeline)
                if not captions_visible:projected['subtitles'] = []
                visual = build_visual_postlayers(projected, timeline, width, height, timeline.fps_num / timeline.fps_den)
                try:
                    heading = create_heading_banner(width, height, projected.get('heading', {}))
                    captions, rasters, heading_rgba = build_caption_postlayers(
                        projected, width, height, timeline.fps_num / timeline.fps_den, heading)
                except BaseException:
                    for overlay in visual:
                        if overlay.get('cap') is not None:overlay['cap'].release()
                    raise
                if _resources is not None:_resources.postlayers=(visual,captions,rasters,heading_rgba)
            try:
                frame = apply_visual_postlayer(frame, IntervalIndex(visual), index, width, height, seek=True)
            finally:
                if _resources is None:
                    for overlay in visual:
                        if overlay.get('cap') is not None:overlay['cap'].release()
            active = captions.at(index)
            if active is not None:
                frame = fast_alpha_blend(frame, rasters.resolve(active['bgra_matrix']))
            elif heading_rgba is not None:
                frame = fast_alpha_blend(frame, heading_rgba)
            if (width, height) != (preview_width, preview_height):
                frame = cv2.resize(frame, (preview_width, preview_height), interpolation=cv2.INTER_AREA)
        ok, encoded = cv2.imencode(".png", frame)
        if not ok:
            raise PlanApplyError("Could not encode composition preview", code="preview_failed")
        current_revision=project_manager.get_state().get('revision',1)
        if current_revision!=state.get('revision',1):
            return _error(PlanConflictError(state.get('revision',1),current_revision),409)
        if scopes:
            import base64
            from color_vnext.scopes import preview_scopes
            result=preview_scopes(frame)
            current_revision=project_manager.get_state().get('revision',1)
            if current_revision!=state.get('revision',1):
                return _error(PlanConflictError(state.get('revision',1),current_revision),409)
            result['frame']={'revision':state.get('revision',1),'requested_time_us':time_us,
                'output_time_us':output_frame_time_us(index,timeline.fps_num,timeline.fps_den),
                'bypass_color':bypass_color,'png':'data:image/png;base64,'+base64.b64encode(encoded.tobytes()).decode('ascii')}
            return JSONResponse(result,headers={'Cache-Control':'no-store'})
        return Response(content=encoded.tobytes(), media_type="image/png",
                        headers={"Cache-Control": "no-store", "X-Neptune-Timeline-Us": str(output_frame_time_us(index, timeline.fps_num, timeline.fps_den)),
                                 "X-Neptune-Text-Contract": "native-caption-postlayer-v1" if include_captions else "composition-only"})
    except (RuntimeError, KeyError, ValueError) as exc:
        return _error(PlanApplyError(str(exc), code="preview_failed"))
    finally:
        if _resources is None:reader.release()


def create_editing_router(project_manager, *, performance_runtime=None) -> APIRouter:
    router = APIRouter()
    engine = EditEngine()

    @router.get("/api/timeline")
    async def get_timeline():
        state = project_manager.get_state()
        return {"status": "success", "revision": state.get("revision", 1),
                "timeline": legacy_state_to_timeline(state).model_dump(mode="json")}

    @router.get("/api/editing/capabilities")
    async def get_capabilities():
        return capability_registry()

    @router.get("/api/timeline/audio")
    def timeline_audio(revision: int, role: str = "mix"):
        """Revision-bound playback of existing canonical audio, using export's filters."""
        import tempfile
        import wave
        import subprocess
        from starlette.background import BackgroundTask
        from .rendering import build_voice_timeline_command, render_canonical_audio
        from export_engine import resolve_canonical_media
        state = project_manager.get_state()
        if revision != state.get("revision", 1):
            return _error(PlanConflictError(revision, state.get("revision", 1)), 409)
        if role not in ("mix", "voice", "bgm", "ambience", "sfx"):
            return _error(ValueError("Unknown audio role"))
        timeline = legacy_state_to_timeline(state)
        work = tempfile.TemporaryDirectory(prefix="neptune_audio_preview_")
        try:
            from .audio_rendering import render_audio
            output = render_audio(timeline, work.name, resolve_canonical_media, None if role == "mix" else role)
            if output is None:
                output = os.path.join(work.name, "silence.wav")
                with wave.open(output, "wb") as stream:
                    stream.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
                    frames = output_frame_count(timeline.duration_us, timeline.fps_num, timeline.fps_den)
                    numerator = frames * timeline.fps_den * 48000
                    remaining = max(1, (2*numerator + timeline.fps_num)//(2*timeline.fps_num))
                    while remaining:
                        block = min(remaining, 48000)
                        stream.writeframesraw(bytes(block * 4))
                        remaining -= block
            return FileResponse(output, media_type="audio/wav", headers={"Cache-Control": "no-store"},
                                background=BackgroundTask(work.cleanup))
        except Exception as exc:
            work.cleanup()
            return _error(PlanApplyError(str(exc), code="audio_preview_failed"))

    @router.get("/api/composition/preview-frame")
    def composition_preview_frame(time_us: int, bypass_color: bool = False, revision: int | None = None, scopes: bool = False, include_captions: bool = False, captions_visible: bool = True, overlays_visible: bool = True):
        return render_composition_preview(project_manager, time_us, bypass_color, revision, scopes, include_captions, performance_runtime=performance_runtime, captions_visible=captions_visible, overlays_visible=overlays_visible)

    def parse_plan(payload: dict) -> EditPlan:
        if "plan" in payload:
            payload = payload["plan"]
        return EditPlan.model_validate(payload)

    @router.post("/api/audio/source-policy/plan")
    async def source_audio_policy_plan(payload: dict):
        """Read-only proposal; publication still uses the ordinary edit-plan route."""
        from .source_audio_policy import build_source_audio_policy_plan
        try:
            if set(payload) != {"expected_revision", "source_audio_policy"} or type(payload["expected_revision"]) is not int:
                raise PlanApplyError("Expected an exact revision and explicit source-audio policy", code="invalid_parameter")
            state = project_manager.get_state()
            if payload["expected_revision"] != state.get("revision", 1):
                raise PlanConflictError(payload["expected_revision"], state.get("revision", 1))
            plan, ids = build_source_audio_policy_plan(state, payload["source_audio_policy"])
            report = engine.validate(state, plan)
            if not report["valid"]:
                raise PlanApplyError("Source-audio policy plan was rejected", details=report)
            return {"status": "success", "plan": plan.model_dump(mode="json"), "muted_item_ids": ids}
        except PlanConflictError as exc:
            return _error(exc, 409)
        except (PlanApplyError, ValueError) as exc:
            return _error(exc)

    @router.post("/api/edit-plan/validate")
    async def validate_plan(payload: dict):
        try:
            return engine.validate(project_manager.get_state(), parse_plan(payload))
        except ValidationError as exc:
            return _error(_schema_error(exc, "Plan"))
        except PlanConflictError as exc:
            return _error(exc, 409)
        except PlanApplyError as exc:
            return _error(exc)

    @router.post("/api/edit-plan/dry-run")
    async def dry_run_plan(payload: dict):
        try:
            return engine.dry_run(project_manager.get_state(), parse_plan(payload))
        except ValidationError as exc:
            return _error(_schema_error(exc, "Plan"))
        except PlanConflictError as exc:
            return _error(exc, 409)
        except PlanApplyError as exc:
            return _error(exc)

    @router.post("/api/edit-plan/apply")
    async def apply_plan(payload: dict):
        try:
            plan = parse_plan(payload)
            return engine.apply_plan(project_manager, plan, payload.get("description"))
        except ValidationError as exc:
            return _error(_schema_error(exc, "Plan"))
        except PlanConflictError as exc:
            return _error(exc, 409)
        except PlanApplyError as exc:
            return _error(exc)

    @router.post("/api/edit-action/apply")
    async def apply_single_action(payload: dict):
        try:
            state = project_manager.get_state()
            action_payload = payload.get("action", payload)
            action = EditAction.model_validate(action_payload)
            plan = EditPlan(expected_revision=int(payload.get("expected_revision", state.get("revision", 1))), actions=[action])
            return engine.apply_plan(project_manager, plan, payload.get("description") or action.action_type.value)
        except ValidationError as exc:
            return _error(_schema_error(exc, "Action"))
        except PlanConflictError as exc:
            return _error(exc, 409)
        except PlanApplyError as exc:
            return _error(exc)

    return router
