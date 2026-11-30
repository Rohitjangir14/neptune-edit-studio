"""Intent-to-look planning. Scene semantics remain explicit reviewed evidence.
Healthy footage is not a reason to suppress requested style. No demo/filename branches.
"""
import numpy as np
from core_contracts import ColorSourceProfile
from .analysis import sample_frames,patch_pixels
from .processing import to_lab,technical
from sequence_color.processing import normalize
from .look_contracts import LookDevelopment,ToneCurve,TonalZone

def fit_relationships(look,evidence,observation,technical_controls):
    requested=[r for r in look.hue_relations if r.source_purpose!='manual']
    if not requested:return look
    frames=sample_frames(evidence);profile=ColorSourceProfile.model_validate(evidence['profile'])
    for relation in requested:
        patches=[p for p in observation.patches if p.purpose==relation.source_purpose and p.confidence>=.85]
        if not patches:raise ValueError('Palette relationship requires reviewed source patches: '+relation.source_purpose)
        vectors=[]
        for p in patches:
            rgb=normalize(frames[p.sample_index][...,::-1].astype(np.float32)/255,profile)
            lab=to_lab(technical(rgb,technical_controls));values=patch_pixels(lab,p).reshape(-1,3)
            chroma=np.linalg.norm(values[:,1:],axis=-1);valid=(chroma>relation.chroma_floor)&(values[:,0]>.04)&(values[:,0]<.96)
            if valid.sum()>=8:vectors.append(np.median(values[valid,1:],axis=0))
        if not vectors:raise ValueError('Reviewed palette patch lacks reliable chromatic evidence')
        a,b=np.median(vectors,axis=0);center=float(np.rad2deg(np.arctan2(b,a))%360)
        relation.center=center
        if relation.target_hue is not None:
            shift=(relation.target_hue-center+180)%360-180
            if abs(shift)>35:raise ValueError('Requested palette remapping exceeds admitted source-hue movement')
            relation.shift=float(shift)
    return look

def plan_development(evidence,observation,direction,metrics,technical_controls):
    if direction.development is not None:return fit_relationships(direction.development.model_copy(deep=True),evidence,observation,technical_controls)
    # A general tonal starting point when the user supplies axes rather than a full plan.
    # This is not a named style; explicit hue relationships require reviewed look evidence.
    c=direction.contrast;density=direction.density
    shadows=.25-.075*c-.025*density
    middle=.5-.025*density
    high=.75+.055*c-.015*density
    return LookDevelopment(curve=ToneCurve(knots=[(0,0),(.25,shadows),(.5,middle),(.75,high),(1,1)]),
        shadows=TonalZone(a=-.012*direction.separation,b=-.015*direction.separation,chroma=-.12*direction.separation),
        midtones=TonalZone(b=.012*direction.warmth,a=.01*direction.tint,chroma=.18*direction.richness),
        highlights=TonalZone(b=.008*direction.warmth,chroma=-.12*direction.separation),
        rationale=direction.rationale)
