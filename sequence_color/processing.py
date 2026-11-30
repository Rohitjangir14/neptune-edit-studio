"""Single per-shot SDR processing function, shared by analysis and canonical rendering.
Decoded BGR is full-range RGB. Never expand limited YUV range a second time.
Creative controls operate on display-referred Rec.709 signal; not an ACES implementation.
"""
import numpy as np
from core_contracts import ColorTransfer,ColorPrimaries
from editing_knowledge_base.color_grading.color_engine import eotf_to_linear,oetf_rec709,convert_source_primaries_to_709
from .contracts import Grade
W=np.array([.2126,.7152,.0722],np.float32)
def normalize(rgb,profile):
 if profile.transfer not in (ColorTransfer.BT709,ColorTransfer.BT601,ColorTransfer.SRGB,ColorTransfer.UNSPECIFIED):raise ValueError('Sequence Color V1 requires SDR source normalization; HDR/log is unsupported')
 if profile.primaries not in (ColorPrimaries.BT709,ColorPrimaries.BT601_NTSC,ColorPrimaries.BT601_PAL,ColorPrimaries.SRGB,ColorPrimaries.UNSPECIFIED):raise ValueError('Unsupported sequence source gamut')
 if profile.transfer in (ColorTransfer.BT709,ColorTransfer.UNSPECIFIED) and profile.primaries in (ColorPrimaries.BT709,ColorPrimaries.UNSPECIFIED):return rgb.copy()
 linear=eotf_to_linear(rgb,profile.transfer);linear=convert_source_primaries_to_709(linear,profile.primaries)
 return oetf_rec709(np.maximum(0,linear))
def process(frame,grade,local_masks=None):
 g=grade if isinstance(grade,Grade) else Grade.model_validate(grade)
 if not g.enabled or g.strength==0:return frame
 if g.vnext is not None:
  from color_vnext.processing import process as process_vnext
  return process_vnext(frame,g,local_masks)
 original=frame[...,::-1].astype(np.float32)/255
 rgb=normalize(original,g.profile)
 # Primary correction in linear signal-light coordinates, followed by SDR encoding.
 if g.exposure or g.balance_r!=1 or g.balance_b!=1:
  linear=eotf_to_linear(rgb,ColorTransfer.BT709)*np.float32(2**g.exposure)
  linear*=np.array([g.balance_r,1,g.balance_b],np.float32)
  # Per-pixel max-channel shoulder keeps colored stage-light hue ratios.
  peak=linear.max(axis=2,keepdims=True);roll=np.where(peak>.75,.75+.25*(1-np.exp(-np.maximum(0,peak-.75)/.25)),peak)
  linear*=np.divide(roll,peak,out=np.ones_like(peak),where=peak>1e-7)
  rgb=oetf_rec709(linear)
 # Shared bounded range recovery, not per-frame histogram normalization.
 if g.range_black or g.range_white!=1:
  rgb=np.maximum(0,(rgb-g.range_black)/(g.range_white-g.range_black))
  peak=rgb.max(axis=2,keepdims=True)
  mapped=np.where(peak>.8,.8+.2*(1-np.exp(-np.maximum(0,peak-.8)/.2)),peak)
  rgb*=np.divide(mapped,peak,out=np.ones_like(peak),where=peak>1e-7)
 y=rgb@W
 # Bounded luma-only shaping preserves chromatic relationships and endpoints.
 target=np.maximum(0,y-g.black*(1-y)**3)
 target=target+g.contrast*target*(1-target)*(target-.42)
 target=target+g.midtone*4*target*(1-target)*(1-rgb.max(axis=2)**4)
 ratio=np.divide(target,y,out=np.ones_like(y),where=y>1e-6)
 rgb*=ratio[...,None]
 peak=rgb.max(axis=2,keepdims=True);sat=(peak-rgb.min(axis=2,keepdims=True))/np.maximum(peak,.001)
 # Increase quiet colors, never boost already saturated lasers or LEDs.
 chroma=rgb-(rgb@W)[...,None]
 skinlike=(rgb[...,0]>rgb[...,1])&(rgb[...,1]>rgb[...,2])&(sat[...,0]>.12)&(sat[...,0]<.65)
 boost=g.richness*(1-sat)**2*(1-.65*skinlike[...,None])
 rgb+=chroma*boost
 # Very subtle low-chroma shadow tint, vanishing at true black.
 shade=g.shadow_tone*np.clip((.25-y)/.25,0,1)*(1-sat[...,0])**2*np.clip(y/.04,0,1)
 rgb+=shade[...,None]*np.array([-.25,0,.5],np.float32)
 peak=rgb.max(axis=2,keepdims=True)
 knee=.82;excess=np.maximum(0,peak-knee)
 mapped=np.where(peak>knee,knee+excess/(1+g.shoulder*excess/ (1-knee)),peak)
 rgb*=np.divide(mapped,peak,out=np.ones_like(peak),where=peak>1e-7)
 # Gamut compression toward luminance, not independent channel clipping.
 lum=np.clip(rgb@W,0,1)[...,None];delta=rgb-lum
 upper=np.min(np.where(delta>1e-7,(1-lum)/np.maximum(delta,1e-7),1),axis=2,keepdims=True)
 lower=np.min(np.where(delta< -1e-7,lum/np.maximum(-delta,1e-7),1),axis=2,keepdims=True)
 rgb=lum+delta*np.minimum(1,np.minimum(upper,lower))
 rgb=original*(1-g.strength)+rgb*g.strength
 return np.round(np.clip(rgb,0,1)*255).astype(np.uint8)[...,::-1]
