"""Deterministic smooth SDR tone/palette operator, shared CPU/OpenCL coefficients.
Fixed shot parameters and source hue qualifiers; no frame-adaptive statistics.
"""
import numpy as np

def coefficients(curve):
    xy=np.asarray(curve.knots,np.float32);x,y=xy.T;h=np.diff(x);d=np.diff(y)/h
    slopes=np.zeros(len(x),np.float32)
    for i in range(1,len(x)-1):
        w1=2*h[i]+h[i-1];w2=h[i]+2*h[i-1]
        slopes[i]=(w1+w2)/(w1/d[i-1]+w2/d[i])
    slopes[0]=np.clip(((2*h[0]+h[1])*d[0]-h[0]*d[1])/(h[0]+h[1]),0,3*d[0])
    slopes[-1]=np.clip(((2*h[-1]+h[-2])*d[-1]-h[-1]*d[-2])/(h[-1]+h[-2]),0,3*d[-1])
    return x,y,slopes

def smooth(lo,hi,v):
    u=np.clip((v-lo)/(hi-lo),0,1);return u*u*(3-2*u)

def curve_apply(L,curve):
    x,y,m=coefficients(curve);j=np.clip(np.searchsorted(x,L,side='right')-1,0,len(x)-2)
    h=x[j+1]-x[j];t=np.clip((L-x[j])/h,0,1);t2=t*t;t3=t2*t
    return (2*t3-3*t2+1)*y[j]+(t3-2*t2+t)*h*m[j]+(-2*t3+3*t2)*y[j+1]+(t3-t2)*h*m[j+1]

def is_identity(look):
    return look is None or look.amount==0 or (all(x==y for x,y in look.curve.knots) and not look.hue_relations and all(z.a==z.b==z.chroma==z.density==0 for z in (look.shadows,look.midtones,look.highlights)))

def develop(lab,look):
    if is_identity(look):return lab
    out=lab.copy();L=lab[...,0];C=np.linalg.norm(lab[...,1:],axis=-1)
    out[...,0]=curve_apply(L,look.curve)
    s=1-smooth(.18,.55,L);h=smooth(.55,.9,L);weights=(s,1-s-h,h);window=4*L*(1-L)
    exponent=np.zeros_like(L)
    for zone,weight in zip((look.shadows,look.midtones,look.highlights),weights):
        out[...,1]+=zone.a*weight*window;out[...,2]+=zone.b*weight*window
        out[...,0]-=zone.density*weight*window;exponent+=zone.chroma*weight
    out[...,1:]*=np.exp(exponent)[...,None]
    hue=np.rad2deg(np.arctan2(lab[...,2],lab[...,1]))%360
    rotation=np.zeros_like(L);expansion=np.zeros_like(L);lift=np.zeros_like(L);total=np.zeros_like(L)
    for rel in look.hue_relations:
        dist=np.abs((hue-rel.center+180)%360-180)
        w=(1-smooth(0,rel.width,dist))*smooth(rel.chroma_floor,rel.chroma_floor*2,C)
        rotation+=np.deg2rad(rel.shift)*w;expansion+=rel.chroma*w;lift+=rel.lightness*w*window;total+=w
    denominator=np.maximum(1,total);rotation/=denominator;expansion/=denominator;lift/=denominator
    a=out[...,1].copy();b=out[...,2].copy();c=np.cos(rotation);s=np.sin(rotation);mult=np.exp(expansion)
    out[...,1]=(a*c-b*s)*mult;out[...,2]=(a*s+b*c)*mult;out[...,0]+=lift
    return lab+(out-lab)*np.float32(look.amount)

def pack(look):
    # Fixed layout appended after the existing local-operation parameters.
    if look is None:return [0,0,0]+[0]*112
    x,y,m=coefficients(look.curve);v=[0 if is_identity(look) else 1,look.amount,len(x)]
    for i in range(9):v.extend([x[i],y[i],m[i]] if i<len(x) else [1,1,0])
    for z in (look.shadows,look.midtones,look.highlights):v.extend([z.a,z.b,z.chroma,z.density])
    v.append(len(look.hue_relations))
    for i in range(12):
        r=look.hue_relations[i] if i<len(look.hue_relations) else None
        v.extend([r.center,r.width,np.deg2rad(r.shift),r.chroma,r.lightness,r.chroma_floor] if r else [0,1,0,0,0,.02])
    return v
