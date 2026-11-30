"""Float SDR stages with one final quantization and hue-directed gamut fitting.

Source normalization is Neptune's existing Rec.709 contract. Perceptual work uses
Oklab over ideal-black BT.1886 display light (power 2.4), NOT source OETF inverse.
No per-frame histogram, auto white balance, or image-dependent global operation.
"""
import numpy as np
import cv2
from core_contracts import ColorTransfer
from editing_knowledge_base.color_grading.color_engine import eotf_to_linear, oetf_rec709

M1=np.array([[.4122214708,.5363325363,.0514459929],[.2119034982,.6806995451,.1073969566],[.0883024619,.2817188376,.6299787005]],np.float32)
M2=np.array([[.2104542553,.7936177850,-.0040720468],[1.9779984951,-2.4285922050,.4505937099],[.0259040371,.7827717662,-.8086757660]],np.float32)
I1=np.linalg.inv(M1).astype(np.float32); I2=np.linalg.inv(M2).astype(np.float32)

def to_lab(signal):
    return np.cbrt(np.maximum(signal,0)**np.float32(2.4) @ M1.T) @ M2.T

def lab_linear(lab):
    return (lab @ I2.T)**3 @ I1.T

def from_lab(lab,headroom=0):
    """Fit chroma at fixed lightness/hue; bounded binary search only out-of-gamut pixels."""
    value=lab.copy();value[...,0]=np.clip(value[...,0],0,1)
    ceiling=1
    if headroom:
        u=np.clip((value[...,0]-.97)/.03,0,1);u=u*u*(3-2*u)
        ceiling=1-np.float32(.02*headroom)*(1-u)
    linear=lab_linear(value);bad=(linear.min(-1)<-1e-6)|(linear.max(-1)>ceiling+1e-6)
    if bad.any():
        v=value[bad];lo=np.zeros(len(v),np.float32);hi=np.ones(len(v),np.float32)
        for _ in range(20):
            mid=(lo+hi)*.5;probe=v.copy();probe[:,1:]*=mid[:,None]
            rgb=lab_linear(probe);ok=(rgb.min(-1)>=0)&(rgb.max(-1)<=(ceiling[bad] if headroom else 1))
            lo=np.where(ok,mid,lo);hi=np.where(ok,hi,mid)
        v[:,1:]*=lo[:,None];linear[bad]=lab_linear(v)
    return np.maximum(0,np.minimum(1,linear))**np.float32(1/2.4)

def technical(rgb,t):
    if t.black_point or t.white_point!=1:
        rgb=np.maximum(0,(rgb-t.black_point)/(t.white_point-t.black_point))
        peak=rgb.max(-1,keepdims=True);excess=np.maximum(0,peak-.9)
        mapped=np.where(peak>.9,.9+excess/(1+excess/.1),peak)
        rgb*=np.divide(mapped,peak,out=np.ones_like(peak),where=peak>1e-8)
    if t.exposure_ev==0 and t.red_gain==1 and t.blue_gain==1:return rgb.copy()
    linear=eotf_to_linear(rgb,ColorTransfer.BT709)*np.float32(2**t.exposure_ev)
    linear*=np.array([t.red_gain,1,t.blue_gain],np.float32)
    peak=linear.max(-1,keepdims=True)
    # Identity below the knee; smooth positive slope for highlight headroom.
    knee=.85;excess=np.maximum(0,peak-knee)
    mapped=np.where(peak>knee,knee+excess/(1+excess/(1-knee)),peak)
    linear*=np.divide(mapped,peak,out=np.ones_like(peak),where=peak>1e-8)
    return oetf_rec709(np.maximum(0,linear))

def creative(lab,c):
    result=lab.copy();L=result[...,0];weight=4*L*(1-L)
    result[...,0]=L+c.contrast*L*(1-L)*(L-.5)-c.density*weight
    chroma=np.linalg.norm(result[...,1:],axis=-1)
    # Low-chroma colours have room for richness; already vivid LEDs do not.
    result[...,1:]*=(1+c.chroma*np.clip(1-chroma/.3,0,1)**2)[...,None]
    result[...,1]+=c.tint*weight
    result[...,2]+=c.warmth*weight-c.shadow_cool*np.clip((.5-L)/.5,0,1)*weight
    excess=np.maximum(0,result[...,0]-.88)
    result[...,0]=np.where(result[...,0]>.88,.88+excess/(1+c.highlight_softness*excess/.12),result[...,0])
    return result

