"""Local recipe gallery and bounded batch renderer; independent of editor state."""
from __future__ import annotations
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional
import copy
import json
import math
import os
import shutil
import subprocess
import threading
import uuid
from fastapi import APIRouter, HTTPException, UploadFile, File
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from job_manager import atomic_job_json,TERMINAL_STATUSES
from owned_process import run as owned_run,process_scope,ProcessCleanupError

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data' / 'template_studio'
router = APIRouter(prefix='/api/template-studio')
lock = threading.RLock()
pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='template-render')
jobs = {}
futures = {}
cancels = {}
worker_active = set()

DEFAULTS = [
    dict(id='cinematic', name='Quiet cinema', category='Travel', description='Longer shots, warm color, restrained fades. Original audio retained.', recipe=dict(segments=[dict(start=0, duration=5), dict(start=7, duration=5), dict(start=14, duration=5)], contrast=1.06, saturation=0.88, brightness=0.01, fade=0.3)),
    dict(id='energetic', name='Quick cuts', category='Lifestyle', description='Six short cuts with vivid color. Original audio retained.', recipe=dict(segments=[dict(start=i*3, duration=1.5) for i in range(6)], contrast=1.1, saturation=1.18, brightness=0, fade=0)),
    dict(id='clean', name='Clean portrait', category='Talking head', description='A continuous opening, neutral color and gentle fades. Original audio retained.', recipe=dict(segments=[dict(start=0, duration=30)], contrast=1.02, saturation=1, brightness=0, fade=0.15)),
]

def folders():
    for name in ('media', 'outputs', 'jobs', 'references', 'profiles'):
        (DATA / name).mkdir(parents=True, exist_ok=True)

def atomic_json(path, value):
    atomic_job_json(path,value)

def validate_recipe(recipe):
    segments = recipe.get('segments', [])
    if not 1 <= len(segments) <= 30:
        raise ValueError('Use 1–30 shot segments.')
    for segment in segments:
        for key in ('start', 'duration'):
            v = segment.get(key)
            if not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ValueError('Shot times must be finite numbers.')
        if segment['start'] < 0 or not 0.1 <= segment['duration'] <= 120:
            raise ValueError('Invalid shot start or duration.')
    for key, default, low, high in [('contrast', 1, .5, 2), ('saturation', 1, 0, 2), ('brightness', 0, -.2, .2), ('fade', 0, 0, 1)]:
        value = recipe.get(key, default)
        if not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
            raise ValueError('Invalid ' + key)
    return recipe

def catalog():
    result = copy.deepcopy(DEFAULTS)
    for item in result:
        if (ROOT / 'static' / 'template-previews' / (item['id'] + '.mp4')).exists():
            item['preview_url'] = '/static/template-previews/' + item['id'] + '.mp4'
    custom = DATA / 'custom_templates.json'
    if custom.exists():
        for item in json.loads(custom.read_text(encoding='utf-8')).get('templates', []):
            validate_recipe(item['recipe'])
            if not item.get('id') or any(t['id'] == item['id'] for t in result):
                raise ValueError('Template IDs must be unique.')
            result.append(item)
    return result

def template_by_id(template_id):
    for template in catalog():
        if template['id'] == template_id:
            return template
    raise HTTPException(404, 'Template not found')

def media_record(media_id):
    if len(media_id) != 32 or any(c not in '0123456789abcdef' for c in media_id):
        raise HTTPException(404, 'Media not found')
    path = DATA / 'media' / (media_id + '.json')
    if not path.exists():
        raise HTTPException(404, 'Media not found')
    return json.loads(path.read_text(encoding='utf-8'))

def ffmpeg():
    executable = shutil.which('ffmpeg')
    if executable:
        return executable
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()

def probe(path):
    import cv2
    cap = cv2.VideoCapture(str(path))
    try:
        fps = cap.get(cv2.CAP_PROP_FPS)
        count = cap.get(cv2.CAP_PROP_FRAME_COUNT)
        if not cap.isOpened() or not math.isfinite(fps) or fps <= 0 or count <= 0:
            raise ValueError('Could not read a playable video with valid timing.')
        return dict(duration=count/fps, width=int(cap.get(3)), height=int(cap.get(4)), fps=fps)
    finally:
        cap.release()

def resolved_segments(recipe, duration):
    # Scale reference timing to short sources; preserve pacing ratios, never read past EOF.
    span = max(s['start'] + s['duration'] for s in recipe['segments'])
    scale = min(1, duration/span)
    return [(s['start']*scale, s['duration']*scale) for s in recipe['segments']]

