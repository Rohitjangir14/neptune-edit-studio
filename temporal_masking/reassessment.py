"""Reassess immutable model pixels after quality-policy changes, without inference.

Only quality/assessment code may differ. Requests, model code, decoding, weights, framework
and precision must match exactly. The original inference measurements remain
labelled as originating in the parent evidence, not a new model execution.
"""
import copy,time,shutil
import cv2,numpy as np
from PIL import Image
from .quality import Observer
from .store import EvidenceReader
from editing_core.pts_decoder import PTSDecoder
from editing_core.source_clock import presentation_index

def same_inference(before,after):
    def without_quality(value):
        value=copy.deepcopy(value)
        value.get('files',{}).pop('temporal_masking/quality.py',None)
        value.get('files',{}).pop('temporal_masking/reassessment.py',None)
        return value
    return without_quality(before)==without_quality(after)

def reassess(reader,source,output,fingerprint,eid,check):
    start=time.perf_counter();reader.validate();e=reader.evidence.model_copy(deep=True)
    observers=[Observer() for _ in e.objects]
    decoder=None if e.still else PTSDecoder(str(source),presentation_index(str(source)))
    try:
        for offset in range(len(e.objects[0].frames)):
            check();index=e.request.first_frame+offset
            rgb=np.asarray(Image.open(source).convert('RGB')) if e.still else cv2.cvtColor(decoder.read(index),cv2.COLOR_BGR2RGB)
            rgb=cv2.resize(rgb,(e.mask_width,e.mask_height),interpolation=cv2.INTER_AREA)
            for oi,obj in enumerate(e.objects):
                row=obj.frames[offset];alpha,_=reader.alpha(obj.identity_id,index)
                occupancy=cv2.imread(str(reader.path.parent/row.occupancy_file),cv2.IMREAD_UNCHANGED)
                if occupancy is None or occupancy.shape!=alpha.shape or occupancy.dtype!=np.uint8:raise ValueError('Invalid cached occupancy')
                previous=row.quality.measurements
                quality=observers[oi].assess(rgb,occupancy,alpha,previous['presence_logit'],refined=previous['refined_alpha'],points=obj.target.points if offset==0 else None)
                overlap=previous.get('cross_object_overlap_fraction',0.)
                quality.measurements['cross_object_overlap_fraction']=overlap
                if overlap>.02:
                    quality.decision='ABSTAIN';quality.identity='uncertain';quality.reasons.append('overlapping_object_identity');observers[oi].lost=True
                row.quality=quality
                for name in (row.alpha_file,row.occupancy_file):
                    destination=output/name;destination.parent.mkdir(parents=True,exist_ok=True)
                    shutil.copyfile(reader.path.parent/name,destination)
    finally:
        if decoder:decoder.close()
    check();reader.validate()
    e.provider_fingerprint=fingerprint;e.evidence_id=eid
    e.metrics.update(inference_cache_hit=True,inference_evidence_id=reader.evidence.evidence_id,assessment_seconds=time.perf_counter()-start,assessment_segmentation_runs=0,assessment_tracking_runs=0)
    (output/'evidence.json').write_text(e.model_dump_json(indent=2),encoding='utf-8')
    EvidenceReader(output/'evidence.json').validate()
    return e
