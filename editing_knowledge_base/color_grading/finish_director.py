"""Source-adaptive finishing decisions, above the sole shared color renderer.

Measurements are evidence, not a semantic scene model. Recovery is fitted once
per clip, then creative variants compete against a recovery-only baseline.
"""
from pathlib import Path
import cv2
import numpy as np
from core_contracts import ColorGradeProfile, ColorFinishing, OutputColorProfile
from .color_engine import get_color_engine


def observe(frames):
    path=Path(__file__).parent/'models/haarcascade_frontalface_default.xml'
    detector=cv2.CascadeClassifier(str(path)) if path.is_file() else None
    available=detector is not None and not detector.empty()
    counts=[]; green=[]
    for frame in frames:
        counts.append(len(detector.detectMultiScale(cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY),
            scaleFactor=1.1,minNeighbors=5,minSize=(24,24))) if available else 0)
        b,g,r=np.moveaxis(frame.astype(float)/255,-1,0)
        green.append(float(((g-r>.025)&(g-b>.025)).mean()))
    content=[]
    if sum(n>0 for n in counts)>=max(1,len(frames)//2): content.append('face detected')
    if np.median(green)>.08: content.append('green-dominant regions')
    return {'content':content,'face_detector':'opencv_frontal_haar' if available else 'unavailable',
        'face_counts':counts,'green_coverage':float(np.median(green)),
        'limits':'Frontal-face and color evidence only; scene, emotion and genre are not established.'}


def color_deficit(sig):
    """A narrow tonal range alone does not mean a colorless source."""
    return float(np.clip((.14-sig['saturation'])/.06,0,1))


def fit_foundation(sig, need):
    # Fit a display-luminance curve to the measured source, not to a guessed Log
    # profile. A well-exposed phone clip should not inherit flat-source recovery.
    amount={'NONE':0.,'LIGHT':0.,'MEDIUM':.45,'STRONG':.95}[need]
    deficit=color_deficit(sig)
    # Pastel portraits and saturated flowers can have lifted/narrow histograms
    # without needing the same recovery as genuinely washed-out footage.
    amount *= .30+.70*deficit
    # A narrow intentional low-key/high-key shot is ambiguous: do not normalize
    # its histogram into a conventional full-range image automatically.
    if sig['midtone']<.2 or sig['midtone']>.8 or sig['temporal_variation']>.3:
        amount=0.
    black=float(np.clip(sig['black'],.001,.35))
    white=float(np.clip(sig['white'],.65,.999))
    middle=float(np.clip(sig['midtone']*deficit+.5*(1-deficit),.36,.64))
    chroma_gain=1+amount*float(np.clip((.14-sig['saturation'])/.08,0,2))
    return ColorFinishing(recovery=amount,chroma_recovery=chroma_gain,black_anchor=black,mid_anchor=middle,
        white_anchor=white,red_density=.70*amount*deficit/chroma_gain,green_density=.40*amount*deficit/chroma_gain,
        skin_warmth=.25*amount if sig['warm_cool_cast']<0 else 0.)


def creative_checks(foundation, rendered, originals):
    """Judge hue/chroma preservation independently of necessary luminance recovery."""
    checks={'highlight':0.,'shadows':0.,'skin_hue':0.,'skin_chroma':0.,'channel_clipping':0.}
    for base,dst,raw in zip(foundation,rendered,originals):
        a=base[...,::-1].astype('float32')/255;b=dst[...,::-1].astype('float32')/255
        original=raw[...,::-1].astype('float32')/255
        y=b@np.array([.2126,.7152,.0722]);oy=original@np.array([.2126,.7152,.0722])
        skin=get_color_engine().build_skin_mask(a)[...,0]>.5
        # Hue circle distances ignore the exposure change that source recovery needs.
        ah=cv2.cvtColor(a,cv2.COLOR_RGB2HSV);bh=cv2.cvtColor(b,cv2.COLOR_RGB2HSV)
        skin &= ah[...,1]>.07
        hue=np.abs(ah[...,0]-bh[...,0]);hue=np.minimum(hue,360-hue)
        vals={'highlight':max(0,float((y>=.985).mean()-(oy>=.985).mean()))*12,
              'shadows':max(0,float((y<=.015).mean()-(oy<=.015).mean()))*12,
              'skin_hue':max(0,float(np.percentile(hue[skin],90))-8)/40 if skin.any() else 0.,
              'skin_chroma':max(0,float(np.mean(np.abs(bh[...,1][skin]-ah[...,1][skin])))-.12)*3 if skin.any() else 0.,
              'channel_clipping':max(0,float((b.max(-1)>=.996).mean()-(original.max(-1)>=.996).mean())-.01)*8}
        for key,value in vals.items():checks[key]=max(checks[key],value)
    return max(0.,1-sum(checks.values())),checks


def quality(rendered, raw_sig, need, finishing=None):
    from .curated_director import signature
    s=signature(rendered,raw_sig['source_profile_confidence'])
    finishing=finishing if finishing is not None else fit_foundation(raw_sig,need)
    recovery=finishing.recovery/.95
    deficit=color_deficit(raw_sig)*recovery
    # Targets follow the accepted recovery. If low-key/mixed-light recovery
    # abstained (or failed safety), do not reintroduce that change via a LUT.
    targets={'black':raw_sig['black']+(.035-raw_sig['black'])*recovery,
             'midtone':raw_sig['midtone']+(.48-raw_sig['midtone'])*deficit,
             'contrast':raw_sig['contrast']+(.72-raw_sig['contrast'])*recovery,
             'saturation':raw_sig['saturation']+(min(.26,max(.14,raw_sig['saturation']*1.35+.025))-raw_sig['saturation'])*deficit}
    scales={'black':.18,'midtone':.3,'contrast':.5,'saturation':.25}
    loss=sum(min(1,abs(s[k]-v)/scales[k]) for k,v in targets.items())/len(targets)
    return 1-loss,s,targets


def evaluate(director,frames,source,intent='',output=None):
    from .curated_director import signature,classify_grade_need,FAMILY_TERMS,POLICY_VERSION
    output=output or OutputColorProfile()
    empty={'preset_id':None,'sha256':None,'intensity':0.}
    profile=ColorGradeProfile(input_profile=source,output_profile=output,creative_look='identity',
        curated_lut=empty,provenance={'policy':POLICY_VERSION,'decoded_range':'full','editable':True})
    engine=get_color_engine()
    normalized=[engine.grade_frame_full(f,profile) for f in frames]
    confidence=source.detection_confidence
    sig=signature(normalized,confidence);need,conditions=classify_grade_need(sig)
    # SDR finishing targets are not valid for PQ/HLG. Abstain explicitly.
    if confidence<.3 or output.transfer.value!='bt709':
        return {'status':'abstained','reason':'Source confidence or output space is unsupported for automatic SDR finishing',
            'signature':sig,'grade_need':need,'states':conditions,'selection':empty,
            'shortlist':[],'safety':1.,'grade_profile':profile.model_dump(mode='json')}
    evidence=observe(normalized)
    profile.finishing=fit_foundation(sig,need)
    foundation=[engine.grade_frame_full(f,profile) for f in frames]
    # Compare styling to a fitted foundation, not against the uncorrected source.
    baseline_score,_,targets=quality(foundation,sig,need,profile.finishing)
    baseline_safety,baseline_checks=creative_checks(foundation,foundation,normalized)
    if baseline_safety<director.policy.minimum_safety:
        profile.finishing=ColorFinishing();foundation=normalized
        baseline_score,_,targets=quality(foundation,sig,need,profile.finishing)
        baseline_safety=1.
        evidence['recovery_abstention']='Recovery would add clipping; retain normalized source.'
    tokens=set(''.join(c.lower() if c.isalnum() else ' ' for c in intent).split())
    declared={k for k,v in FAMILY_TERMS.items() if tokens&v}
    mild=profile.finishing.recovery<.3 and profile.finishing.chroma_recovery<1.1
    evidence['calibration']={'color_deficit':color_deficit(sig),'mild_finish':mild,
        'key_preserved':sig['midtone']<.2 or sig['midtone']>.8 or sig['temporal_variation']>.3}
    if declared:families=declared
    elif mild:families={'clean_natural','portrait','social_creator'}
    elif 'face detected' in evidence['content']:
        families={'portrait','fashion_luxury','film','cinematic','travel'}
    else:families={'clean_natural','film','cinematic','travel'}
    variants=[]
    strengths=(.25,.5) if mild and not tokens else ((.25,.5,.75) if need in ('NONE','LIGHT') else (.5,.75,1.))
    for meta,lut in director.library.discover(roles=('production_curated',)):
        if need=='NONE' or meta.family not in families:continue
        if meta.input_transfer!=output.transfer.value or meta.input_primaries!=output.primaries.value:continue
        if set(conditions)&set(meta.avoid_when):continue
        if not tokens and need=='LIGHT' and meta.strength_class!='SUBTLE':continue
        if sig['skin_presence']>.03 and not meta.skin_safe:continue
        for intensity in strengths:
            if not meta.min_intensity<=intensity<=meta.max_intensity:continue
            selection={'preset_id':meta.preset_id,'sha256':lut.sha256,'intensity':intensity}
            trial=profile.model_copy(deep=True);trial.curated_lut=selection
            rendered=[engine.grade_frame_full(f,trial,lut) for f in frames]
            safety,checks=creative_checks(foundation,rendered,normalized)
            score,out_sig,_=quality(rendered,sig,need,profile.finishing)
            delta=float(np.mean([np.abs(a.astype(float)-b).mean()/255 for a,b in zip(foundation,rendered)]))
            # A small style prior honors explicit direction. Neither raw change
            # nor maximum LUT strength is evidence of a better finished grade.
            score+=.025 if declared else 0.
            if need=='LIGHT':score-=delta*.35
            variants.append({'preset_id':meta.preset_id,'display_name':meta.display_name,'family':meta.family,
                'intensity':intensity,'selection':selection,'safety':safety,'checks':checks,
                'score':score,'safe':safety>=director.policy.minimum_safety,'output_signature':out_sig})
    viable=sorted((x for x in variants if x['safe'] and x['score']>baseline_score+.002),
        key=lambda x:(-x['score'],x['intensity'],x['preset_id']))
    winner=viable[0] if viable else None
    if winner:profile.curated_lut=winner['selection']
    reason=('Fitted source recovery first; selected a measured improvement over recovery alone.' if winner else
            'Recovery-only or neutral finish retained; no creative variant improved it safely.')
    explanation={'color_need':need,'content':evidence['content'],'mood':sorted(tokens) if tokens else ['natural (default)'],
        'source':conditions,'selected':winner['display_name'] if winner else 'No LUT',
        'intensity':profile.curated_lut['intensity'],'why':reason}
    return {'status':'planned','reason':reason,'signature':sig,'states':conditions,'grade_need':need,
        'content':evidence['content'],'mood':explanation['mood'],'source_evidence':evidence,
        'selection':profile.curated_lut,'safety':winner['safety'] if winner else baseline_safety,
        'shortlist':sorted(variants,key=lambda x:(-x['score'],x['preset_id'],x['intensity'])),
        'quality_targets':targets,'foundation_score':baseline_score,'explanation':explanation,
        'grade_profile':profile.model_dump(mode='json')}
