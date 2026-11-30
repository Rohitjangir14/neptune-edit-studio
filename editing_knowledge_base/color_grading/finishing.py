"""One shared finishing transform: fitted luminance curve and hue density.

Analysis fits parameters once. Rendering is deterministic and entirely local;
no per-frame auto-exposure, temporal pumping, or alternate export renderer.
"""
import numpy as np

def smoothstep(lo, hi, value):
    x=np.clip((value-lo)/(hi-lo),0,1)
    return x*x*(3-2*x)

def compress_gamut(rgb):
    """Preserve luminance and hue by compressing chroma toward the neutral axis."""
    y=np.clip(rgb @ np.array([.2126,.7152,.0722],dtype=np.float32),0,1)[...,None]
    c=rgb-y
    positive=np.where(c>0,(1-y)/np.maximum(c,1e-7),1.)
    negative=np.where(c<0,y/np.maximum(-c,1e-7),1.)
    scale=np.minimum(1,np.minimum(positive,negative).min(-1,keepdims=True))
    return np.clip(y+c*scale,0,1)

def tone_foundation(rgb, finish):
    if finish.recovery==0 and finish.chroma_recovery==1: return rgb
    # Monotonic piecewise Hermite curve (harmonic-mean slopes). Endpoints,
    # middle gray, and highlight anchor are explicit and editable.
    xs=np.array([0,max(.001,finish.black_anchor),finish.mid_anchor,
                 min(.999,finish.white_anchor),1.],dtype=np.float32)
    ys=np.array([0,.025,.48,.96,1.],dtype=np.float32)
    sec=np.diff(ys)/np.diff(xs); slopes=np.empty(5,dtype=np.float32)
    slopes[0]=sec[0];slopes[-1]=sec[-1]
    slopes[1:-1]=2*sec[:-1]*sec[1:]/(sec[:-1]+sec[1:])
    y=rgb @ np.array([.2126,.7152,.0722],dtype=np.float32)
    idx=np.clip(np.searchsorted(xs,y,side='right')-1,0,3)
    h=xs[idx+1]-xs[idx];t=np.clip((y-xs[idx])/h,0,1)
    mapped=(2*t**3-3*t*t+1)*ys[idx]+(t**3-2*t*t+t)*h*slopes[idx]+(-2*t**3+3*t*t)*ys[idx+1]+(t**3-t*t)*h*slopes[idx+1]
    mapped=y+(mapped-y)*finish.recovery
    # Luminance and chroma are recovered independently. Multiplying all RGB by
    # the luma ratio erased the already weak color signal in lifted shadows.
    # Retain hue, bound the gain, and compress gamut rather than clipping RGB.
    chroma=(rgb-y[...,None])*finish.chroma_recovery
    return compress_gamut(mapped[...,None]+chroma)

def selective_finish(rgb, finish, skin_mask):
    if not (finish.red_density or finish.green_density or finish.skin_warmth): return rgb
    r,g,b=rgb[...,0],rgb[...,1],rgb[...,2]
    chroma=rgb.max(-1)-rgb.min(-1); saturation=chroma/np.maximum(rgb.max(-1),1e-6)
    red=smoothstep(.04,.18,r-g)*smoothstep(.015,.10,r-b)*smoothstep(.16,.38,saturation)
    green=smoothstep(.008,.08,g-r)*smoothstep(.02,.12,g-b)
    skin=skin_mask[...,0]
    red*=1-skin;green*=1-skin
    weight=finish.red_density*red+finish.green_density*green
    y=rgb @ np.array([.2126,.7152,.0722],dtype=np.float32)
    # Rich color becomes slightly denser rather than bright/neon. Chroma
    # expansion is hue-selective and gamut-constrained, never global clipping.
    result=y[...,None]+(rgb-y[...,None])*(1+.65*weight[...,None])
    result*=np.exp(-.12*weight[...,None])
    # Tiny complexion warmth, independent of clothing density and LUT strength.
    result+=skin_mask*finish.skin_warmth*np.array([.014,.004,-.012],dtype=np.float32)
    return compress_gamut(result)
