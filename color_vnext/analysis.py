"""Source evidence cache: grading, text, audio and masks are not analysis dependencies."""
from pathlib import Path
import time,json
import cv2,numpy as np
from core_contracts import ColorSourceProfile
from editing_core.adapters import legacy_state_to_timeline
from editing_core.provenance import object_sha256,content_sha256,save_manifest
from editing_core.media import resolve_canonical_media
from editing_core.rendering import TimelineFrameReader
from editing_core.source_clock import presentation_index,frame_at
from media_probe import probe_video_color_profile
from sequence_color.analysis import measure
from sequence_color.processing import normalize
from motion_intelligence.action_evidence import logical_shots

POLICY='perceptual-color-evidence-1'
def video_binding(state):
    t=legacy_state_to_timeline(state)
    return object_sha256({'video':[{'id':c.item_id,'media':c.media_id,'in':c.source_in_us,'out':c.source_out_us,'start':c.timeline_start_us,'end':c.timeline_end_us,'speed':[c.speed_num,c.speed_den]} for c in t.track('video').items],
                          'media':{k:v.resolver_uri for k,v in t.media.items() if k in {c.media_id for c in t.track('video').items}}})

def analyze(state,root='data/color_vnext',resolve=resolve_canonical_media):
    start=time.perf_counter();root=Path(root);t=legacy_state_to_timeline(state)
    reader=TimelineFrameReader(t,resolve,384,384,decode_backend='pts');shots=[]
    try:
        for shot in logical_shots(t):
            clips=shot['clips'];media_id=clips[0].media_id;path=resolve(t.media[media_id].resolver_uri)
            sha=content_sha256(path);profile=probe_video_color_profile(path)
            interval=[clips[0].source_in_us,clips[-1].source_out_us]
            evidence_key=object_sha256({'policy':POLICY,'source':sha,'interval':interval,'profile':profile.model_dump(mode='json')})
            directory=root/'analysis'/evidence_key;manifest=directory/'evidence.json'
            hit=manifest.is_file()
            if hit:
                evidence=json.loads(manifest.read_text())
                if evidence['key']!=evidence_key or evidence['source_sha256']!=sha:raise ValueError('Color evidence binding changed')
                for sample in evidence['samples']:
                    if content_sha256(sample['frame'])!=sample['sha256']:raise ValueError('Color analysis sample changed')
            else:
                samples=[];problem=None
                still=Path(path).suffix.lower() in {'.jpg','.jpeg','.png','.bmp','.webp','.tif','.tiff'}
                index=None if still else presentation_index(path)
                for i,f in enumerate((.15,.5,.85) if not still else (.5,)):
                    source_us=round(interval[0]+(interval[1]-interval[0])*f)
                    raw=reader._capture_frame(path,source_us,clip_id=shot['id']);h,w=raw.shape[:2]
                    raw=cv2.resize(raw,(max(1,round(w*384/max(h,w))),max(1,round(h*384/max(h,w)))),interpolation=cv2.INTER_AREA)
                    try:metrics=measure(normalize(raw[...,::-1].astype(np.float32)/255,profile))
                    except ValueError as exc:metrics=None;problem=str(exc)
                    directory.mkdir(parents=True,exist_ok=True);file=directory/f'{i}.png'
                    if not cv2.imwrite(str(file),raw):raise OSError('Could not save color evidence frame')
                    frame_index=0 if still else frame_at(index,source_us)
                    samples.append({'source_us':source_us,'frame_index':frame_index,'pts':None if still else [index[frame_index].numerator,index[frame_index].denominator],'frame':str(file),'sha256':content_sha256(file),'metrics':metrics})
                evidence={'key':evidence_key,'source_sha256':sha,'profile':profile.model_dump(mode='json'),'source_interval':interval,'samples':samples,'still':still,'normalization_problem':problem,'original_size':[w,h]}
                save_manifest(manifest,evidence)
            shots.append({**evidence,'clip_ids':[c.item_id for c in clips],'shot_id':shot['id'],'media_id':media_id,'source_uri':t.media[media_id].resolver_uri,'cache_hit':hit})
    finally:reader.release()
    return {'binding':video_binding(state),'shots':shots,'wall_seconds':time.perf_counter()-start,'policy':POLICY}

def sample_frames(evidence):
    result=[]
    for sample in evidence['samples']:
        if content_sha256(sample['frame'])!=sample['sha256']:raise ValueError('Color evidence pixels changed')
        image=cv2.imread(sample['frame'])
        if image is None:raise ValueError('Missing source evidence')
        result.append(image)
    return result

def patch_pixels(image,patch):
    h,w=image.shape[:2];x,y,r,b=patch.box
    return image[max(0,int(y*h)):max(int(y*h)+1,int(b*h)),max(0,int(x*w)):max(int(x*w)+1,int(r*w))]
