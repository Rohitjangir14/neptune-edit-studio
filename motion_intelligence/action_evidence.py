"""Local, source-bound posture phase observations; no identity tracks or masks."""
from pathlib import Path
import json
import numpy as np
from editing_core.provenance import content_sha256, object_sha256, save_manifest
from editing_core.rendering import TimelineFrameReader
from editing_core.media import resolve_canonical_media

POLICY = 'action-phase-observation-v1'
MODEL_SHA = '4eaa5eb7a98365221087693fcc286334cf0858e2eb6e15b506aa4a7ecdcec4ad'


def logical_shots(timeline):
    """Read-only view of contiguous V1 groups; canonical segments are unchanged."""
    shots = []
    for clip in timeline.track('video').items:
        if not clip.enabled: continue
        group = clip.properties.get('retime_group')
        if group and shots and shots[-1]['group'] == group:
            previous = shots[-1]['clips'][-1]
            if previous.media_id == clip.media_id and previous.timeline_end_us == clip.timeline_start_us and previous.source_out_us == clip.source_in_us:
                shots[-1]['clips'].append(clip)
                continue
        shots.append({'id': clip.item_id, 'group': group, 'clips': [clip]})
    return shots


def posture(poses):
    # Never resolve a crowd by inventing a persistent person identity.
    if len(poses) != 1: return {'status': 'unknown', 'reason': 'No unique visible body', 'pose_count': len(poses)}
    p = np.asarray(poses[0], dtype=float)
    if p.shape != (33,4) or not np.isfinite(p).all():
        return {'status':'unknown','reason':'Invalid landmarks'}
    required = [0,11,12,23,24]
    if np.min(p[required,2:]) < .75:
        return {'status':'unknown','reason':'Face/torso visibility insufficient; cropped or ambiguous body'}
    shoulder = (p[11,:2]+p[12,:2])/2
    hip = (p[23,:2]+p[24,:2])/2
    axis = hip-shoulder; scale = np.linalg.norm(axis)
    if scale < .06 or scale > .8: return {'status':'unknown','reason':'Unreliable torso scale'}
    down = axis/scale
    arms = {}
    for side, indices in [('left',(11,13,15)),('right',(12,14,16))]:
        if np.min(p[list(indices),2:]) < .75: continue
        s,e,w = (p[i,:2] for i in indices)
        if any(np.linalg.norm(a-b)/scale > 2.0 for a,b in [(s,e),(e,w)]): continue
        arms[side] = {'elevation': float(-np.dot(w-s,down)/scale),
                      'wrist': w.tolist(), 'confidence':float(np.min(p[list(indices),2:]))}
    return {'status':'observed' if arms else 'unknown','reason':'Visible torso-relative arm geometry' if arms else 'Wrists/elbows are occluded',
            'center':shoulder.tolist(),'scale':float(scale),'arms':arms,'pose_count':1}


def phase_events(samples):
    """Bounded arm-raise/release recognition; no dance/reaction/landing labels."""
    events=[]
    for side in ['left','right']:
        runs=[];run=[]
        for sample in samples:
            obs=sample['posture'];arm=obs.get('arms',{}).get(side)
            valid=obs['status']=='observed' and arm is not None
            if valid and run:
                old=run[-1]['posture'];delta=np.linalg.norm(np.array(obs['center'])-old['center'])
                valid=sample['time_us']-run[-1]['time_us']<=200_000 and delta<.12 and .65<obs['scale']/old['scale']<1.5
            if not valid:
                if len(run)>=5:runs.append(run)
                run=[]
            if obs['status']=='observed' and arm is not None:run.append(sample)
        if len(run)>=5:runs.append(run)
        for run in runs:
            heights=np.array([s['posture']['arms'][side]['elevation'] for s in run])
            # A local peak needs observed development AND observed release.
            smooth=np.convolve(np.pad(heights,(1,1),mode='edge'),np.ones(3)/3,mode='valid')
            for i in range(2,len(run)-2):
                if smooth[i]<.2 or smooth[i]<max(smooth[i-1],smooth[i+1]):continue
                lo=max(0,i-6);hi=min(len(run)-1,i+6)
                before=float(smooth[i]-min(smooth[lo:i]));after=float(smooth[i]-min(smooth[i+1:hi+1]))
                if min(before,after)<.3:continue
                if events and any(e['side']==side and abs(e['apex_us']-run[i]['time_us'])<700_000 for e in events):continue
                events.append({'kind':'arm_raise_release','side':side,'setup_us':run[lo]['time_us'],'apex_us':run[i]['time_us'],
                    'release_us':run[hi]['time_us'],'confidence':min(s['posture']['arms'][side]['confidence'] for s in run[lo:hi+1]),
                    'rise_torso_units':before,'release_torso_units':after,
                    'meaning_limit':'Observed arm gesture; emotional reaction, dance identity and person continuity are not established'})
    return sorted(events,key=lambda e:(e['apex_us'],e['side']))


