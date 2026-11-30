import os
import sys
import json
import time
import shutil
import re
import uuid
import copy
from fastapi import FastAPI, Request, BackgroundTasks, UploadFile, File
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from editing_core.browser_origin import BrowserOriginMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from typing import Optional, Literal
from pydantic import BaseModel
import cv2
from pixabay_client import PixabayClient
from project_manager import project_manager, StaleRevisionError, PersistenceError
from export_engine import export_project, preflight_export
from job_manager import (
    job_manager,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_FAILED,
    JOB_STATUS_CANCELLED
)
import hw_encoder
import render_backend
from functools import wraps
from owned_process import process_scope, ProcessCleanupError
from broll_service import broll_service
from editing_core.api import create_editing_router
from editing_core.adapters import merge_legacy_presentation
from editing_core.actions import (
    EditPlan as CanonicalEditPlan,
    EditAction as CanonicalEditAction,
    ActionType as CanonicalActionType,
    ActionInterval as CanonicalActionInterval,
    PlanOrigin as CanonicalPlanOrigin,
)
from editing_core.engine import EditEngine as CanonicalEditEngine, PlanApplyError, PlanConflictError
from editing_core.timebase import seconds_to_us

sys.stdout.reconfigure(encoding='utf-8')

class MediaAwareGZipMiddleware(GZipMiddleware):
    """
    Applies GZip compression to API responses and web text/JSON assets while
    bypassing binary media streams (video, audio, images) and range requests.
    This eliminates CPU spikes and preserves native hardware video decoding.
    """
    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            path = scope.get("path", "")
            if path.startswith(("/video", "/assets", "/uploads", "/bgm", "/input_videos")) or path.lower().endswith(
                (".mp4", ".mov", ".webm", ".m4v", ".mp3", ".wav", ".aac", ".jpg", ".jpeg", ".png", ".webp")
            ):
                await self.app(scope, receive, send)
                return
        await super().__call__(scope, receive, send)

app = FastAPI(title="AI Video B-Roll & Subtitle Studio 2.0")
app.add_middleware(MediaAwareGZipMiddleware, minimum_size=1000)


