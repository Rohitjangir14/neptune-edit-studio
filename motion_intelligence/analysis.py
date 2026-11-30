"""Source/time-bound optical flow evidence in the actual reframed canvas."""
from pathlib import Path
import json
import cv2
import numpy as np
from editing_core.rendering import TimelineFrameReader
from editing_core.media import resolve_canonical_media
from editing_core.provenance import object_sha256,content_sha256,save_manifest
POLICY='motion-evidence-v1'


def flow_pair(a,b,seconds):
    ga=cv2.cvtColor(a,cv2.COLOR_BGR2GRAY);gb=cv2.cvtColor(b,cv2.COLOR_BGR2GRAY)
    flow=cv2.calcOpticalFlowFarneback(ga,gb,None,.5,3,15,3,5,1.2,0)
    h,w=ga.shape;inner=flow[h//8:h*7//8,w//8:w*7//8].reshape(-1,2)
    direction=np.median(inner,axis=0)
    residual=np.linalg.norm(inner-direction,axis=1)
    magnitude=float(np.linalg.norm(direction))
    coherence=float(np.mean(residual<max(.7,magnitude*.65)))
    return {'vx':float(direction[0]/w/max(seconds,.001)), 'vy':float(direction[1]/h/max(seconds,.001)),
            'coherence':coherence,'residual':float(np.median(residual)/min(w,h)/max(seconds,.001)),
            'activity':float(np.mean(np.linalg.norm(inner,axis=1))/min(w,h)/max(seconds,.001))}


def sequence(frames,times):
    flows=[flow_pair(a,b,(tb-ta)/1e6) for a,b,ta,tb in zip(frames,frames[1:],times,times[1:])]
    gray=[cv2.cvtColor(f,cv2.COLOR_BGR2GRAY) for f in frames]
    vectors=np.array([[f['vx'],f['vy']] for f in flows]);mean=np.median(vectors,axis=0)
    norms=np.linalg.norm(vectors,axis=1);mean_norm=float(np.linalg.norm(mean))
    stable=float(np.mean((vectors@mean)/(np.maximum(norms*mean_norm,1e-8))>.7)) if mean_norm>.005 else 0.
    return {'vx':float(mean[0]),'vy':float(mean[1]),'speed':mean_norm,'direction_stability':stable,
            'coherence':float(np.median([f['coherence'] for f in flows])),
            'activity':float(np.median([f['activity'] for f in flows])),
            'residual':float(np.median([f['residual'] for f in flows])),
            'bright_fraction':float(np.mean(gray[-1]>235)), 'dark_fraction':float(np.mean(gray[-1]<18)),
            'light_change':float((gray[-1].mean()-gray[0].mean())/255),
            'detail':float(cv2.Laplacian(gray[-1],cv2.CV_32F).var()),'samples':len(frames)}


def analyze_timeline(timeline,cache_dir='data/motion_analysis_cache'):
    clips=[c for c in timeline.track('video').items if c.enabled]
    identities={c.media_id:content_sha256(resolve_canonical_media(timeline.media[c.media_id].resolver_uri)) for c in clips}
    key=object_sha256({'policy':POLICY,'clips':[c.model_dump(mode='json') for c in clips],
        'sources':identities,'fps':[timeline.fps_num,timeline.fps_den],'output':timeline.output_settings})
    cached=Path(cache_dir)/(key+'.json')
    if cached.exists():return json.loads(cached.read_text(encoding='utf-8'))
    output=timeline.output_settings
    width=int(output.get('width',360));height=int(output.get('height',640));scale=192/max(width,height)
    reader=TimelineFrameReader(timeline,resolve_canonical_media,max(32,round(width*scale)),max(32,round(height*scale)))
    evidence={};edges={}
    try:
        for clip in clips:
            span=clip.timeline_end_us-clip.timeline_start_us
            window=min(500_000,span//3);step=max(1,window//5)
            entry=[clip.timeline_start_us+i*step for i in range(6)]
            exit=[clip.timeline_end_us-window-1+i*step for i in range(6)]
            first=[reader.read(t) for t in entry];last=[reader.read(t) for t in exit]
            evidence[clip.item_id]={'entry':sequence(first,entry),'exit':sequence(last,exit),
                'source_in_us':clip.source_in_us,'source_out_us':clip.source_out_us,
                'source_sha256':identities[clip.media_id],'time_domain':'canonical_output_using_source_PTS'}
            edges[clip.item_id]=(first[0],last[-1])
        boundaries=[]
        for left,right in zip(clips,clips[1:]):
            a,b=edges[left.item_id][1],edges[right.item_id][0]
            def hist(frame):
                hsv=cv2.cvtColor(frame,cv2.COLOR_BGR2HSV)
                h=cv2.calcHist([hsv],[0,1],None,[18,16],[0,180,0,256]);return h/h.sum()
            similarity=float(cv2.compareHist(hist(a),hist(b),cv2.HISTCMP_INTERSECT))
            boundaries.append({'left':left.item_id,'right':right.item_id,'cut_us':right.timeline_start_us,
                'appearance_similarity':similarity,'luma_gap':float(abs(a.mean()-b.mean())/255)})
    finally:reader.release()
    result={'policy':POLICY,'evidence_sha256':key,'clips':evidence,'boundaries':boundaries,
            'limitations':['Optical flow describes image motion, not verified action identity or object tracking',
            'No temporal foreground matte; occlusion/depth transitions require stronger tracking',
            'No semantic action-payoff detector; temporal emphasis uses measured foreground motion only']}
    save_manifest(cached,result);return result


def temporal_observation(timeline,clip,cache_dir='data/motion_analysis_cache'):
    identity=content_sha256(resolve_canonical_media(timeline.media[clip.media_id].resolver_uri))
    key=object_sha256({'policy':POLICY,'temporal':clip.model_dump(mode='json'),'source':identity,'output':timeline.output_settings})
    path=Path(cache_dir)/(key+'_temporal.json')
    if path.exists():return json.loads(path.read_text(encoding='utf-8'))
    output=timeline.output_settings;w=int(output.get('width',360));h=int(output.get('height',640));factor=192/max(w,h)
    reader=TimelineFrameReader(timeline,resolve_canonical_media,max(32,round(w*factor)),max(32,round(h*factor)))
    observations=[];span=clip.timeline_end_us-clip.timeline_start_us
    try:
        for focus in [.3,.5,.7]:
            center=clip.timeline_start_us+round(span*focus);window=min(400_000,span//5)
            times=[center-window//2+round(window*i/4) for i in range(5)]
            frames=[reader.read(t) for t in times];observations.append({'focus':focus,**sequence(frames,times)})
    finally:reader.release()
    result={'samples':observations,'source_sha256':identity,'evidence_sha256':key}
    save_manifest(path,result);return result