def analyze_actions(timeline, model_path='data/action_models/pose_landmarker_full.task', cache_dir='data/action_analysis_cache'):
    import cv2
    model_path=Path(model_path)
    if not model_path.is_file():raise RuntimeError('Action observation requires the explicitly installed local pose model')
    if content_sha256(model_path)!=MODEL_SHA:raise RuntimeError('Unverified action observation model')
    identities={key:content_sha256(resolve_canonical_media(a.resolver_uri)) for key,a in timeline.media.items() if any(c.media_id==key for c in timeline.track('video').items)}
    import mediapipe as mp
    key=object_sha256({'policy':POLICY,'model':MODEL_SHA,'runtime':mp.__version__,'sources':identities,'timeline':timeline.model_dump(mode='json')})
    path=Path(cache_dir)/(key+'.json')
    if path.exists():return json.loads(path.read_text(encoding='utf-8'))
    output=timeline.output_settings;w=int(output.get('width',360));h=int(output.get('height',640));factor=576/max(w,h)
    reader=TimelineFrameReader(timeline,resolve_canonical_media,max(32,round(w*factor)),max(32,round(h*factor)))
    options=mp.tasks.vision.PoseLandmarkerOptions(base_options=mp.tasks.BaseOptions(model_asset_path=str(model_path)),running_mode=mp.tasks.vision.RunningMode.IMAGE,num_poses=4,min_pose_detection_confidence=.4,min_pose_presence_confidence=.4,output_segmentation_masks=False)
    shots=[]
    try:
        with mp.tasks.vision.PoseLandmarker.create_from_options(options) as detector:
            for shot in logical_shots(timeline):
                first,last=shot['clips'][0],shot['clips'][-1];samples=[]
                for time_us in range(first.timeline_start_us,last.timeline_end_us,125_000):
                    frame=reader.read(time_us)
                    result=detector.detect(mp.Image(image_format=mp.ImageFormat.SRGB,data=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)))
                    poses=[[[p.x,p.y,p.visibility,p.presence] for p in pose] for pose in result.pose_landmarks]
                    samples.append({'time_us':time_us,'source':timeline.map_output_to_source(time_us),'posture':posture(poses)})
                shots.append({'id':shot['id'],'group':shot['group'],'first_clip':first.item_id,'last_clip':last.item_id,'start_us':first.timeline_start_us,'end_us':last.timeline_end_us,
                    'samples':samples,'events':phase_events(samples),'observed_fraction':sum(s['posture']['status']=='observed' for s in samples)/len(samples)})
    finally:reader.release()
    report={'policy':POLICY,'evidence_sha256':key,'model_sha256':MODEL_SHA,'sources':identities,'shots':shots,
            'limits':['No person identity or cross-shot tracking','No segmentation, temporal matte or inferred depth','Arm geometry does not establish emotion, dance identity, interaction or action payoff in general']}
    save_manifest(path,report);return report