@app.middleware("http")
async def add_no_cache_headers(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.endswith(".html"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"
    elif path.startswith("/static"):
        response.headers["Cache-Control"] = "no-cache"
    return response

client = PixabayClient()

# Global export state
export_state = {
    "status": "idle", # idle, processing, completed, failed
    "progress": 0,
    "message": "Ready",
    "output_file": None
}

os.makedirs("input_videos", exist_ok=True)
os.makedirs("output_videos", exist_ok=True)

app.mount("/static", StaticFiles(directory="static"), name="static")
app.mount("/assets", StaticFiles(directory="assets"), name="assets")
app.mount("/uploads", StaticFiles(directory="uploads"), name="uploads")
app.mount("/input_videos", StaticFiles(directory="input_videos"), name="input_videos")
app.mount("/output_videos", StaticFiles(directory="output_videos"), name="output_videos")
app.mount("/bgm", StaticFiles(directory="background music"), name="bgm")
from performance_pipeline.runtime import shared_runtime
app.include_router(create_editing_router(project_manager,performance_runtime=shared_runtime))
from editing_core.caption_api import create_caption_router
app.include_router(create_caption_router(project_manager))
from audio_intelligence.api import create_audio_router
app.include_router(create_audio_router(project_manager))
from motion_intelligence.api import create_motion_router
app.include_router(create_motion_router(project_manager))
from sequence_color.api import create_router as create_sequence_color_router
app.include_router(create_sequence_color_router(project_manager))
from color_vnext.api import create_router as create_color_vnext_router
app.include_router(create_color_vnext_router(project_manager))
from creative_director.api import create_router as create_creative_director_router
app.include_router(create_creative_director_router(project_manager))
from visual_continuity.api import create_router as create_visual_continuity_router
app.include_router(create_visual_continuity_router(project_manager))
from typography_intelligence.api import create_router as create_typography_router
app.include_router(create_typography_router(project_manager))
from performance_pipeline.api import create_performance_router
app.include_router(create_performance_router(project_manager))
from temporal_masking.api import create_router as create_masking_router
app.include_router(create_masking_router(project_manager))
from editing_core.write_safety import install_write_preconditions
install_write_preconditions(app, lambda: project_manager)
app.add_middleware(BrowserOriginMiddleware)

@app.get("/")
async def index():
    return FileResponse("static/index.html")

# ----------------- Project & State Endpoints ----------------- #

@app.get("/api/project")
async def get_project():
    return project_manager.get_state()

@app.get('/api/project/persistence')
async def get_project_persistence():
    return project_manager.get_persistence_status()

class ProjectUpdateModel(BaseModel):
    description: str = "User Edit"
    state: dict
    expected_revision: Optional[int] = None
    operation_id: Optional[str] = None

@app.post("/api/project")
async def save_project(payload: ProjectUpdateModel):
    try:
        incoming_state = copy.deepcopy(payload.state)
        authoritative_state = project_manager.get_state()
        if authoritative_state.get("canonical_timeline"):
            incoming_state["canonical_timeline"] = copy.deepcopy(authoritative_state["canonical_timeline"])
        else:
            # Canonical topology can only be introduced by the typed action engine.
            incoming_state.pop("canonical_timeline", None)
        reconciled_state = merge_legacy_presentation(incoming_state, authoritative_state=authoritative_state)
        updated = project_manager.update_state(
            reconciled_state,
            description=payload.description,
            expected_revision=payload.expected_revision,
            operation_id=payload.operation_id
        )
        return {"status": "success", "state": updated, "revision": updated.get("revision", 1)}
    except StaleRevisionError as sre:
        return JSONResponse(
            status_code=409,
            content={
                "status": "conflict",
                "message": str(sre),
                "current_revision": project_manager.get_state().get("revision", 1)
            }
        )
    except PlanApplyError as exc:
        return JSONResponse(
            status_code=423 if exc.code == "locked_target" else 400,
            content={"status": "error", "code": exc.code, "message": str(exc), "details": exc.details}
        )
    except PersistenceError as exc:
        from editing_core.write_safety import persistence_response
        return persistence_response(exc)
    except Exception as e:
        return JSONResponse(status_code=400, content={"status": "error", "message": f"Invalid project state: {str(e)}"})

@app.post("/api/project/undo")
async def undo_project():
    res = project_manager.undo()
    return res

@app.post("/api/project/redo")
async def redo_project():
    res = project_manager.redo()
    return res

@app.get("/api/project/history")
async def get_history():
    return project_manager.get_history()

class RestoreModel(BaseModel):
    index: int

@app.post("/api/project/restore")
async def restore_revision(payload: RestoreModel):
    res = project_manager.restore_revision(payload.index)
    return res

UPLOAD_DIR = "uploads"

def sanitize_and_generate_filename(raw_filename: str, target_dir: str = None) -> tuple[str, str]:
    """
    Validates a raw filename and produces a collision-resistant stored filename
    while retaining useful original name metadata.

    Returns:
        (stored_filename, original_display_name)
    Raises:
        ValueError: if filename is empty, None, or invalid.
    """
    if not raw_filename or not isinstance(raw_filename, str) or not raw_filename.strip():
        raise ValueError("Filename is required and cannot be empty.")

    # Strip any directory path components (handling both / and \)
    cleaned = raw_filename.replace('\\', '/').split('/')[-1].strip()
    # Remove control characters and null bytes
    cleaned = re.sub(r'[\x00-\x1f\x7f]', '', cleaned).strip()

    # Reject navigation dots or strings consisting only of dots/punctuation/spaces
    if not cleaned or not cleaned.strip('._- \t\r\n') or cleaned in ('.', '..'):
        raise ValueError("Filename cannot be empty, navigation dots, or punctuation only.")

    stem, ext = os.path.splitext(cleaned)
    # Reject empty stem
    if not stem.strip('._- '):
        raise ValueError("Filename stem cannot be empty or punctuation only.")

    # Sanitize stem: retain letters, digits, underscores, hyphens, and dots
    safe_stem = re.sub(r'[^a-zA-Z0-9_\-\.]', '_', stem)
    safe_stem = re.sub(r'_+', '_', safe_stem).strip('._-')
    if not safe_stem:
        raise ValueError("Filename does not contain valid alphanumeric characters.")
    safe_stem = safe_stem[:60]

    # Sanitize ext: letters and digits only
    safe_ext = re.sub(r'[^a-zA-Z0-9]', '', ext.lower())
    extension = f".{safe_ext}" if safe_ext else ""

    # Generate unique collision-resistant filename
    dir_to_check = target_dir or UPLOAD_DIR
    abs_dir = os.path.abspath(dir_to_check)

    unique_token = uuid.uuid4().hex[:10]
    stored_name = f"{safe_stem}_{unique_token}{extension}"

    while os.path.exists(os.path.join(abs_dir, stored_name)):
        unique_token = uuid.uuid4().hex[:10]
        stored_name = f"{safe_stem}_{unique_token}{extension}"

    return stored_name, cleaned

MAX_UPLOAD_SIZE = int(os.environ.get("NEPTUNE_MAX_UPLOAD_SIZE", 1024 * 1024 * 1024))  # 1 GB default

@app.post("/api/upload")
async def upload_video(file: UploadFile = File(...), reset_timeline: bool = False):
    from media_probe import MediaProbeError, probe_media_metadata, validate_video_metadata
    if not file or not file.filename:
        return JSONResponse(status_code=400, content={"status": "error", "message": "No file uploaded or filename is missing."})

    # 1. Validate filename & generate collision-resistant stored filename
    try:
        stored_name, orig_display_name = sanitize_and_generate_filename(file.filename, target_dir=UPLOAD_DIR)
    except ValueError as val_err:
        return JSONResponse(status_code=400, content={"status": "error", "message": str(val_err)})

    # 2. Verify target directory and boundary safety
    upload_dir = os.path.abspath(UPLOAD_DIR)
    os.makedirs(upload_dir, exist_ok=True)
    dest_path = os.path.abspath(os.path.join(upload_dir, stored_name))

    try:
        common = os.path.commonpath([upload_dir, dest_path])
    except ValueError:
        return JSONResponse(status_code=400, content={"status": "error", "message": "Invalid upload destination path."})

    if common != upload_dir or dest_path == upload_dir:
        return JSONResponse(status_code=400, content={"status": "error", "message": "Directory traversal detected."})

    # 3. Stream write to temporary file with size ceiling and atomic durability
    temp_name = f".upload_{uuid.uuid4().hex}.tmp"
    temp_path = os.path.join(upload_dir, temp_name)
    total_bytes = 0
    chunk_size = 64 * 1024

    try:
        with open(temp_path, "wb") as f_out:
            while True:
                chunk = file.file.read(chunk_size)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > MAX_UPLOAD_SIZE:
                    raise ValueError(f"Upload exceeds maximum allowable size ({MAX_UPLOAD_SIZE // (1024 * 1024)} MB).")
                f_out.write(chunk)
            f_out.flush()
            try:
                os.fsync(f_out.fileno())
            except OSError:
                pass

        if total_bytes == 0:
            if os.path.exists(temp_path):
                os.remove(temp_path)
            return JSONResponse(status_code=400, content={"status": "error", "message": "Uploaded file is empty (0 bytes)."})

        # Probe authoritative media properties with media_probe
        meta = validate_video_metadata(probe_media_metadata(temp_path))
        media_props = {
            "width": meta["width"],
            "height": meta["height"],
            "fps": meta["fps"],
            "duration": meta["duration"],
            "has_audio": meta.get("has_audio", False),
        }

        # Atomic move to final destination
        os.replace(temp_path, dest_path)

    except MediaProbeError as ve:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
        return JSONResponse(status_code=422, content={"status": "error", "message": str(ve)})
    except ValueError as ve:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
        return JSONResponse(status_code=413, content={"status": "error", "message": str(ve)})
    except Exception as e:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
        return JSONResponse(status_code=500, content={"status": "error", "message": f"Upload write failed: {str(e)}"})

    # 4. Only update project state after a successful complete write and validation
    try:
        current_state = copy.deepcopy(project_manager.get_state())
        if "video" not in current_state or not isinstance(current_state["video"], dict):
            current_state["video"] = {}

        rel_source_file = f"uploads/{stored_name}"
        # A newly selected source invalidates source-bound canonical clip mappings.
        current_state.pop("canonical_timeline", None)
        current_state["video"]["source_file"] = rel_source_file
        current_state["video"]["original_name"] = orig_display_name

        if media_props:
            current_state["video"]["width"] = media_props["width"]
            current_state["video"]["height"] = media_props["height"]
            current_state["video"]["fps"] = media_props["fps"]
            current_state["video"]["duration"] = media_props["duration"]
            current_state["video"]["has_audio"] = media_props["has_audio"]

        if reset_timeline:
            current_state["subtitles"] = []
            current_state["overlays"] = []

        updated = project_manager.update_state(
            current_state,
            description=f"Imported Video: {orig_display_name}",
            expected_revision=current_state.get("revision"), replace_source=True
        )

        return {
            "status": "success",
            "source_file": rel_source_file,
            "original_name": orig_display_name,
            "state": updated
        }
    except Exception as e:
        # A committed edit owns this source even when compatibility repair fails.
        if (not isinstance(e, PersistenceError) or not e.committed) and os.path.exists(dest_path):
            try:
                os.remove(dest_path)
            except OSError:
                pass
        if isinstance(e, PersistenceError):
            from editing_core.write_safety import persistence_response
            return persistence_response(e)
        status = 409 if isinstance(e, StaleRevisionError) else (423 if isinstance(e, PlanApplyError) and e.code == "locked_target" else 500)
        return JSONResponse(status_code=status, content={"status": "error", "message": f"Failed to update project state: {str(e)}"})

# ----------------- Whisper AI Transcription ----------------- #
from transcribe_service import run_smart_chunked_transcription, transcribe_state, caption_grouping_signature

class TranscribeRequestModel(BaseModel):
    model_size: str = "large-v3"
    language: str = "auto"
    clip_id: Optional[str] = None
    scope: Literal['single', 'sequence', 'voice'] = 'single'
    clip_ids: Optional[list[str]] = None

def resolve_video_path(src: str) -> str:
    if not src:
        return ""
    if os.path.exists(src):
        return src
    candidates = [
        os.path.join(UPLOAD_DIR, os.path.basename(src)),
        os.path.join("uploads", os.path.basename(src)),
        os.path.join("input_videos", os.path.basename(src)),
        os.path.join("input", os.path.basename(src)),
        os.path.basename(src)
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return src

def tracked_job_worker(function):
    """Hold a Studio reservation until its actual execution owner exits."""
    @wraps(function)
    def run(job_id, *args, **kwargs):
        job = job_manager.get_job(job_id)
        if job is None:
            return
        cleanup_confirmed = False
        try:
            admitted = job.begin_worker()
            with process_scope(job.is_cancelled):
                if admitted:
                    try:
                        function(job_id, *args, **kwargs)
                    except ProcessCleanupError:
                        raise
                    except Exception as exc:
                        job.set_failed(str(exc))
            cleanup_confirmed = True
        except Exception as exc:
            # A containment/wait failure is unresolved ownership. Keep capacity.
            job.require_recovery(str(exc))
        finally:
            if cleanup_confirmed:
                job.finish_worker()
                job_manager.cleanup_job(job_id)
    return run


@tracked_job_worker
def run_transcribe_background(job_id: str, model_size: str, language: str, clip_id: Optional[str] = None):
    job = job_manager.get_job(job_id)
    if not job:
        return
    job.set_running(f"Initializing Whisper {model_size} speech recognition model...")
    transcribe_state["status"] = "processing"
    transcribe_state["progress"] = 5
    transcribe_state["message"] = f"Initializing Whisper {model_size}..."

    state_before = project_manager.get_state()
    try:
        from editing_core.caption_transcription import transcription_target, map_transcription_phrases
        from editing_core.media import resolve_canonical_media
        source_timeline, source_clip, source_asset = transcription_target(state_before, clip_id)
        raw_path = source_asset.resolver_uri
        video_path = resolve_canonical_media(raw_path)
        job.update_progress(15, f"Transcribing audio with Whisper {model_size}...")
        transcribe_state["progress"] = 15
        transcribe_state["message"] = f"Transcribing audio with Whisper {model_size}..."

        analysis = shared_runtime().source_future('transcription', video_path,
            {'model': model_size, 'language': language, 'device': 'cpu', 'compute_type': 'int8',
             'caption_grouping': caption_grouping_signature()},
            lambda: run_smart_chunked_transcription(video_path, model_size=model_size, language=language)).result()
        res = analysis['result']
        job.metadata['performance'] = {k:v for k,v in analysis.items() if k != 'result'}
        phrases = res.get("phrases", [])
        if job.is_cancelled():
            job.metadata['phrases'] = phrases
            return

        # Re-fetch latest project state to verify revision safety and avoid clobbering manual edits!
        cur_state = copy.deepcopy(project_manager.get_state())
        cur_revision = int(cur_state.get("revision", 1))

        # Check revision safety: if project advanced while transcription was running, do not clobber newer edits
        if job.project_revision is not None and cur_revision != job.project_revision:
            job.set_completed(message=f"Transcription completed for revision {job.project_revision}, but project advanced to revision {cur_revision}; subtitles preserved in job metadata without overwriting newer edits.")
            job.metadata["phrases"] = phrases
            job.metadata["conflict"] = "stale_revision"
            job.metadata["expected_revision"] = job.project_revision
            job.metadata["current_revision"] = cur_revision
            transcribe_state["status"] = "completed"
            transcribe_state["progress"] = 100
            transcribe_state["message"] = f"Transcription completed with revision conflict (r{job.project_revision} to r{cur_revision})."
            return

        # Recheck the exact registered source after the unchanged revision gate.
        current_timeline, current_clip, current_asset = transcription_target(cur_state, source_clip.item_id)
        if current_asset.resolver_uri != source_asset.resolver_uri or current_clip.media_id != source_clip.media_id:
            job.set_completed(message="Transcription completed, but the selected source changed; subtitles stored in job metadata.")
            job.metadata['phrases'] = phrases
            job.metadata['conflict'] = 'source_media_changed'
            transcribe_state.update(status='completed', progress=100, message='Transcription completed, but the selected source changed.')
            return

        # Build REMOVE_ITEM + ADD_CAPTION sequence
        mapped_phrases, omitted_outside = map_transcription_phrases(
            source_timeline, source_clip, phrases, analysis['source_sha256'])
        job.metadata['caption_mapping'] = {
            'clip_id': source_clip.item_id, 'media_id': source_clip.media_id,
            'source_in_us': source_clip.source_in_us, 'source_out_us': source_clip.source_out_us,
            'output_start_us': source_clip.timeline_start_us, 'output_end_us': source_clip.timeline_end_us,
            'speed_num': source_clip.speed_num, 'speed_den': source_clip.speed_den,
            'complete_phrases': len(mapped_phrases), 'wholly_outside_source_range': omitted_outside,
            'partial_phrase_policy': 'reject_alignment_required',
        }
        actions = []
        for sub in cur_state.get("subtitles", []) if mapped_phrases else []:
            sub_id = sub.get("id")
            if sub_id:
                actions.append(CanonicalEditAction(
                    action_type=CanonicalActionType.REMOVE_ITEM,
                    target_ids=[sub_id],
                    origin=CanonicalPlanOrigin.USER,
                ))

        for phrase in mapped_phrases:
            actions.append(CanonicalEditAction(
                action_type=CanonicalActionType.ADD_CAPTION,
                interval=CanonicalActionInterval(start_us=phrase['start_us'], end_us=phrase['end_us']),
                parameters={
                    "item_id": phrase['item_id'], "text": phrase['text'],
                    "words": phrase['words'], "style": phrase['style'], "metadata": phrase['metadata'],
                },
                origin=CanonicalPlanOrigin.USER,
            ))

        def publish_transcription():
            if not actions:
                return
            desc = f"Transcribed {len(mapped_phrases)} source-bound phrases across {res.get('total_chunks', 1)} chunks with Whisper {model_size}"
            plan = CanonicalEditPlan(
                expected_revision=cur_revision,
                actions=actions,
            )
            engine = CanonicalEditEngine()
            engine.apply_plan(project_manager, plan, description=desc)

        if not job.complete_with(publish_transcription, message=f"Transcribed {len(mapped_phrases)} source-bound phrases successfully."):
            job.metadata['phrases'] = phrases
            return
        transcribe_state["status"] = "completed"
        transcribe_state["progress"] = 100
        transcribe_state["message"] = f"Transcribed {len(mapped_phrases)} source-bound phrases successfully."
    except ProcessCleanupError:
        raise
    except PlanConflictError as pce:
        print("Transcription plan conflict:", pce)
        job.set_completed(message=f"Transcription completed, but revision conflict occurred: {str(pce)}")
        job.metadata["phrases"] = phrases
        job.metadata["conflict"] = "stale_revision"
        transcribe_state["status"] = "completed"
        transcribe_state["progress"] = 100
        transcribe_state["message"] = "Transcription completed with revision conflict."
    except Exception as e:
        print("Transcription background task failed:", e)
        job.set_failed(str(e))
        transcribe_state["status"] = "failed"
        transcribe_state["progress"] = 0
        transcribe_state["message"] = f"Transcription failed: {str(e)}"

@tracked_job_worker
def run_sequence_transcribe_background(job_id: str, model_size: str, language: str, clip_ids: list[str], source_scope: str = 'primary_video'):
    job = job_manager.get_job(job_id)
    if not job:
        return
    job.set_running('Initializing full-edit speech transcription...')
    transcribe_state.update(status='processing', progress=5, message='Transcribing the selected edit...')
    try:
        from editing_core.caption_sequence import generate_sequence_job
        generate_sequence_job(project_manager, job, shared_runtime(), run_smart_chunked_transcription,
                              caption_grouping_signature(), model_size=model_size, language=language, clip_ids=clip_ids, source_scope=source_scope)
        transcribe_state.update(status=job.status, progress=job.progress, message=job.message)
    except ProcessCleanupError:
        raise
    except Exception as exc:
        job.set_failed(str(exc))
        transcribe_state.update(status='failed', progress=0, message=str(exc))


@app.post("/api/transcribe")
async def start_transcription(payload: TranscribeRequestModel, background_tasks: BackgroundTasks):
    global transcribe_state
    state = project_manager.get_state()
    from editing_core.caption_transcription import transcription_target
    from editing_core.caption_editing import CaptionEditError
    try:
        source_scope = 'audio_voice' if payload.scope == 'voice' else 'primary_video'
        if payload.scope in ('sequence', 'voice'):
            from editing_core.caption_sequence import sequence_targets
            if payload.clip_id is not None:
                raise CaptionEditError('Full-edit generation uses occurrence IDs, not one implicit source.', code='caption_source_ambiguous')
            sequence_timeline, targets, _ = sequence_targets(state, payload.clip_ids, source_scope=source_scope)
            clip, asset = targets[0]
            selected_ids = payload.clip_ids if payload.scope == 'voice' else [i.item_id for i in sequence_timeline.track('video').items if i.enabled]
        else:
            if payload.clip_ids is not None:
                raise CaptionEditError('Use full-edit scope for multiple source occurrences.', code='caption_source_ambiguous')
            _, clip, asset = transcription_target(state, payload.clip_id)
    except CaptionEditError as exc:
        return JSONResponse(status_code=423 if exc.code == 'locked_target' else 400,
                            content={'code': exc.code, 'message': str(exc)})
    raw_path = asset.resolver_uri
    try:
        job = job_manager.create_job(
            job_type="transcribe",
            project_revision=state.get("revision"),
            source_file=raw_path,
            metadata={"model_size": payload.model_size, "language": payload.language, "clip_id": clip.item_id,
                      "scope": payload.scope, "clip_ids": selected_ids if payload.scope in ('sequence','voice') else None,
                      "source_scope":source_scope}
        )
    except RuntimeError as re:
        return JSONResponse(status_code=409, content={"status": "already_running", "message": str(re)})

    if payload.scope in ('sequence','voice'):
        background_tasks.add_task(run_sequence_transcribe_background, job.job_id, payload.model_size, payload.language, selected_ids, source_scope)
    else:
        background_tasks.add_task(run_transcribe_background, job.job_id, payload.model_size, payload.language, clip.item_id)
    return {"status": "started", "job_id": job.job_id, "job": job.to_dict(), "message": "Transcription started in background"}

@app.get("/api/transcribe/status")
async def get_transcribe_status(job_id: Optional[str] = None):
    latest_job = job_manager.get_job(job_id) if job_id else job_manager.get_latest_job("transcribe")
    if job_id and (not latest_job or latest_job.job_type != 'transcribe'):
        return JSONResponse(status_code=404, content={'message':'Transcription job not found'})
    if job_id:
        return latest_job.to_dict()
    if latest_job:
        job_dict = latest_job.to_dict()
        transcribe_state["status"] = "processing" if job_dict["status"] in ("queued", "running") else job_dict["status"]
        transcribe_state["progress"] = job_dict["progress"]
        transcribe_state["message"] = job_dict["message"]
    return transcribe_state

# ----------------- Pixabay Search & Download ----------------- #

@app.get("/api/pixabay/search")
def search_pixabay(query: str, type: str = "image", orientation: str = "vertical"):
    if type == "image":
        results = client.search_images(query, orientation=orientation, per_page=12)
    else:
        results = client.search_videos(query, per_page=12)
    return {"query": query, "type": type, "results": results}

class PixabayDownloadModel(BaseModel):
    overlay_id: str
    media_url: str
    media_type: str

@app.post("/api/pixabay/download")
def download_pixabay_asset(payload: PixabayDownloadModel):
    # FastAPI runs synchronous routes in its bounded thread pool, preserving
    # request ContextVars without blocking the event loop on provider I/O.
    state = project_manager.get_state()
    target_ov = next((ov for ov in state.get("overlays", []) if ov["id"] == payload.overlay_id), None)
    if not target_ov and state.get("canonical_timeline"):
        ct = state["canonical_timeline"]
        for track in ct.get("tracks", []):
            t_item = next((item for item in track.get("items", []) if item.get("item_id") == payload.overlay_id), None)
            if t_item:
                target_ov = t_item
                break
    if not target_ov:
        return JSONResponse(status_code=404, content={"status": "not_found", "message": f"Overlay {payload.overlay_id} not found"})

    safe_id = "".join(c for c in payload.overlay_id if c.isalnum() or c in ("-", "_")) or "ov"
    ext = "mp4" if payload.media_type == "video" else "jpg"
    filename = f"pixabay_{safe_id}_{int(time.time())}_{uuid.uuid4().hex[:12]}.{ext}"
    filepath = os.path.join("assets", filename)
    
    ok = client.download_media(payload.media_url, filepath)
    if ok and os.path.exists(filepath):
        action = CanonicalEditAction(
            action_type=CanonicalActionType.UPDATE_OVERLAY,
            target_ids=[payload.overlay_id],
            parameters={
                "file": filename,
                "type": payload.media_type,
            },
            origin=CanonicalPlanOrigin.USER,
        )
        plan = CanonicalEditPlan(
            expected_revision=int(state.get("revision", 1)),
            actions=[action],
        )
        engine = CanonicalEditEngine()
        engine.apply_plan(project_manager, plan, description=f"Swapped visual for {payload.overlay_id}")
        return {"status": "success", "filename": filename, "filepath": filepath}
    return JSONResponse(status_code=500, content={"status": "error", "message": "Failed to download media"})

class PixabayAddOverlayModel(BaseModel):
    name: str
    word: str
    start: float
    end: float
    media_url: str
    media_type: str

@app.post("/api/pixabay/add_overlay")
def add_pixabay_overlay(payload: PixabayAddOverlayModel):
    state = project_manager.get_state()
    start_sec = max(0.0, float(payload.start))
    end_sec = max(start_sec + 0.5, float(payload.end))

    new_id = f"ov_{int(time.time())}_{uuid.uuid4().hex}"
    ext = "mp4" if payload.media_type == "video" else "jpg"
    filename = f"pixabay_{new_id}.{ext}"
    filepath = os.path.join("assets", filename)
    
    ok = client.download_media(payload.media_url, filepath)
    if ok and os.path.exists(filepath):
        action = CanonicalEditAction(
            action_type=CanonicalActionType.ADD_BROLL,
            interval=CanonicalActionInterval(start_us=seconds_to_us(start_sec), end_us=seconds_to_us(end_sec)),
            parameters={
                "item_id": new_id,
                "name": payload.name or "Pixabay B-Roll",
                "word": payload.word or "Visual Cue",
                "file": filename,
                "type": payload.media_type,
                "motion": "ken_burns",
            },
            origin=CanonicalPlanOrigin.USER,
        )
        plan = CanonicalEditPlan(
            expected_revision=int(state.get("revision", 1)),
            actions=[action],
        )
        engine = CanonicalEditEngine()
        res = engine.apply_plan(project_manager, plan, description=f"Added B-Roll visual '{payload.name or 'Pixabay B-Roll'}' at {round(start_sec, 2)}s")
        updated_state = res["state"]
        new_ov = next((ov for ov in updated_state.get("overlays", []) if ov["id"] == new_id), None)
        if not new_ov:
            new_ov = {
                "id": new_id,
                "name": payload.name or "Pixabay B-Roll",
                "word": payload.word or "Visual Cue",
                "start": round(start_sec, 2),
                "end": round(end_sec, 2),
                "file": filename,
                "type": payload.media_type,
                "motion": "ken_burns",
            }
        return {"status": "success", "overlay": new_ov}
    return JSONResponse(status_code=500, content={"status": "error", "message": "Failed to download media"})

class DeleteOverlayModel(BaseModel):
    overlay_id: str

@app.post("/api/overlay/delete")
async def delete_overlay(payload: DeleteOverlayModel):
    state = project_manager.get_state()
    target_exists = any(ov.get("id") == payload.overlay_id for ov in state.get("overlays", []))
    if not target_exists and state.get("canonical_timeline"):
        ct = state["canonical_timeline"]
        for track in ct.get("tracks", []):
            if any(item.get("item_id") == payload.overlay_id for item in track.get("items", [])):
                target_exists = True
                break
    if not target_exists:
        return JSONResponse(status_code=404, content={"status": "not_found", "message": f"Overlay {payload.overlay_id} not found"})

    action = CanonicalEditAction(
        action_type=CanonicalActionType.REMOVE_ITEM,
        target_ids=[payload.overlay_id],
        origin=CanonicalPlanOrigin.USER,
    )
    plan = CanonicalEditPlan(
        expected_revision=int(state.get("revision", 1)),
        actions=[action],
    )
    try:
        engine = CanonicalEditEngine()
        engine.apply_plan(project_manager, plan, description=f"Deleted visual overlay {payload.overlay_id}")
        return {"status": "success"}
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})
 
# ----------------- B-Roll Intelligence & Local Library ----------------- #

@app.get("/api/broll/catalog")
async def get_broll_catalog():
    broll_service.pm = project_manager
    state = project_manager.get_state()
    duration = state.get("video", {}).get("duration", 109.33)
    catalog = broll_service.get_catalog(video_duration=duration)
    return {"status": "success", "count": len(catalog), "catalog": catalog}

class AutoMatchBRollModel(BaseModel):
    replace_existing: bool = True

@app.post("/api/broll/auto_match")
async def auto_match_broll(payload: AutoMatchBRollModel = AutoMatchBRollModel()):
    broll_service.pm = project_manager
    res = broll_service.auto_match_all(replace_existing=payload.replace_existing)
    return res

class AddLocalBRollModel(BaseModel):
    file_name: str
    start: float
    end: float
    name: str = ""
    motion: str = ""

@app.post("/api/broll/add_local")
async def add_local_broll(payload: AddLocalBRollModel):
    broll_service.pm = project_manager
    try:
        res = broll_service.add_local_clip(
            file_name=payload.file_name,
            start=payload.start,
            end=payload.end,
            name=payload.name,
            motion=payload.motion
        )
        return res
    except FileNotFoundError as fnf:
        return JSONResponse(status_code=404, content={"status": "error", "message": str(fnf)})
    except Exception as e:
        return JSONResponse(status_code=400, content={"status": "error", "message": str(e)})

# ----------------- Export Pipeline ----------------- #

@tracked_job_worker
def run_export_task(job_id: str, state_snapshot: dict):
    job = job_manager.get_job(job_id)
    if not job:
        return
    job.set_running("Initializing video compositor...")
    export_state["status"] = "processing"
    export_state["progress"] = 5
    export_state["message"] = "Initializing FFmpeg video compositor..."

    vid_src = state_snapshot.get("video", {}).get("source_file", "0830_final.mp4")
    base_name = os.path.splitext(os.path.basename(vid_src))[0]
    out_file = os.path.join("output_videos", f"{base_name}_{job.job_id[-6:]}_with_visuals.mp4")

    # Export preflight check
    preflight = preflight_export(state_snapshot, out_file)
    job.metadata['text_review'] = preflight.get('text_review')
    job.metadata['preflight_warnings'] = preflight.get('warnings', [])
    if not preflight["ok"]:
        err_str = "; ".join(preflight["errors"])
        job.set_failed(err_str)
        export_state["status"] = "failed"
        export_state["progress"] = 0
        export_state["message"] = f"Export preflight failed: {err_str}"
        return

    def on_progress(pct):
        int_pct = int(pct)
        job.update_progress(int_pct, f"Rendering frames: {pct:.1f}%")
        export_state["progress"] = int_pct
        export_state["message"] = f"Rendering frames: {pct:.1f}%"

    try:
        runtime=shared_runtime()
        snapshot=runtime.snapshot(state_snapshot)
        def obsolete():
            return job.is_cancelled() or project_manager.get_state().get('revision')!=state_snapshot.get('revision')
        task=runtime.submit_export(snapshot,out_file,
            backend=state_snapshot.get('render_config',{}).get('backend','auto'),
            cancel=obsolete,progress_callback=on_progress,
            telemetry_callback=lambda report:job.metadata.update(performance_live=report))
        job.metadata['performance']=task.result()

        if not os.path.exists(out_file) or os.path.getsize(out_file) == 0:
            raise RuntimeError(f"Render output file was not produced or is 0 bytes: {out_file}")

        # Mirror destination for backward compatibility
        try:
            os.makedirs("uploads", exist_ok=True)
            mirror_dst = os.path.join("uploads", os.path.basename(out_file))
            if os.path.abspath(out_file) != os.path.abspath(mirror_dst):
                shutil.copyfile(out_file, mirror_dst)
        except Exception as copy_err:
            print("Notice: Mirror copy to uploads skipped:", copy_err)

        if not job.set_completed(output_file=out_file, message="Export complete! Your video is ready to download."):
            return
        export_state["status"] = "completed"
        export_state["progress"] = 100
        export_state["output_file"] = out_file
        export_state["message"] = "Export complete! Your video is ready to download."
    except ProcessCleanupError:
        raise
    except Exception as e:
        print("Export task failed:", e)
        if hasattr(e,'neptune_metrics'):job.metadata['performance']=e.neptune_metrics
        job.set_failed(str(e))
        export_state["status"] = "failed"
        export_state["progress"] = 0
        export_state["message"] = f"Export failed: {str(e)}"
    finally:
        job_manager.cleanup_job(job.job_id)

@app.post("/api/export")
async def trigger_export(background_tasks: BackgroundTasks):
    global export_state
    state_snapshot = project_manager.get_state()
    vid_src = state_snapshot.get("video", {}).get("source_file", "0830_final.mp4")
    try:
        job = job_manager.create_job(
            job_type="export",
            project_revision=state_snapshot.get("revision"),
            source_file=vid_src
        )
    except RuntimeError as re:
        return JSONResponse(status_code=409, content={"status": "already_running", "message": str(re)})

    background_tasks.add_task(run_export_task, job.job_id, state_snapshot)
    return {"status": "started", "job_id": job.job_id, "job": job.to_dict()}


@tracked_job_worker
def run_caption_delivery_task(job_id, prepared, accepted_findings):
    from editing_core.caption_package import run_delivery
    run_delivery(project_manager,job_manager.get_job(job_id),shared_runtime(),prepared,accepted_findings=accepted_findings)


from editing_core.caption_package_api import create_caption_package_router
app.include_router(create_caption_package_router(project_manager,shared_runtime,job_manager,run_caption_delivery_task))

@app.get("/api/export/status")
async def get_export_status(job_id: Optional[str] = None):
    latest_job = job_manager.get_job(job_id) if job_id else job_manager.get_latest_job("export")
    if job_id and (not latest_job or latest_job.job_type != 'export'):
        return JSONResponse(status_code=404, content={'message':'Export job not found'})
    if job_id:
        return latest_job.to_dict()
    if latest_job:
        job_dict = latest_job.to_dict()
        export_state["status"] = "processing" if job_dict["status"] in ("queued", "running") else job_dict["status"]
        export_state["progress"] = job_dict["progress"]
        export_state["message"] = job_dict["message"]
        if job_dict.get("output_file"):
            export_state["output_file"] = job_dict["output_file"]
    return export_state

@app.get("/api/jobs")
async def list_jobs():
    return {"jobs": job_manager.list_jobs()}

@app.get("/api/jobs/{job_id}")
async def get_job_info(job_id: str):
    job = job_manager.get_job(job_id)
    if not job:
        return JSONResponse(status_code=404, content={"message": f"Job {job_id} not found"})
    return job.to_dict()

@app.post("/api/jobs/{job_id}/cancel")
async def cancel_job(job_id: str):
    job = job_manager.get_job(job_id)
    if job is None:
        return JSONResponse(status_code=404, content={'message':'Job not found'})
    ok = job_manager.cancel_job(job_id)
    return {"accepted": ok, "job": job.to_dict()}


@app.get('/api/jobs/{job_id}/output')
async def get_job_output(job_id: str):
    job = job_manager.get_job(job_id)
    if job is None:
        return JSONResponse(status_code=404, content={'message':'Job not found'})
    result = job.to_dict()
    if result['status'] != 'completed' or not result.get('output_file'):
        return JSONResponse(status_code=409, content={'message':'This job has no completed output'})
    path = os.path.abspath(result['output_file'])
    if not os.path.isfile(path):
        return JSONResponse(status_code=404, content={'message':'Completed output unavailable; receipt retained'})
    return FileResponse(path, media_type='video/mp4', filename=os.path.basename(path))

# ----------------- Video & Audio Streaming ----------------- #

@app.get("/video/base")
async def get_base_video():
    state = project_manager.get_state()
    raw_src = state.get("video", {}).get("source_file", "uploads/0830(1)_with_heading.mp4")
    src = resolve_video_path(raw_src)
    if os.path.exists(src):
        return FileResponse(src, media_type="video/mp4")
    return JSONResponse(status_code=404, content={"message": f"Video not found: {raw_src}"})

@app.get("/video/output")
async def get_output_video():
    global export_state
    if export_state.get("output_file") and os.path.exists(export_state["output_file"]):
        return FileResponse(export_state["output_file"], media_type="video/mp4")
    candidates = [
        "output_videos/0830_final_with_pixabay_visuals.mp4",
        "uploads/0830_final_with_pixabay_visuals.mp4",
        "0830_final_with_pixabay_visuals.mp4"
    ]
    for c in candidates:
        if os.path.exists(c):
            return FileResponse(c, media_type="video/mp4")
    return JSONResponse(status_code=404, content={"message": "Rendered video not found"})

# ----------------- AI Reel Editing Knowledge Base & Planner ----------------- #

from editing_knowledge_base.planner import DryRunPlanner

ai_planner = DryRunPlanner()

@app.get("/api/ai/knowledge")
async def get_ai_knowledge():
    """Returns knowledge base catalog: styles, rules count, and metadata."""
    try:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        kb_dir = os.path.join(base_dir, "editing_knowledge_base")
        with open(os.path.join(kb_dir, "metadata.json"), "r", encoding="utf-8") as f:
            metadata = json.load(f)
        with open(os.path.join(kb_dir, "styles.json"), "r", encoding="utf-8") as f:
            styles = json.load(f).get("styles", [])
        with open(os.path.join(kb_dir, "rules.json"), "r", encoding="utf-8") as f:
            rules = json.load(f).get("rules", [])

        return {
            "version": metadata.get("version", "1.0.0"),
            "metadata": metadata,
            "total_styles": len(styles),
            "total_rules": len(rules),
            "styles": [{"id": s["style_id"], "name": s["name"], "tempo": s["pacing_tempo"]} for s in styles],
            "rules": [
                {
                    "id": r["rule_id"],
                    "name": r["name"],
                    "category": r["category"],
                    "provenance": r["provenance"],
                    "renderer_status": r["renderer_status"]
                }
                for r in rules
            ]
        }
    except Exception as e:
        return JSONResponse(status_code=500, content={"message": f"Failed to load knowledge base: {str(e)}"})

@app.post("/api/ai/plan")
async def generate_editing_plan(req: dict = None):
    """
    Dry-Run Planner Endpoint:
    Generates a structured, explainable edit plan with decision audit logs
    WITHOUT mutating the video or rendering.
    """
    req = req or {}
    intensity = req.get("intensity", "balanced")
    if intensity not in ("clean", "balanced", "high_retention"):
        intensity = "balanced"
    style_override = req.get("style_override")

    state = project_manager.get_state()
    raw_src = state.get("video", {}).get("source_file", "")

    # 1. Obtain transcript words (from request, or active project subtitles, or source-bound transcript)
    transcript_words = req.get("transcript")
    if not transcript_words:
        # Check active project subtitles
        words = []
        for sub in state.get("subtitles", []):
            words.extend(sub.get("words", []))
        if words:
            transcript_words = words

    if not transcript_words and raw_src:
        base_name = os.path.splitext(os.path.basename(raw_src))[0]
        source_candidates = [
            f"{base_name}_transcription.json",
            f"{base_name}_transcript.json",
            os.path.join("uploads", f"{base_name}_transcription.json"),
            os.path.join("data", "transcripts", f"{base_name}_transcription.json")
        ]
        for sc in source_candidates:
            if os.path.exists(sc):
                try:
                    with open(sc, "r", encoding="utf-8") as f:
                        data = json.load(f)
                        cand_words = data.get("words", []) if isinstance(data, dict) else data
                        if cand_words:
                            transcript_words = cand_words
                            break
                except Exception:
                    pass

    if not transcript_words:
        return JSONResponse(
            status_code=400,
            content={"message": "No transcript available for the active source video. Run transcription first."}
        )

    video_meta = {"duration": state.get("video", {}).get("duration", 60.0)}

    try:
        plan = ai_planner.generate_plan(
            transcript_words,
            intensity=intensity,
            video_metadata=video_meta,
            style_override=style_override
        )
        return plan
    except ValueError as val_err:
        return JSONResponse(status_code=400, content={"message": str(val_err)})

@app.post("/api/ai/apply_plan")
async def apply_editing_plan(req: dict):
    """
    Converts an approved Edit Plan into the active project state.
    Creates an undo history snapshot so the user can easily revert.
    """
    plan = req.get("plan")
    if not plan or not plan.get("projected_state_diff"):
        return JSONResponse(status_code=400, content={"message": "Invalid edit plan provided."})

    diff = plan["projected_state_diff"]
    global_settings = plan.get("global_track_settings", {})
    state = project_manager.get_state()
    actions = []
    settings = {}
    if global_settings.get("caption_style"):
        settings["global_subtitle_style"] = global_settings["caption_style"]
        for caption in state.get("subtitles", []):
            actions.append({"action_type": "UPDATE_CAPTION_STYLE", "target_ids": [str(caption.get("id"))],
                            "parameters": {"style": global_settings["caption_style"]}, "origin": "model_assisted",
                            "reason": "Approved legacy AI plan caption style"})
    if global_settings.get("heading_banner"):
        settings["heading"] = global_settings["heading_banner"]
    if settings:
        actions.append({"action_type": "UPDATE_PROJECT_SETTINGS", "parameters": settings,
                        "origin": "model_assisted", "reason": "Approved legacy AI plan settings"})

    existing_overlay_ids = {str(item.get("id")) for item in state.get("overlays", [])}
    if "overlays" in diff:
        desired_overlay_ids = {str(item.get("id")) for item in diff.get("overlays", []) if item.get("id")}
        for removed_id in sorted(existing_overlay_ids - desired_overlay_ids):
            actions.append({"action_type": "REMOVE_ITEM", "target_ids": [removed_id],
                            "origin": "model_assisted", "reason": "Approved legacy AI plan removed this overlay"})
    for overlay in diff.get("overlays", []):
        start_us = seconds_to_us(overlay.get("start", 0))
        end_us = seconds_to_us(overlay.get("end", 0))
        if end_us <= start_us:
            continue
        overlay_id = str(overlay.get("id", ""))
        params = {key: copy.deepcopy(value) for key, value in overlay.items() if key not in ("id", "start", "end")}
        if overlay_id in existing_overlay_ids:
            actions.append({"action_type": "UPDATE_OVERLAY", "target_ids": [overlay_id],
                            "interval": {"start_us": start_us, "end_us": end_us}, "parameters": params,
                            "origin": "model_assisted", "reason": "Approved legacy AI plan overlay update"})
        else:
            params["item_id"] = overlay_id or f"ov_{uuid.uuid4().hex[:10]}"
            actions.append({"action_type": "ADD_BROLL", "interval": {"start_us": start_us, "end_us": end_us},
                            "parameters": params, "origin": "model_assisted",
                            "reason": "Approved legacy AI plan B-roll"})

    if not actions:
        return JSONResponse(status_code=400, content={"message": "The edit plan contains no supported timeline actions."})
    try:
        canonical_plan = CanonicalEditPlan(expected_revision=int(state.get("revision", 1)), actions=actions,
                                           origin="model_assisted")
        result = CanonicalEditEngine().apply_plan(project_manager, canonical_plan, "Apply approved AI edit plan")
        return {"status": "success", "message": "Edit plan applied through the canonical timeline engine.",
                "revision": result["revision"], "report": result["report"]}
    except PlanConflictError as exc:
        return JSONResponse(status_code=409, content={"status": "conflict", "message": str(exc), **exc.details})
    except PlanApplyError as exc:
        return JSONResponse(status_code=400, content={"status": "error", "message": str(exc), "details": exc.details})

# ----------------- Autonomous AI Reel Pipeline ----------------- #

from ai_auto_pipeline import AIAutoPipeline

ai_pipeline = AIAutoPipeline()
auto_edit_state = {
    "status": "idle",
    "progress": 0,
    "message": "Ready to auto-edit",
    "result": None
}

def run_auto_edit_background(intensity, style_override):
    global auto_edit_state
    try:
        def update_progress(pct, msg):
            auto_edit_state["progress"] = pct
            auto_edit_state["message"] = msg

        result = ai_pipeline.run_pipeline(
            intensity=intensity,
            style_override=style_override,
            progress_callback=update_progress
        )
        auto_edit_state["status"] = "completed"
        auto_edit_state["progress"] = 100
        auto_edit_state["message"] = "Auto-edit completed successfully!"
        auto_edit_state["result"] = result
    except Exception as e:
        print("Auto-edit background error:", e)
        auto_edit_state["status"] = "failed"
        auto_edit_state["progress"] = 0
        auto_edit_state["message"] = f"Auto-edit failed: {str(e)}"

@app.post("/api/ai/auto_edit")
async def trigger_auto_edit(background_tasks: BackgroundTasks, req: dict = None):
    global auto_edit_state
    if auto_edit_state["status"] == "processing":
        return JSONResponse(status_code=409, content={"status": "already_running", "message": "An auto-edit is already in progress."})

    req = req or {}
    intensity = req.get("intensity", "balanced")
    style_override = req.get("style_override")

    auto_edit_state["status"] = "processing"
    auto_edit_state["progress"] = 5
    auto_edit_state["message"] = "Starting autonomous AI editing pipeline..."
    auto_edit_state["result"] = None

    background_tasks.add_task(run_auto_edit_background, intensity, style_override)
    return {"status": "started", "message": "Autonomous AI editing pipeline started."}

@app.get("/api/ai/auto_edit/status")
async def get_auto_edit_status():
    return auto_edit_state

@app.get("/api/system/hardware")
async def get_system_hardware():
    return hw_encoder.get_status_report()

@app.get("/api/system/backends")
async def get_render_backends():
    return render_backend.get_backend_diagnostics()

@app.get("/api/color-grading/presets")
async def get_color_grading_presets():
    try:
        from editing_knowledge_base.color_grading.color_engine import get_color_engine
        engine = get_color_engine()
        profiles = []
        for k, v in engine.profiles.items():
            profiles.append({
                "id": k,
                "name": v.get("name", k),
                "category": v.get("category", "General"),
                "rule_id": v.get("rule_id", ""),
                "description": v.get("description", ""),
                "contrast": v.get("tone_curve", {}).get("contrast", 1.0),
                "saturation": v.get("saturation_scale", 1.0),
                "input_black": v.get("tone_curve", {}).get("input_black", 0.0),
                "input_white": v.get("tone_curve", {}).get("input_white", 1.0),
                "vibrance": v.get("vibrance_boost", 0.0),
                "skin_protection": v.get("protect_skin_tones", True),
                "tone_curve": v.get("tone_curve", {})
            })
        return {"status": "ok", "presets": profiles}
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

@app.get("/api/color-grading/probe")
async def probe_media_color(video_path: Optional[str] = None, user_override: Optional[str] = None):
    try:
        from media_probe import probe_video_color_profile
        vpath = video_path
        if not vpath:
            raw_src = project_manager.get_state().get("video", {}).get("source_file", "")
            vpath = resolve_video_path(raw_src)
        if not vpath or not os.path.exists(vpath):
            return JSONResponse(status_code=404, content={"status": "error", "message": f"Media file not found: {vpath}"})

        profile = probe_video_color_profile(vpath, user_override=user_override)
        return {"status": "ok", "source_profile": profile.to_dict()}
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

class AutoAnalyzeRequest(BaseModel):
    video_path: Optional[str] = None
    timestamp: Optional[float] = 1.0
    strength: Optional[float] = 1.0
    user_override: Optional[str] = None

@app.post("/api/color-grading/auto-analyze")
async def auto_analyze_color(payload: Optional[AutoAnalyzeRequest] = None):
    try:
        import cv2
        from media_probe import probe_video_color_profile
        from editing_knowledge_base.color_grading.color_engine import AutoColorAnalyzer

        vpath = payload.video_path if payload and payload.video_path else None
        if not vpath:
            raw_src = project_manager.get_state().get("video", {}).get("source_file", "")
            vpath = resolve_video_path(raw_src)

        if not vpath or not os.path.exists(vpath):
            return JSONResponse(status_code=404, content={"status": "error", "message": f"Media file not found: {vpath}"})

        override = payload.user_override if payload else None
        source_prof = probe_video_color_profile(vpath, user_override=override)

        cap = cv2.VideoCapture(vpath)
        if not cap.isOpened():
            return JSONResponse(status_code=500, content={"status": "error", "message": f"Could not open video file: {vpath}"})

        ts = payload.timestamp if payload and payload.timestamp is not None else 1.0
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        target_frame = max(0, int(ts * fps))
        cap.set(cv2.CAP_PROP_POS_FRAMES, target_frame)
        ret, frame = cap.read()
        cap.release()

        if not ret or frame is None:
            return JSONResponse(status_code=500, content={"status": "error", "message": "Failed to read frame from video."})

        analyzer = AutoColorAnalyzer()
        strength = payload.strength if payload and payload.strength is not None else 1.0
        tech = analyzer.analyze_frame(frame, source_profile=source_prof, strength=strength)

        return {
            "status": "ok",
            "source_profile": source_prof.to_dict(),
            "technical_correction": tech.to_dict()
        }
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

@app.get("/api/audio/tracks")
async def get_audio_tracks():
    tracks = []
    music_dir = "background music"
    if os.path.exists(music_dir):
        for fname in os.listdir(music_dir):
            if fname.lower().endswith((".mp3", ".wav", ".m4a", ".aac", ".ogg")):
                fpath = os.path.join(music_dir, fname)
                size_bytes = os.path.getsize(fpath)
                tracks.append({
                    "filename": fname,
                    "filepath": fpath.replace("\\", "/"),
                    "size_bytes": size_bytes,
                    "name": os.path.splitext(fname)[0].replace("_", " ").title()
                })
    return {"status": "ok", "tracks": tracks}

from template_studio import router as template_studio_router
from editing_knowledge_base.color_grading.curated_api import create_curated_color_router
from selects_engine.api import create_selects_router
app.include_router(create_curated_color_router(project_manager, resolve_video_path))
app.include_router(template_studio_router)
app.include_router(create_selects_router(project_manager, resolve_video_path))

if __name__ == "__main__":
    import uvicorn
    print("Starting AI Video B-Roll & Subtitle Studio on http://127.0.0.1:8000 ...")
    uvicorn.run(app, host="127.0.0.1", port=8000)