def render(source, output, recipe, preview=False, cancel=None):
    validate_recipe(recipe)
    metadata = probe(source)
    segments = resolved_segments(recipe, metadata['duration'])
    if preview:
        segments = segments[:3]
    size = (360, 640) if preview else (1080, 1920)
    scratch = output.parent / (output.stem + '_parts')
    scratch.mkdir(parents=True, exist_ok=True)
    parts = []
    try:
        for index, (start, duration) in enumerate(segments):
            if cancel and cancel():raise RuntimeError('Template cancellation requested')
            if preview:
                duration = min(duration, 3)
            part = scratch / f'{index}.mp4'
            vf = f'scale={size[0]}:{size[1]}:force_original_aspect_ratio=increase,crop={size[0]}:{size[1]},setsar=1,fps=30,eq=contrast={recipe.get("contrast",1)}:saturation={recipe.get("saturation",1)}:brightness={recipe.get("brightness",0)}'
            fade = min(recipe.get('fade', 0), duration/3)
            if fade:
                vf += f',fade=t=in:d={fade},fade=t=out:st={duration-fade}:d={fade}'
            command = [ffmpeg(), '-nostdin', '-y', '-v', 'error', '-ss', str(start), '-i', str(source), '-t', str(duration), '-map', '0:v:0', '-map', '0:a:0?', '-vf', vf, '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23', '-threads', '2', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-ar', '48000', '-ac', '2', str(part)]
            owned_run(command, check=True, capture_output=True, timeout=600)
            parts.append(part)
        listing = scratch / 'concat.txt'
        listing.write_text('\n'.join(f"file '{p.name}'" for p in parts), encoding='utf-8')
        if cancel and cancel():raise RuntimeError('Template cancellation requested')
        owned_run([ffmpeg(), '-nostdin', '-y', '-v', 'error', '-f', 'concat', '-safe', '1', '-i', str(listing), '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23', '-threads', '2', '-r', '30', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-movflags', '+faststart', str(output)], check=True, capture_output=True, timeout=600)
        probe(output)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

def update_job(job_id, **values):
    with lock:
        if jobs[job_id]['status'] in TERMINAL_STATUSES:return
        candidate=copy.deepcopy(jobs[job_id]);candidate.update(values)
        atomic_json(DATA / 'jobs' / (job_id + '.json'),candidate)
        jobs[job_id]=candidate

def run_job(job_id, source, recipe):
    cancel=cancels.setdefault(job_id,threading.Event());output=DATA/'outputs'/(job_id+'.mp4')
    staged=output.with_name('.'+job_id+'.staged.mp4');cleanup_confirmed=True
    try:
        with lock:
            if jobs[job_id]['status'] in TERMINAL_STATUSES:return
            worker_active.add(job_id)
            if cancel.is_set():raise RuntimeError('Template cancellation requested before admission')
        update_job(job_id, status='rendering')
        with process_scope(cancel.is_set):render(source, staged, recipe, jobs[job_id]['preview'],cancel=cancel.is_set)
        with lock:
            if cancel.is_set():raise RuntimeError('Template cancellation requested before publication')
            os.replace(staged,output)
            update_job(job_id, status='completed', output_url=f'/api/template-studio/outputs/{job_id}')
    except Exception as error:
        cleanup_confirmed=not isinstance(error,ProcessCleanupError)
        detail = str(error)
        if isinstance(error, subprocess.CalledProcessError):
            detail = error.stderr.decode(errors='replace')[-1200:]
        if isinstance(error,OSError) and output.exists():cleanup_confirmed=False
        try:update_job(job_id,status='recovery_required' if not cleanup_confirmed else 'cancelled' if cancel.is_set() else 'failed',error=detail)
        except OSError:
            cleanup_confirmed=False
            with lock:jobs[job_id].update(status='recovery_required',error='Job record storage failed; outcome requires reconciliation')
    finally:
        if cleanup_confirmed:
            staged.unlink(missing_ok=True)
            with lock:worker_active.discard(job_id)

@router.get('/templates')
def list_templates():
    return catalog()

@router.get('/instructions')
def instructions():
    return FileResponse(ROOT / 'TEMPLATE_AUTHORING.md', media_type='text/plain')

@router.post('/media')
def upload_media(file: UploadFile = File(...)):
    folders()
    suffix = Path(file.filename or '').suffix.lower()
    if suffix not in ('.mp4', '.mov', '.webm', '.mkv', '.avi', '.m4v'):
        raise HTTPException(400, 'Choose a video file: MP4, MOV, WEBM, MKV, AVI or M4V.')
    media_id = uuid.uuid4().hex
    destination = DATA / 'media' / (media_id + suffix)
    try:
        total = 0
        with destination.open('xb') as stream:
            while chunk := file.file.read(1024*1024):
                total += len(chunk)
                if total > 2*1024**3:
                    raise ValueError('Maximum file size is 2 GB.')
                stream.write(chunk)
        metadata = probe(destination)
        record = dict(id=media_id, name=Path((file.filename or '').replace('\\', '/')).name, filename=destination.name, **metadata)
        atomic_json(DATA / 'media' / (media_id + '.json'), record)
        return record
    except Exception as error:
        destination.unlink(missing_ok=True)
        raise HTTPException(400, str(error)) from error
    finally:
        file.file.close()

class BatchRequest(BaseModel):
    template_id: str
    media_ids: list[str] = Field(min_length=1, max_length=20)
    preview: bool = False

@router.post('/batches')
def create_batch(request: BatchRequest):
    folders()
    template = template_by_id(request.template_id)
    records = [media_record(media_id) for media_id in request.media_ids]
    with lock:
        if sum(j['status'] in ('queued', 'rendering','cancel_requested','recovery_required') or j['id'] in worker_active for j in jobs.values()) + len(records) > 40:
            raise HTTPException(429, 'Render queue is full. Wait for current jobs to finish.')
        result = []
        for record in records:
            job_id = uuid.uuid4().hex
            jobs[job_id] = dict(id=job_id, media_name=record['name'], template_name=template['name'], preview=request.preview, status='queued')
            cancels[job_id]=threading.Event()
            update_job(job_id)
            result.append(copy.deepcopy(jobs[job_id]))
            try:futures[job_id]=pool.submit(run_job, job_id, DATA / 'media' / record['filename'], copy.deepcopy(template['recipe']))
            except Exception as exc:update_job(job_id,status='failed',error='Worker enqueue failed: '+str(exc));raise HTTPException(503,'Template worker could not be queued')
        return result

@router.get('/jobs')
def list_jobs():
    folders()
    with lock:
        result = {j['id']: copy.deepcopy(j) for j in jobs.values()}
        for path in (DATA / 'jobs').glob('*.json'):
            item = json.loads(path.read_text(encoding='utf-8'))
            if item['id'] not in result:
                if item['status'] in ('queued', 'rendering','cancel_requested','recovery_required'):
                    item.update(status='interrupted', error='Server restarted. Submit this video again.')
                    atomic_json(path,item)
                result[item['id']] = item
        return list(result.values())[-100:][::-1]

@router.post('/jobs/{job_id}/cancel')
def cancel_job(job_id: str):
    with lock:
        if job_id not in jobs:
            item=next((item for item in list_jobs() if item['id']==job_id),None)
            if item is None:raise HTTPException(404,'Unknown template job')
            return item
        job=jobs[job_id]
        if job['status'] in TERMINAL_STATUSES or job['status']=='recovery_required':return copy.deepcopy(job)
        cancels[job_id].set();update_job(job_id,status='cancel_requested',message='Cancellation requested; waiting for owned worker cleanup')
        future=futures.get(job_id)
        if future is not None and future.cancel():update_job(job_id,status='cancelled',message='Cancelled before worker admission')
        return copy.deepcopy(jobs[job_id])

@router.get('/outputs/{job_id}')
def get_output(job_id: str):
    if len(job_id) != 32 or any(c not in '0123456789abcdef' for c in job_id):
        raise HTTPException(404)
    output = DATA / 'outputs' / (job_id + '.mp4')
    if not output.exists():
        raise HTTPException(404)
    return FileResponse(output, media_type='video/mp4', filename=output.name)

class ReferenceRequest(BaseModel):
    media_id: str
    name: str = Field(min_length=1, max_length=100)
    notes: str = Field(default='', max_length=4000)

@router.post('/references')
def create_reference(request: ReferenceRequest):
    record = media_record(request.media_id)
    reference_id = uuid.uuid4().hex
    brief = dict(id=reference_id, name=request.name, notes=request.notes, reference_video=str(DATA / 'media' / record['filename']), status='awaiting_analysis')
    atomic_json(DATA / 'references' / (reference_id + '.json'), brief)
    prompt = f'Read TEMPLATE_AUTHORING.md in this project. Analyze reference brief data/template_studio/references/{reference_id}.json and its local video. Create a reusable template named {request.name!r}, adapted to my own footage, following the evidence, recipe, preview and verification requirements. Implement supported effects; report unsupported ones honestly. Do not use fixed demo text or copy reference media into my output. Validate and register the template in data/template_studio/custom_templates.json, then test a preview and a two-video batch. My optional direction: {request.notes}'
    return dict(**brief, prompt=prompt)


@router.post('/references/import')
def import_reference_video(file: UploadFile = File(...)):
    """Directly ingest a reference reel, probe its visual metadata, and register it."""
    folders()
    suffix = Path(file.filename or '').suffix.lower()
    if suffix not in ('.mp4', '.mov', '.webm', '.mkv', '.avi', '.m4v'):
        raise HTTPException(400, 'Choose a valid video file: MP4, MOV, WEBM, MKV, AVI, or M4V.')
    ref_id = f"ref_{uuid.uuid4().hex[:12]}"
    destination = DATA / 'references' / (ref_id + suffix)
    try:
        total = 0
        with destination.open('xb') as stream:
            while chunk := file.file.read(1024 * 1024):
                total += len(chunk)
                if total > 1024**3: # 1 GB upload limit
                    raise ValueError('Reference file size exceeds 1 GB limit.')
                stream.write(chunk)
        metadata = probe(destination)
        record = {
            'id': ref_id,
            'name': Path((file.filename or '').replace('\\', '/')).name,
            'filename': destination.name,
            'duration': metadata['duration'],
            'width': metadata['width'],
            'height': metadata['height'],
            'fps': metadata['fps'],
            'status': 'metadata_available',
            'created_at': os.path.getmtime(destination)
        }
        atomic_json(DATA / 'references' / (ref_id + '.json'), record)
        return record
    except Exception as error:
        destination.unlink(missing_ok=True)
        raise HTTPException(400, str(error)) from error
    finally:
        file.file.close()


@router.get('/references')
def list_references():
    """Lists registered reference videos and their probed metadata."""
    folders()
    result = []
    for path in (DATA / 'references').glob('*.json'):
        try:
            result.append(json.loads(path.read_text(encoding='utf-8')))
        except Exception:
            continue
    return sorted(result, key=lambda r: r.get('created_at', 0), reverse=True)


class ProfileCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    reference_media_id: Optional[str] = None
    observed_characteristics: dict = Field(default_factory=dict)
    inferred_characteristics: dict = Field(default_factory=dict)
    user_specified_settings: dict = Field(default_factory=dict)
    required_capabilities: list[str] = Field(default_factory=list)


# Supported capabilities in Neptune Edit Studio current engine
CURRENT_ENGINE_CAPABILITIES = {
    'contrast_eq', 'saturation_eq', 'brightness_eq', 'fade_to_black',
    'scale_crop_9_16', 'ordered_shot_extraction', 'subtitles_render',
    'broll_overlay', 'punch_in'
}


@router.post('/profiles')
def save_template_profile(req: ProfileCreateRequest):
    """Creates or updates a TemplateProfile in the template library without mutating project state."""
    folders()
    profile_id = f"prof_{uuid.uuid4().hex[:12]}"
    
    # Check if reference video actually exists if specified
    if req.reference_media_id:
        ref_path = DATA / 'references' / (req.reference_media_id + '.json')
        if not ref_path.exists():
            raise HTTPException(404, f"Reference reel {req.reference_media_id} not found.")

    profile = {
        'id': profile_id,
        'name': req.name,
        'reference_media_id': req.reference_media_id,
        'observed_characteristics': req.observed_characteristics,
        'inferred_characteristics': req.inferred_characteristics,
        'user_specified_settings': req.user_specified_settings,
        'required_capabilities': req.required_capabilities,
        'analysis_status': 'profile_configured',
        'compatibility_warnings': [
            f"Capability '{c}' not yet supported in preview/export renderer"
            for c in req.required_capabilities
            if c not in CURRENT_ENGINE_CAPABILITIES
        ],
        'application_notice': 'Profile saved for review. Adaptive timeline application awaits Codex editing engine.',
        'created_at': os.path.getmtime(DATA / 'profiles') if (DATA / 'profiles').exists() else 0
    }
    atomic_json(DATA / 'profiles' / (profile_id + '.json'), profile)
    return profile


@router.get('/profiles')
def list_template_profiles():
    """Lists saved template profiles."""
    folders()
    result = []
    for path in (DATA / 'profiles').glob('*.json'):
        try:
            result.append(json.loads(path.read_text(encoding='utf-8')))
        except Exception:
            continue
    return result


@router.get('/profiles/{profile_id}')
def get_template_profile(profile_id: str):
    """Retrieves a specific profile with compatibility checks."""
    folders()
    if not profile_id.replace('_', '').isalnum():
        raise HTTPException(400, "Invalid profile ID.")
    path = DATA / 'profiles' / (profile_id + '.json')
    if not path.exists():
        raise HTTPException(404, "Template profile not found.")
    return json.loads(path.read_text(encoding='utf-8'))
