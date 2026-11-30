"""Reviewed sidecar delivery using normal snapshots/jobs, never a project edit."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import uuid
import zipfile
from pathlib import Path

from .adapters import legacy_state_to_timeline,timeline_to_legacy_state
from .caption_delivery import caption_delivery_manifest,caption_sidecar,selected_caption_track
from .caption_quality import PROFILES
from .provenance import object_sha256,content_sha256


class DeliveryConflict(ValueError):
    pass


def clean_render_state(state):
    """Mute captions only in a private rendition; preserve items/duration/Type."""
    copied=copy.deepcopy(state);timeline=legacy_state_to_timeline(copied)
    for track in timeline.tracks:
        if track.kind=='caption':track.muted=True
    return timeline_to_legacy_state(timeline,copied)


def prepare_delivery(state,runtime,*,track_id=None,profile='social_review'):
    if profile not in PROFILES:raise ValueError('Unknown caption reading profile')
    original=runtime.snapshot(state)
    track=selected_caption_track(original['timeline'],track_id)
    manifest=caption_delivery_manifest(state,track_id=track.track_id,profile=profile,resolve=runtime.resolve)
    texts={fmt:caption_sidecar(state,fmt,track_id=track.track_id) for fmt in ('srt','vtt')}
    # Assess the actual delivered plain text, not escaped entity lengths or
    # only the longer canonical phrase behind a composite presentation split.
    from .caption_presentation import needs_presentation,quantized_cues
    items=[i for i in track.items if i.enabled]
    if needs_presentation(items):
        rows=[(start*1000,end*1000,cue.display.text) for cue,start,end in quantized_cues(
            original['timeline'],lambda us:(us+500)//1000,clock_name='millisecond event',track_id=track.track_id)]
    else:rows=[(((i.timeline_start_us+500)//1000)*1000,((i.timeline_end_us+500)//1000)*1000,i.text) for i in items]
    findings=copy.deepcopy(manifest['delivery_findings']);policy=PROFILES[profile]
    for n,(start,end,text) in enumerate(rows,1):
        lines=text.splitlines();duration=end-start
        if duration>policy['max_us']:
            findings.append({'code':'sidecar_segment_long','severity':'warning','cue':n,'actual_us':duration,'required_max_us':policy['max_us'],'message':'A delivered event exceeds this reading profile duration.'})
        cps=len(text.replace('\n','').replace('\r',''))*1000000/max(1,duration)
        if cps>policy['cps']:
            findings.append({'code':'sidecar_reading_speed','severity':'warning','cue':n,'actual_cps':round(cps,3),'required_max_cps':policy['cps'],'message':'A delivered event exceeds this profile reading speed; repeated phrase fragments still require target-player review.'})
        if len(lines)>policy['lines'] or policy['line_chars'] and any(len(line)>policy['line_chars'] for line in lines):
            findings.append({'code':'sidecar_line_limit','severity':'warning','cue':n,'message':'A delivered event exceeds this profile explicit line/count limits; player soft wraps need separate review.'})
    manifest['delivery_findings']=findings
    public={'version':'neptune-caption-package-plan-v1','project_revision':state['revision'],'track_id':track.track_id,
        'reading_profile':profile,'mode':'video_without_caption_burn_in','findings':findings,
        'declared_language_tags':manifest['declared_language_tags'],'sidecar_files':manifest['files'],
        'files':['video-without-captions.mp4','neptune-captions.srt','neptune-captions.vtt','manifest.json'],
        'note':'Use this video with one sidecar track. Creative Type/brand headings remain. Reviewed exceptions do not establish profile compliance.'}
    proof={'public':public,'state_sha256':object_sha256(state),'media_sha256':object_sha256(original['media'])}
    public['review_sha256']=object_sha256(proof)
    if not runtime.valid_media(original):raise DeliveryConflict('Source media changed during delivery review')
    return {'review':public,'snapshot':original,'manifest':manifest,'texts':texts,'state_sha256':proof['state_sha256']}


def assert_current(prepared,manager,runtime,cancel=None):
    if cancel and cancel():raise DeliveryConflict('Caption package cancelled')
    current=manager.get_state()
    if current.get('revision')!=prepared['snapshot']['revision'] or object_sha256(current)!=prepared['state_sha256']:
        raise DeliveryConflict('Project changed after caption delivery review')
    if not runtime.valid_media(prepared['snapshot']):raise DeliveryConflict('Source media changed after caption delivery review')


def run_delivery(manager,job,runtime,prepared,*,accepted_findings=False):
    """Stage everything privately; publish one complete ZIP under both guards."""
    from export_engine import preflight_export
    from owned_process import ProcessCleanupError
    review=prepared['review']
    recorded=job.metadata.get('caption_delivery',{})
    if (job.job_type!='caption_delivery' or job.project_revision!=review['project_revision'] or
            recorded.get('reviewed_plan_sha256')!=review['review_sha256'] or recorded.get('accept_findings') is not accepted_findings):
        raise DeliveryConflict('Delivery worker does not match its reviewed job snapshot')
    if review['findings'] and not accepted_findings:raise ValueError('Review and explicitly accept the listed delivery findings first')
    work=Path(job.temp_dir).resolve()
    if work.name!=job.job_id or not work.is_dir():raise ValueError('Invalid owned caption delivery workspace')
    output=Path('output_videos').resolve();output.mkdir(exist_ok=True)
    destination=output/(job.job_id+'_caption-delivery.zip')
    public_stage=output/('.caption-package-'+uuid.uuid4().hex+'.tmp')
    try:
        assert_current(prepared,manager,runtime,job.is_cancelled)
        rendition=clean_render_state(prepared['snapshot']['state'])
        preflight=preflight_export(rendition,str(work/'video-without-captions.mp4'))
        if not preflight['ok']:raise ValueError('; '.join(preflight['errors']))
        render_snapshot=runtime.snapshot(rendition)
        if render_snapshot['media']!=prepared['snapshot']['media']:raise DeliveryConflict('Source changed before clean render')
        def obsolete():
            return job.is_cancelled() or manager.get_state().get('revision')!=prepared['snapshot']['revision']
        job.set_running('Rendering video without caption burn-in…')
        task=runtime.submit_export(render_snapshot,str(work/'video-without-captions.mp4'),
            backend=rendition.get('render_config',{}).get('backend','auto'),cancel=obsolete,
            progress_callback=lambda percent:job.update_progress(min(90,int(percent*.9)),'Rendering caption-free video…'),
            telemetry_callback=lambda report:job.metadata.update(performance_live=report))
        job.metadata['performance']=task.result()
        assert_current(prepared,manager,runtime,job.is_cancelled)
        video=work/'video-without-captions.mp4'
        if not video.is_file() or not video.stat().st_size:raise ValueError('Caption-free render is missing')
        manifest=copy.deepcopy(prepared['manifest'])
        manifest.update(package_version='neptune-caption-package-v1',render_mode=review['mode'],
            reviewed_plan_sha256=review['review_sha256'],profile_compliance_claimed=False,
            reviewed_exceptions=copy.deepcopy(review['findings']) if accepted_findings else [],
            display_guidance='Enable one sidecar track on video-without-captions.mp4. Creative Type/brand headings are already in the video.')
        manifest['files']['video']={'filename':video.name,'sha256':content_sha256(video)}
        for fmt,text in prepared['texts'].items():
            (work/f'neptune-captions.{fmt}').write_bytes(text.encode('utf-8'))
        manifest_bytes=(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n').encode('utf-8')
        (work/'manifest.json').write_bytes(manifest_bytes)
        job.update_progress(94,'Packaging the same-revision video and captions…')
        staged=work/'caption-delivery.zip'
        with zipfile.ZipFile(staged,'w',compression=zipfile.ZIP_STORED) as archive:
            for name in review['files']:
                with (work/name).open('rb') as source,archive.open(name,'w',force_zip64=True) as target:
                    for chunk in iter(lambda:source.read(1024*1024),b''):
                        if job.is_cancelled():raise DeliveryConflict('Caption package cancelled while packaging')
                        target.write(chunk)
        with zipfile.ZipFile(staged) as archive:
            if archive.namelist()!=review['files']:raise ValueError('Caption package member list differs from the reviewed delivery')
            expected={video.name:manifest['files']['video']['sha256'],
                **{f'neptune-captions.{fmt}':manifest['files'][fmt]['sha256_utf8'] for fmt in ('srt','vtt')},
                'manifest.json':hashlib.sha256(manifest_bytes).hexdigest()}
            for name in review['files']:
                digest=hashlib.sha256()
                with archive.open(name) as source:
                    for chunk in iter(lambda:source.read(1024*1024),b''):
                        if job.is_cancelled():raise DeliveryConflict('Caption package cancelled while validating')
                        digest.update(chunk)
                if digest.hexdigest()!=expected[name]:raise ValueError('Caption package content hash mismatch: '+name)
        with staged.open('rb') as source,public_stage.open('xb') as target:
            shutil.copyfileobj(source,target,1024*1024);target.flush();os.fsync(target.fileno())
        def publish():
            def at_revision(current):
                if object_sha256(current)!=prepared['state_sha256']:raise DeliveryConflict('Reviewed project changed before publication')
                if not runtime.valid_media(prepared['snapshot']):raise DeliveryConflict('Source changed before package publication')
                os.replace(public_stage,destination)
            manager.read_at_revision(prepared['snapshot']['revision'],at_revision)
        job.metadata['caption_delivery'].update(package_sha256=content_sha256(public_stage),
            video_sha256=manifest['files']['video']['sha256'],rendered_caption_track_ids=[],
            reviewed_exceptions=manifest['reviewed_exceptions'])
        return job.complete_with(publish,message='Caption delivery package ready',output_file=str(Path('output_videos')/destination.name))
    except ProcessCleanupError:
        raise
    except Exception as exc:
        job.set_failed(str(exc));return False
    finally:
        public_stage.unlink(missing_ok=True)
