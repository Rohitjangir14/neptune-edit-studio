"""Immutable SDR reference-image evidence and reviewed character adaptation.

No histogram/hue copying, video-reference analyser or semantic detector. Numeric
descriptors become taste proposals only after a user/agent selects compatible axes.
"""
from pathlib import Path
import io,json,hashlib,os,uuid
import cv2,numpy as np
from PIL import Image,ImageOps,ImageCms
from pydantic import Field
from typing import Literal
from .contracts import Strict
from .processing import to_lab
from editing_core.provenance import object_sha256,content_sha256,save_manifest

class ReferenceReview(Strict):
    reference_key:str=Field(pattern=r'^[a-f0-9]{64}$')
    image_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')
    observer:str=Field(min_length=1,max_length=200)
    role:Literal['user','visual_agent']
    assessment:str=Field(min_length=30,max_length=3000)
    axes:list[Literal['tonal_character','richness','highlight_softness']]=Field(min_length=1,max_length=3)
    amount:float=Field(default=.5,gt=0,le=1)

def describe(frame,*,srgb=False):
    rgb=frame[...,::-1].astype(np.float32)/255
    if srgb:
        linear=np.where(rgb<=.04045,rgb/12.92,((rgb+.055)/1.055)**2.4)
        rgb=np.clip(linear,0,1)**np.float32(1/2.4)
    lab=to_lab(rgb)
    L=lab[...,0];C=np.linalg.norm(lab[...,1:],axis=-1)
    return {'lightness_p10_p50_p90':np.percentile(L,[10,50,90]).tolist(),
            'chroma_median':float(np.median(C)),
            'highlight_fraction':float((L>.9).mean()),
            'interpretation':'descriptive image statistics; not scene/skin/lighting recognition'}

def ingest(data,root,*,assumed_sdr=False):
    if not data or len(data)>10*1024*1024:raise ValueError('Reference image must be 1 byte to 10 MiB')
    try:
        image=Image.open(io.BytesIO(data))
        if image.format not in ('PNG','JPEG','WEBP'):raise ValueError('Only SDR PNG/JPEG/WebP image references are supported; reference video is unavailable')
        if image.width*image.height>24_000_000:raise ValueError('Reference exceeds 24 megapixels')
        if image.mode not in ('RGB','RGBA','L'):raise ValueError('Reference needs an 8-bit SDR image; high-depth/HDR is unsupported')
        info=dict(image.info)
        if info.get('icc_profile'):
            profile=ImageCms.ImageCmsProfile(io.BytesIO(info['icc_profile']))
            name=ImageCms.getProfileName(profile).lower()
            if 'srgb' not in name:raise ValueError('Reference ICC is not verified sRGB; convert the reference to SDR sRGB first')
            interpretation='embedded_srgb_icc'
        elif not assumed_sdr:raise ValueError('Reference has no verified sRGB ICC; explicitly review the SDR sRGB assumption')
        else:interpretation='reviewed_srgb_assumption'
        if image.mode=='RGBA' and image.getextrema()[3][0]<255:raise ValueError('Use an opaque reference image; transparency has no defined scene background')
        image=ImageOps.exif_transpose(image).convert('RGB')
        image.thumbnail((640,640),Image.Resampling.LANCZOS)
        pixels=np.asarray(image)[...,::-1]
    except (OSError,Image.DecompressionBombError) as exc:raise ValueError('Invalid reference image') from exc
    identity={'original_sha256':hashlib.sha256(data).hexdigest(),'interpretation':interpretation,'policy':'reference-character-1'}
    key=object_sha256(identity);folder=Path(root)/'references'/key;folder.mkdir(parents=True,exist_ok=True)
    path=folder/'image.png'
    stage=folder/('.reference_'+uuid.uuid4().hex+'.png')
    try:
        if not cv2.imwrite(str(stage),pixels):raise OSError('Cannot publish reference')
        os.replace(stage,path)
    finally:
        if stage.exists():stage.unlink()
    record={'key':key,**identity,'image_sha256':content_sha256(path),'descriptor':describe(pixels,srgb=True),'width':pixels.shape[1],'height':pixels.shape[0]}
    record['record_sha256']=object_sha256(record);save_manifest(folder/'reference.json',record)
    return record

def load(key,root):
    if len(key)!=64 or any(c not in '0123456789abcdef' for c in key):raise ValueError('Invalid reference key')
    folder=Path(root)/'references'/key;record=json.loads((folder/'reference.json').read_text())
    digest=record.pop('record_sha256')
    if record['key']!=key or object_sha256(record)!=digest or content_sha256(folder/'image.png')!=record['image_sha256']:
        raise ValueError('Reference pixels or evidence changed')
    record['record_sha256']=digest
    return record

def adapt(state,c,review,root,resolve):
    from .director import candidate
    from .analysis import video_binding
    from sequence_color.contracts import Grade
    if c['binding']!=video_binding(state):raise ValueError('Cannot adapt a stale reference candidate')
    r=ReferenceReview.model_validate(review);ref=load(r.reference_key,root)
    if r.image_sha256!=ref['image_sha256']:raise ValueError('Reference review belongs to different pixels')
    g=Grade.model_validate(c['grade']);creative=g.vnext.creative
    stats=[describe(cv2.imread(row['technical'])) for row in c['files']]
    a=np.median([d['lightness_p10_p50_p90'] for d in stats],axis=0)
    b=np.asarray(ref['descriptor']['lightness_p10_p50_p90'])
    changes={}
    if 'tonal_character' in r.axes:
        # Preserve photographic lighting and source exposure; only bounded curve taste.
        delta=float(np.clip((b[2]-b[0])-(a[2]-a[0]),-.2,.2)*r.amount)
        creative.contrast=float(np.clip(creative.contrast+delta,0,.65));changes['contrast_delta']=delta
    if 'richness' in r.axes:
        current=float(np.median([d['chroma_median'] for d in stats]))
        delta=float(np.clip((ref['descriptor']['chroma_median']-current)*2,-.15,.15)*r.amount)
        creative.chroma=float(np.clip(creative.chroma+delta,-.25,1.2));changes['chroma_delta']=delta
    if 'highlight_softness' in r.axes:
        creative.highlight_softness=max(creative.highlight_softness,.5*r.amount)
        changes['highlight_softness']=creative.highlight_softness
    g.vnext.provenance['reference']={'record':ref,'review':r.model_dump(mode='json'),'changes':changes,
                                   'limitations':'Reviewed descriptor-assisted character proposal; no hue, skin, object or reference-video transfer'}
    return candidate(state,c['evidence'],c['observation'],c['direction'],root,resolve,grade_override=g,parent=c['key'])
