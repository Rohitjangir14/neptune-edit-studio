"""Scopes of the final eight-bit RGB preview, not source camera/encoder codes.

All pixels participate. Y'/Cb/Cr use BT.709-6 coefficients on the renderer's
encoded RGB code values. No transfer conversion, legal-range clipping, hidden
sampling or HDR qualification is performed here. Count plots use log density.
"""
import base64
import cv2
import numpy as np

VERSION='preview-rgb8-scopes-1'
KR,KG,KB=.2126,.7152,.0722


def scope_counts(bgr,columns=256):
    if not isinstance(bgr,np.ndarray) or bgr.dtype!=np.uint8 or bgr.ndim!=3 or bgr.shape[2]!=3 or not bgr.size:
        raise ValueError('Preview scopes require a nonempty three-channel uint8 BGR frame')
    if isinstance(columns,bool) or not isinstance(columns,int) or not 16<=columns<=512:
        raise ValueError('Scope columns must be16..512')
    height,width=bgr.shape[:2];rgb8=bgr[...,::-1];rgb=rgb8.astype(np.float64)/255
    red,green,blue=np.moveaxis(rgb,-1,0);luma=KR*red+KG*green+KB*blue
    cb=(blue-luma)/1.8556;cr=(red-luma)/1.5748
    x=np.broadcast_to(np.arange(width,dtype=np.int64)*columns//width,(height,width))
    def wave(values):
        y=np.rint((1-values)*255).astype(np.int64)
        return np.bincount((y*columns+x).ravel(),minlength=256*columns).reshape(256,columns)
    y=np.rint((.5-cr)*255).astype(np.int64);vx=np.rint((cb+.5)*255).astype(np.int64)
    # Only floating roundoff can reach one bin beyond the admitted RGB cube.
    y=np.clip(y,0,255);vx=np.clip(vx,0,255)
    vector=np.bincount((y*256+vx).ravel(),minlength=256*256).reshape(256,256)
    return {'waveform':wave(luma),'parade':[wave(channel) for channel in (red,green,blue)],
            'vectorscope':vector,'statistics':{
                'pixels':width*height,'width':width,'height':height,
                'luma_percentiles_code':np.percentile(luma*255,[0,1,10,50,90,99,100]).tolist(),
                'rgb_min_code':np.min(rgb8,axis=(0,1)).tolist(),
                'rgb_max_code':np.max(rgb8,axis=(0,1)).tolist(),
                'rgb_zero_fraction':np.mean(rgb==0,axis=(0,1)).tolist(),
                'rgb_255_fraction':np.mean(rgb==1,axis=(0,1)).tolist()}}


def _png(rgb):
    ok,data=cv2.imencode('.png',rgb[...,::-1])
    if not ok:raise ValueError('Could not encode scope density')
    return 'data:image/png;base64,'+base64.b64encode(data).decode('ascii')


def preview_scopes(bgr):
    values=scope_counts(bgr)
    def density(counts):
        peak=int(counts.max())
        return np.rint(np.log1p(counts)/np.log1p(max(1,peak))*255).astype(np.uint8)
    wave=density(values['waveform']);vector=density(values['vectorscope'])
    plots={'waveform':_png(np.repeat(wave[...,None],3,axis=2)),
           'vectorscope':_png(np.repeat(vector[...,None],3,axis=2))}
    channels=[]
    for index,counts in enumerate(values['parade']):
        channel=np.zeros((*counts.shape,3),np.uint8);channel[...,index]=density(counts);channels.append(channel)
    plots['parade']=_png(np.concatenate(channels,axis=1))
    targets=[]
    for label,(r,g,b) in [('R',(1,0,0)),('Y',(1,1,0)),('G',(0,1,0)),('C',(0,1,1)),('B',(0,0,1)),('M',(1,0,1))]:
        y=KR*r+KG*g+KB*b
        targets.append({'label':label,'cb':(b-y)/1.8556,'cr':(r-y)/1.5748})
    return {'version':VERSION,'signal':{
        'view':'final rendered composition preview','channels':'encoded RGB preview codes',
        'bit_depth':8,'range':'full RGB 0..255','matrix':'BT.709 coefficients on preview RGB',
        'luma_coefficients':[KR,KG,KB],'chroma_divisors':[1.8556,1.5748],
        'density':'log1p of complete pixel counts, individually normalized per plot/channel',
        'waveform_axes':'horizontal image position; vertical Y\u2032 from 0 to 1',
        'vector_axes':'horizontal Cb, vertical Cr; both -0.5..0.5',
        'qualification':'Preview RGB code analysis; not native camera codes, encoded YUV legal-range measurement or HDR qualification'},
        'statistics':values['statistics'],'plots':plots,'vector_targets_100_percent_rgb':targets}
