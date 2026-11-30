"""Source-only PTS/flow evidence, cached separately from creative consumers.

Flow and histogram relationships are measurements, not semantic matching.
"""
import json
from pathlib import Path
import cv2
import numpy as np
from editing_core.provenance import content_sha256, object_sha256
from editing_core.source_clock import presentation_index, frame_at
from editing_core.pts_decoder import PTSDecoder
from motion_intelligence.analysis import sequence

POLICY = 'source-boundary-flow-1'

class SourceEvidence:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def edge(self, path, source_us, side):
        path = Path(path)
        digest = content_sha256(path)
        stamps = presentation_index(path)
        # Source-only descriptors do not depend on grade, music, transform or project revision.
        times = [source_us + (-300_000 + i*60_000 if side == 'exit' else i*60_000) for i in range(6)]
        indices = sorted(set(frame_at(stamps, min(max(t,0),round(stamps[-1]*1e6))) for t in times))
        if len(indices) < 3:
            raise ValueError('Insufficient distinct source frames for boundary motion evidence')
        from motion_intelligence import analysis as motion_analysis
        from editing_core import source_clock, pts_decoder
        implementation = object_sha256([content_sha256(p) for p in
            (__file__, motion_analysis.__file__, source_clock.__file__, pts_decoder.__file__)])
        identity = object_sha256([POLICY, implementation, digest, indices, 256, side])
        folder = self.root / identity
        manifest = folder / 'descriptor.json'
        if manifest.exists():
            result = json.loads(manifest.read_text(encoding='utf-8'))
            seal=result.pop('descriptor_sha256',None)
            if seal!=object_sha256(result) or result.get('identity')!=identity or result.get('implementation')!=implementation:
                raise ValueError('Cached source descriptor changed')
            if result['source_sha256'] != digest or any(content_sha256(folder / row['file']) != row['sha256'] for row in result['images']):
                raise ValueError('Cached source evidence changed')
            return {**result, 'cache_hit': True, 'folder': str(folder)}
        folder.mkdir(exist_ok=True)
        decoder = PTSDecoder(str(path), stamps)
        frames, rows, exact_times = [], [], []
        try:
            for index in indices:
                frame = decoder.read(index)
                factor = min(1,256/max(frame.shape[:2]))
                frame = cv2.resize(frame,(max(2,round(frame.shape[1]*factor)),max(2,round(frame.shape[0]*factor))))
                stamp = round(stamps[index]*1e6)
                file = f'{index}.png'
                cv2.imwrite(str(folder/file),frame)
                frames.append(frame); exact_times.append(stamp)
                rows.append({'file':file,'source_frame':index,'source_us':stamp,'sha256':content_sha256(folder/file)})
        finally:
            decoder.close()
        if content_sha256(path) != digest:
            raise ValueError('Source changed during boundary evidence generation')
        mid = frames[-1] if side == 'exit' else frames[0]
        hsv=cv2.cvtColor(mid,cv2.COLOR_BGR2HSV)
        hist=cv2.calcHist([hsv],[0,1],None,[18,16],[0,180,0,256]);hist/=max(float(hist.sum()),1)
        result={'policy':POLICY,'identity':identity,'implementation':implementation,'source_sha256':digest,'source_indices':indices,
                'flow':sequence(frames,exact_times),'histogram':hist.flatten().tolist(),
                'luma':float(cv2.cvtColor(mid,cv2.COLOR_BGR2GRAY).mean()/255),
                'images':rows,'coverage':'Six bounded source samples; not full action or camera understanding'}
        manifest.write_text(json.dumps({**result,'descriptor_sha256':object_sha256(result)},allow_nan=False),encoding='utf-8')
        return {**result,'cache_hit':False,'folder':str(folder)}

def relationship(a,b):
    left,right=a['flow'],b['flow']
    u=np.array([left['vx'],left['vy']]);v=np.array([right['vx'],right['vy']])
    cosine=float(np.dot(u,v)/max(float(np.linalg.norm(u)*np.linalg.norm(v)),1e-8))
    speed_ratio=min(left['speed'],right['speed'])/max(left['speed'],right['speed'],1e-8)
    gap=abs(a['luma']-b['luma'])
    compatible=(min(left['speed'],right['speed'])>=.008 and cosine>.75 and speed_ratio>.3
                and min(left['coherence'],right['coherence'])>.4
                and min(left['direction_stability'],right['direction_stability'])>.6 and gap<.25)
    return {'direction_cosine':cosine,'speed_ratio':speed_ratio,'luma_gap':gap,
            'hsv_histogram_overlap':float(np.minimum(a['histogram'],b['histogram']).sum()),
            'motion_bridge_supported':compatible,'measurement_basis':'raw source image flow; camera/action identity unverified',
            'suggested_default':'clean_cut',
            'limitations':['Similarity does not establish object identity or narrative continuity',
                           'A compatible vector does not require a transition',
                           'No music was heard; only supplied text context is available']}
