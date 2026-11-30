"""Reuse Temporal Masking evidence at source PTS, before picture projection.

Coloring the real source before crop/reframe applies the identical projection to
picture and local treatment, including CONTAIN backgrounds and animated layers.
No segmentation, tracking, quality reassessment or matte generation runs here.
"""
from pathlib import Path
import cv2
import numpy as np
from editing_core.provenance import content_sha256
from editing_core.source_clock import presentation_index,frame_at
from temporal_masking.store import EvidenceReader

class MaskResolver:
    def __init__(self,resolve):
        self.resolve=resolve;self.readers={};self.checked_sources={};self.intervals={}
    def reader(self,binding,source_sha256,media_id,source_path):
        path=self.resolve(binding.manifest_uri)
        if path not in self.readers:self.readers[path]=EvidenceReader(path).validate()
        reader=self.readers[path];e=reader.evidence
        if content_sha256(path)!=binding.manifest_sha256 or reader.manifest_sha!=binding.manifest_sha256:
            raise ValueError('Color mask manifest changed')
        if e.evidence_id!=binding.evidence_id or e.request.source_sha256!=source_sha256:
            raise ValueError('Color mask source/evidence mismatch')
        if binding.source_media_id!=media_id or e.request.source_media_id!=media_id:
            raise ValueError('Color mask media identity mismatch')
        p=Path(source_path);s=p.stat();stamp=(str(p),s.st_size,s.st_mtime_ns,s.st_ctime_ns,source_sha256)
        if stamp not in self.checked_sources:
            if content_sha256(p)!=source_sha256:raise ValueError('Color mask source bytes changed')
            if len(self.checked_sources)>=16:self.checked_sources.pop(next(iter(self.checked_sources)))
            self.checked_sources[stamp]=True
        interval_key=(binding.model_dump_json(),source_sha256,media_id,stamp,reader.manifest_sha)
        if interval_key in self.intervals:return reader,self.intervals[interval_key]
        obj=next((o for o in e.objects if o.identity_id==binding.identity_id),None)
        if obj is None:raise ValueError('Color mask identity missing')
        if not e.still and not binding.full_motion_reviewed:raise ValueError('Local video color requires motion-reviewed evidence')
        index=presentation_index(source_path) if not e.still else None
        # Validate the whole requested interval, not only the currently viewed frame.
        first=0 if e.still else frame_at(index,binding.source_in_us)
        last=0 if e.still else frame_at(index,binding.source_out_us-1)
        rows={f.index:f for f in obj.frames}
        for i in range(first,last+1):
            row=rows.get(i)
            if row is None:raise ValueError('Incomplete local color mask interval')
            if row.quality.decision=='ABSTAIN':raise ValueError('ABSTAIN mask cannot drive local color')
            if row.quality.decision=='ADJUST' and not binding.reviewed_adjustment:
                raise ValueError('ADJUST mask requires explicit reviewed acceptance')
            if index is not None and row.pts!=index[i]:raise ValueError('Color mask PTS mismatch')
        if len(self.intervals)>=128:self.intervals.pop(next(iter(self.intervals)))
        self.intervals[interval_key]=index
        return reader,index
    def arrays(self,grade,media_id,source_path,source_us,shape):
        result=[]
        for op in grade.vnext.locals:
            b=op.mask
            if not b.source_in_us<=source_us<b.source_out_us:raise ValueError('Local color source time is outside reviewed interval')
            reader,index=self.reader(b,grade.source_sha256,media_id,source_path)
            i=0 if reader.evidence.still else frame_at(index,source_us)
            alpha,row=reader.alpha(b.identity_id,i)
            if alpha.shape!=shape:alpha=cv2.resize(alpha,(shape[1],shape[0]),interpolation=cv2.INTER_LINEAR)
            result.append(alpha.astype(np.float32)/255)
        return result

def dependencies(timeline,resolve):
    result={}
    for clip in timeline.track('video').items:
        raw=clip.properties.get('sequence_color',{})
        if not raw.get('vnext') or not raw.get('enabled',True) or raw.get('strength',1)==0:continue
        for op in raw['vnext'].get('locals',[]):
            b=op['mask'];path=resolve(b['manifest_uri']);reader=EvidenceReader(path).validate()
            if reader.manifest_sha!=b['manifest_sha256']:raise ValueError('Color mask manifest changed')
            result[str(path)]=reader.manifest_sha
            result.update({str(p):sha for p,sha in reader.files()})
    return result
