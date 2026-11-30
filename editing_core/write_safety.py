"""Shared mutation preconditions; no creative policy or project persistence."""
from contextvars import ContextVar
from contextlib import contextmanager
import copy

request_revision = ContextVar("neptune_request_revision", default=None)
request_operation = ContextVar("neptune_request_operation", default=None)
engine_commit = ContextVar("neptune_engine_commit", default=False)


@contextmanager
def validated_engine_commit():
    token = engine_commit.set(True)
    try:
        yield
    finally:
        engine_commit.reset(token)


def assert_locks(before, after, unlock_tracks=(), unlock_items=(), unlock_transitions=()):
    """Check every locked object, including indirect edits such as ripple retiming."""
    from .engine import PlanApplyError
    new_tracks = {track.track_id: track for track in after.tracks}
    for track in before.tracks:
        new = new_tracks.get(track.track_id)
        if track.locked and track.track_id not in unlock_tracks and track != new:
            raise PlanApplyError(f"Track is locked: {track.track_id}", code="locked_target")
        new_items = {item.item_id: item for item in new.items} if new else {}
        for item in track.items:
            if item.locked and item.item_id not in unlock_items and item != new_items.get(item.item_id):
                raise PlanApplyError(f"Item is locked: {item.item_id}", code="locked_target")
    if before.project_settings.get("audio_mix") != after.project_settings.get("audio_mix"):
        if any(track.kind == "audio" and (track.locked or any(item.locked for item in track.items)) for track in before.tracks):
            raise PlanApplyError("Locked audio protects mix settings", code="locked_target")
    for effect in before.composition.transitions:
        if effect.locked:
            for identity in (effect.from_item_id,effect.to_item_id):
                try:unchanged=before.item(identity)[1]==after.item(identity)[1]
                except KeyError:unchanged=False
                if not unchanged:raise PlanApplyError("Locked transition protects its source boundary",code="locked_target")
    old_effects={e.transition_id:e for e in before.composition.transitions}
    new_effects={e.transition_id:e for e in after.composition.transitions}
    for identity in old_effects.keys()|new_effects.keys():
        old,new=old_effects.get(identity),new_effects.get(identity)
        if old==new:continue
        for effect in (old,new):
            if effect:
                for item_id in (effect.from_item_id,effect.to_item_id):
                    try:track,item=before.item(item_id)
                    except KeyError:continue
                    if track.locked or item.locked:
                        raise PlanApplyError("Locked picture protects its transition",code="locked_target")
    caption_tracks = [track for track in before.tracks if track.kind == "caption"]
    if any(track.locked or any(item.locked for item in track.items) for track in caption_tracks):
        if before.project_settings.get("global_subtitle_style") != after.project_settings.get("global_subtitle_style"):
            raise PlanApplyError("Locked captions protect the shared subtitle style", code="locked_target")
    for field, id_field in (("layers", "layer_id"), ("tracks", "track_id"), ("transitions", "transition_id")):
        newer = {getattr(item, id_field): item for item in getattr(after.composition, field)}
        for item in getattr(before.composition, field):
            if field == "transitions" and item.transition_id in unlock_transitions:
                expected = item.model_copy(update={"locked": False})
                if newer.get(item.transition_id) == expected:
                    continue
            if getattr(item, "locked", False) and item != newer.get(getattr(item, id_field)):
                raise PlanApplyError(f"Composition object is locked: {getattr(item, id_field)}", code="locked_target")


def assert_legacy_caption_compatible(before, after):
    """Timed caption content uses the one atomic text/word correction action."""
    from .adapters import legacy_state_to_timeline
    from .engine import PlanApplyError
    incoming = {caption.get('id'): caption for caption in after.get('subtitles', [])}
    saved = {caption.get('id'): caption for caption in before.get('subtitles', [])}
    protected_ids = {identity for identity, caption in saved.items() if caption.get('words')}
    if before.get('canonical_timeline'):
        protected_ids.update(caption.item_id for track in legacy_state_to_timeline(before).tracks if track.kind == 'caption'
                             for caption in track.items if caption.words or caption.metadata.get('caption_source_v1'))
    for identity in protected_ids:
        old, new = saved.get(identity), incoming.get(identity)
        # Additional canonical caption tracks have no legacy mirror. The
        # topology gate below preserves their exact contents independently.
        if old is None and new is None:
            continue
        if old is None or new is None or any(old.get(key) != new.get(key) for key in ('text', 'words', 'start', 'end')):
            raise PlanApplyError('Correct timed caption text and words together through the caption editor; timing and source changes require explicit alignment.',
                                 code='typed_caption_requires_correction', details={'caption_id': identity})


