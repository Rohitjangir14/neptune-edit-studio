"""Reuse identical readability work within one gallery request, never across requests."""
import copy
from editing_core.provenance import object_sha256,content_sha256

class AssessmentSession:
    def __init__(self):
        self._results={}

    def assess(self,judge,store,job,spec,start,end,regions,safe):
        rows=[row for row in job['frames'] if start<=row['time_us']<end]
        descriptor={'job':job['job_id'],'binding':job['binding'],'native':job.get('native_review'),
            'frames':rows,'size':[job['width'],job['height']],'spec':spec.model_dump(mode='json'),
            'interval':[start,end],'regions':[r.model_dump(mode='json') for r in regions],
            'safe':safe.model_dump(mode='json')}
        key=(judge,object_sha256(descriptor))
        if key in self._results:
            # A previous pass proves the math, not the continued existence of
            # the input bytes. Recheck every image, even on an exact reuse.
            for row in rows:
                if row['file']!=f"{row['index']:06d}.png":raise ValueError('Invalid review image identity')
                if content_sha256(store.path(job['job_id'])/row['file'])!=row['sha256']:
                    raise ValueError('Review image changed')
            return copy.deepcopy(self._results[key])
        result=judge(spec,start,end,store.frames(job,start,end),regions,safe)
        if len(self._results)<20:self._results[key]=copy.deepcopy(result)
        return result