def process(frame,grade,local_masks=None,*,stage='final'):
    from sequence_color.processing import normalize
    if not grade.enabled or grade.strength==0:return frame
    if stage not in ('technical','creative','final'):raise ValueError('Unknown color stage')
    stack=grade.vnext
    if stack is None:raise ValueError('Missing VNext stack')
    masks=local_masks or []
    if stack.locals and stage=='final' and len(masks)!=len(stack.locals):
        raise ValueError('Local color requires verified source-time masks; cannot silently bypass')
    original=frame[...,::-1].astype(np.float32)/255
    normalized=normalize(original,grade.profile)
    base=technical(normalized,stack.technical)
    if stage=='technical':result=base
    else:
        baseline_lab=to_lab(base);look=creative(baseline_lab,stack.creative)
        if stack.development is not None:
            from .look_development import develop
            look=develop(look,stack.development)
        if stage=='final':
            # Every region correction is based on the same creative result.
            # Normalized overlaps are order-independent, never double-strength.
            delta=np.zeros_like(look);weights=np.zeros(look.shape[:2],np.float32)
            for op,mask in zip(stack.locals,masks):
                if mask.shape!=frame.shape[:2] or not np.isfinite(mask).all() or mask.min()<0 or mask.max()>1:
                    raise ValueError('Invalid local color alpha')
                a=mask if op.side=='inside' else 1-mask
                corrected=look.copy()
                corrected[...,1:]=look[...,1:]*(1-op.preserve_chroma)+baseline_lab[...,1:]*op.preserve_chroma
                corrected[...,1:] *= 1+op.chroma
                # Display-light exposure preserves local texture and chromaticity.
                # Taper local lift into existing white headroom instead of clipping
                # a white shirt/shine while lifting the shaded subject. Monotone
                # for the admitted +/- .5 EV interval; black/white remain fixed.
                L=corrected[...,0]
                corrected[...,0]=L+(np.float32(2**(op.exposure_ev/3))-1)*L*(1-np.clip(L,0,1)**4)
                corrected[...,2]+=op.warmth*4*baseline_lab[...,0]*(1-baseline_lab[...,0])
                delta+=(corrected-look)*a[...,None];weights+=a
            look+=delta/np.maximum(1,weights)[...,None]
        from .look_development import is_identity
        room=0 if is_identity(stack.development) else stack.development.amount
        result=from_lab(look,headroom=room)
    result=original*(1-grade.strength)+result*grade.strength
    output=np.round(np.clip(result,0,1)*255).astype(np.uint8)[...,::-1]
    return finish(output,grade) if stage=='final' else output

def finish(frame,grade):
    """Shared CPU spatial stage after the per-pixel grade, including OpenCL output.

    Fixed source-relative support, threshold and intensity avoid histogram pumping.
    No random grain, geometry changes, full-frame smoothing or facial retouching.
    """
    f=grade.vnext.finishing
    if not grade.enabled or not grade.strength or not f.bloom:return frame
    rgb=frame[...,::-1].astype(np.float32)/255
    linear=rgb**np.float32(2.4)
    luma=linear @ np.array([.2126,.7152,.0722],np.float32)
    knee=np.float32(f.threshold**2.4)
    weight=np.clip((luma-knee)/(1-knee),0,1)
    weight=weight*weight*(3-2*weight)
    emit=linear*weight[...,None]
    sigma=max(.5,min(frame.shape[:2])*f.radius)
    scatter=cv2.GaussianBlur(emit,(0,0),sigmaX=sigma,sigmaY=sigma,borderType=cv2.BORDER_REFLECT_101)
    result=linear+f.bloom*grade.strength*scatter*(1-linear)
    return np.round(np.clip(result,0,1)**np.float32(1/2.4)*255).astype(np.uint8)[...,::-1]