def validate_legacy_write(before, after, replace_source=False):
    from .adapters import legacy_state_to_timeline, merge_legacy_presentation, assert_legacy_audio_compatible
    from .engine import PlanApplyError
    old = before.get("canonical_timeline")
    incoming = after.get("canonical_timeline")
    if not replace_source:
        assert_legacy_caption_compatible(before, after)
    if not old and incoming:
        raise PlanApplyError("Canonical topology must be created through EditEngine", code="canonical_write_required")
    if old:
        if replace_source:
            timeline = legacy_state_to_timeline(before)
            retained_caption_ids = {caption.get('id') for caption in after.get('subtitles', [])}
            for track in timeline.tracks:
                if track.kind == 'caption' and any(item.item_id in retained_caption_ids and
                        (item.metadata.get('caption_source_v1') or item.metadata.get('caption_corrections_v1'))
                        for item in track.items):
                    raise PlanApplyError('Source replacement cannot retain bound or corrected captions from the previous recording. Explicitly reset the timeline or remove those captions first.',
                                         code='caption_source_changed')
            empty = timeline.model_copy(deep=True)
            for track in empty.tracks:
                track.items = []
            empty.composition.layers = []
            empty.composition.transitions = []
            empty.composition.tracks = []
            assert_locks(timeline, empty)
            if incoming:
                raise PlanApplyError("Source replacement must invalidate old mappings", code="canonical_write_required")
        else:
            if not incoming:
                raise PlanApplyError("Legacy save cannot remove the canonical timeline", code="canonical_write_required")
            assert_legacy_audio_compatible(before, after)
            # Only the legacy projection's presentation fields may change.
            proposed = copy.deepcopy(after)
            proposed["canonical_timeline"] = copy.deepcopy(old)
            expected = merge_legacy_presentation(proposed, authoritative_state=before)
            left = legacy_state_to_timeline(expected)
            right = legacy_state_to_timeline(after)
            left.project_revision = right.project_revision
            if left != right:
                raise PlanApplyError("Legacy save cannot change canonical topology or locks", code="canonical_write_required")
            if before.get("video") != after.get("video"):
                raise PlanApplyError("Change canonical media/output through a typed action or import", code="canonical_write_required")
            assert_locks(legacy_state_to_timeline(before), right)
    if after.get("canonical_timeline"):
        from sequence_color.contracts import validate_stack
        validate_stack(after,legacy_state_to_timeline(after))
    old_color = before.get("color_grading", {})
    new_color = after.get("color_grading", {})
    if old_color.get("locked") and {k:v for k,v in old_color.items() if k != "locked"} != {k:v for k,v in new_color.items() if k != "locked"}:
        raise PlanApplyError("Color grade is locked", code="locked_target")


PROJECT_MUTATIONS = frozenset({
    "/api/project", "/api/project/undo", "/api/project/redo", "/api/project/restore",
    "/api/upload", "/api/pixabay/add_overlay", "/api/pixabay/download", "/api/overlay/delete",
    "/api/broll/auto_match", "/api/broll/add_local", "/api/ai/apply_plan",
    "/api/ai/auto_edit", "/api/auto_edit", "/api/transcribe", "/api/selects/apply",
    "/api/audio-intelligence/apply", "/api/edit-plan/apply", "/api/edit-action/apply",
})


def install_write_preconditions(app, manager):
    from fastapi.responses import JSONResponse

    from project_manager import StaleRevisionError, PersistenceError
    from .engine import PlanApplyError, PlanConflictError

    @app.exception_handler(StaleRevisionError)
    @app.exception_handler(PlanConflictError)
    async def stale_write(request, exc):
        return JSONResponse(status_code=409, content={"status": "conflict", "code": "stale_revision", "message": str(exc)})

    @app.exception_handler(PersistenceError)
    async def failed_persistence(request, exc):
        return persistence_response(exc)

    @app.exception_handler(PlanApplyError)
    async def protected_write(request, exc):
        return JSONResponse(status_code=423 if exc.code == "locked_target" else 400,
                            content={"code": exc.code, "message": str(exc)})

    @app.middleware("http")
    async def require_revision(request, call_next):
        if request.method not in ("POST", "PUT", "PATCH", "DELETE") or request.url.path not in PROJECT_MUTATIONS:
            return await call_next(request)
        expected = request.headers.get("X-Neptune-Revision")
        payload = {}
        if "application/json" in request.headers.get("content-type", ""):
            try:
                payload = await request.json()
            except ValueError:
                pass
        nested = payload.get("plan") if isinstance(payload, dict) else None
        body_revision = payload.get("expected_revision", nested.get("expected_revision") if isinstance(nested, dict) else None) if isinstance(payload, dict) else None
        try:
            if expected is None:
                expected = body_revision
            if expected is None or int(expected) < 1:
                return JSONResponse(status_code=428, content={"code": "revision_required", "message": "Supply expected_revision or X-Neptune-Revision"})
            expected = int(expected)
            if body_revision is not None and int(body_revision) != expected:
                return JSONResponse(status_code=409, content={"status": "conflict", "code": "stale_revision"})
            if int(manager().get_state().get("revision", 1)) != expected:
                return JSONResponse(status_code=409, content={"status": "conflict", "code": "stale_revision"})
        except PersistenceError as exc:
            return persistence_response(exc)
        except (TypeError, ValueError):
            return JSONResponse(status_code=400, content={"code": "invalid_revision"})
        token = request_revision.set(expected)
        operation_token = request_operation.set(request.headers.get('X-Neptune-Operation'))
        try:
            return await call_next(request)
        finally:
            request_revision.reset(token)
            request_operation.reset(operation_token)


def persistence_response(exc):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=503, content={
        'status': 'recovery_required' if exc.code == 'recovery_required' else 'failed',
        'code': exc.code, 'message': str(exc), 'committed': exc.committed,
        'current_revision': exc.revision, 'operation_id': exc.operation_id})
