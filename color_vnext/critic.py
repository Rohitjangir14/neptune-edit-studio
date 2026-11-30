"""Technical audit + independently supplied, pixel-bound visual critique.

The measurements are engineering alarms, NOT an aesthetic model. Visual judgement
must inspect the actual rendered files and can reject even a numerically safe look.
"""
import numpy as np
from .processing import to_lab
from .analysis import patch_pixels
from .contracts import Critique

def audit(baselines,outputs,observation):
    reports=[]
    for i,(base,out) in enumerate(zip(baselines,outputs)):
        a=base[...,::-1].astype(np.float32)/255;b=out[...,::-1].astype(np.float32)/255
        la=to_lab(a);lb=to_lab(b)
        clipped=float(((b.max(-1)>=1)&(a.max(-1)<.99)).mean())
        crushed=float(((b.max(-1)<.012)&(a.max(-1)>.025)).mean())
        report={'sample':i,'new_clipped_fraction':clipped,'new_crushed_fraction':crushed,'mean_lightness_delta':float((lb[...,0]-la[...,0]).mean()),'protected_patches':[],'alarms':[]}
        if clipped>.001:report['alarms'].append('clipping')
        if crushed>.001:report['alarms'].append('crushing')
        for patch in observation.patches:
            if patch.sample_index!=i or patch.confidence<.8:continue
            pa=patch_pixels(la,patch);pb=patch_pixels(lb,patch)
            delta=np.median(pb.reshape(-1,3),0)-np.median(pa.reshape(-1,3),0)
            chroma=float(np.linalg.norm(delta[1:]));entry={'purpose':patch.purpose,'delta_Lab':delta.tolist(),'chroma_displacement':chroma}
            report['protected_patches'].append(entry)
            if patch.purpose in ('skin','neutral','product') and chroma>.012:report['alarms'].append(patch.purpose+'_cast')
        reports.append(report)
    return {'type':'technical_measurements_not_aesthetic_verdict','samples':reports,'requires_visual_critique':True}

def validate_review(candidate,review):
    review=Critique.model_validate(review)
    if review.candidate_key!=candidate['key'] or review.rendered_hashes!=candidate['rendered_hashes']:
        raise ValueError('Critique belongs to different rendered pixels')
    if any(any(i>=len(candidate['rendered_hashes']) for i in issue.sample_indices) for issue in review.issues):raise ValueError('Critique sample missing')
    if review.decision=='USE' and any(i.severity in ('repair','reject') for i in review.issues):raise ValueError('Unresolved visual issues cannot be approved')
    alarms={a for r in candidate['audit']['samples'] for a in r['alarms']}
    acknowledged={i.kind for i in review.issues if i.severity=='notice'}
    unresolved=(alarms-acknowledged)|(alarms&{'clipping','crushing'})
    if review.decision=='USE' and unresolved:
        raise ValueError('Technical alarms require repair or explicit visual assessment before USE: '+', '.join(sorted(unresolved)))
    return review
