"""Unapplied canonical candidate previews and hash-bound motion review receipts."""
from pathlib import Path
import json,copy
from editing_core.actions import EditAction,EditPlan
from editing_core.engine import EditEngine
from editing_core.models import CanonicalTimeline
from editing_core.adapters import timeline_to_legacy_state
from editing_core.provenance import content_sha256,object_sha256,save_manifest
from .analysis import video_binding

def pending_state(state,candidate):
    if video_binding(state)!=candidate['binding']:raise ValueError('Pending color preview is stale')
    proposal=EditPlan(expected_revision=state['revision'],actions=[EditAction(action_type='SET_SEQUENCE_COLOR',target_ids=candidate['clip_ids'],parameters={'grade':candidate['grade']},origin='model_assisted')])
    result=EditEngine().dry_run(state,proposal)
    if not result['valid']:raise ValueError(result)
    preview=timeline_to_legacy_state(CanonicalTimeline.model_validate(result['timeline']),state)
    preview['color_candidate_review']={'candidate_key':candidate['key'],'status':'UNAPPLIED_REVIEW'}
    return preview,proposal

def receipt(candidate,path,root,*,frame_count,width,height,allowed_root=None):
    path=Path(path).resolve();root=Path(root).resolve()
    if not path.is_relative_to(root):
        if allowed_root is None or not path.is_relative_to(Path(allowed_root).resolve()):raise ValueError('Motion review must be in the configured review storage')
        # Reuse the shared Performance worker/cache, then publish a stable review
        # artifact independent of job-directory retention. No inference is rerun.
        import shutil,os,uuid
        digest=content_sha256(path);target=root/'review_videos'/(digest+'.mp4');target.parent.mkdir(parents=True,exist_ok=True)
        if not target.exists():
            stage=target.parent/('.publish_'+uuid.uuid4().hex)
            try:
                with path.open('rb') as src,stage.open('xb') as dst:shutil.copyfileobj(src,dst);dst.flush();os.fsync(dst.fileno())
                os.replace(stage,target)
            finally:
                if stage.exists():stage.unlink()
        if content_sha256(target)!=digest:raise ValueError('Color review publication changed')
        path=target
    value={'candidate_key':candidate['key'],'video':str(path),'video_sha256':content_sha256(path),'frame_count':frame_count,'width':width,'height':height,'status':'UNAPPLIED_REVIEW'}
    digest=object_sha256(value);value['receipt_sha256']=digest
    save_manifest(root/'motion_reviews'/(digest+'.json'),value)
    return value

def verify_receipt(candidate,digest,root):
    if not digest:raise ValueError('Video color requires a rendered motion review receipt')
    record=json.loads((Path(root)/'motion_reviews'/(digest+'.json')).read_text());actual=record.pop('receipt_sha256')
    if actual!=digest or object_sha256(record)!=digest or record['candidate_key']!=candidate['key']:
        raise ValueError('Motion review belongs to a different color candidate')
    path=Path(record['video']).resolve()
    if not path.is_relative_to(Path(root).resolve()) or content_sha256(path)!=record['video_sha256']:raise ValueError('Motion review video changed')
    return record
