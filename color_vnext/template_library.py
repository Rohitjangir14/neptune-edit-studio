"""Read-only authored template catalogue over Neptune's existing native contracts."""
import copy,json,re
from functools import lru_cache
from pathlib import Path
from .look_contracts import LookDevelopment
from editing_core.provenance import object_sha256

ROOT=Path(__file__).resolve().parents[1]
CATALOGUE=ROOT/'static/creative-template-catalogue.json'
VERSION='neptune-creative-template-library-1'

@lru_cache(maxsize=2)
def _parse(raw):
    data=json.loads(raw)
    if data['version']!=VERSION or not 1<=len(data['templates'])<=200:raise ValueError('Invalid template catalogue version or size')
    sources={s['id'] for s in data['sources']}
    if len(sources)!=len(data['sources']):raise ValueError('Duplicate template source')
    if any(not s['url'].startswith('https://') for s in data['sources']):raise ValueError('Template references require HTTPS URLs')
    ids=set();recipes=set()
    for row in data['templates']:
        if not re.fullmatch('[a-z][a-z0-9_]{2,63}',row['id']) or row['id'] in ids:raise ValueError('Invalid or duplicate template identity')
        ids.add(row['id'])
        if not set(row['sources'])<=sources or not row['sources']:raise ValueError('Unknown template reference')
        if not row['use_when'] or not row['avoid_when'] or not row['adaptation_rules']:raise ValueError('Template application guidance missing')
        if row['kind']=='colour':
            value=LookDevelopment.model_validate(row['recipe']).model_dump(mode='json')
            signature=object_sha256({k:v for k,v in value.items() if k!='rationale'})
            if signature in recipes:raise ValueError('Colour recipes must be distinct')
            recipes.add(signature)
        elif row['kind'] in ('caption','motion'):
            from typography_intelligence.contracts import Typography
            value=Typography.model_validate(row['recipe']).model_dump(mode='json')
            signature=object_sha256(value)
            if signature in recipes:raise ValueError('Typography recipes must be distinct')
            recipes.add(signature)
        else:raise ValueError('Unsupported template kind')
    return data

def catalogue():
    raw=CATALOGUE.read_bytes()
    if not 0<len(raw)<=1024*1024:raise ValueError('Template catalogue exceeds bounded size')
    data=copy.deepcopy(_parse(raw))
    return dict(data,fingerprint=object_sha256(data))

def entry(template_id,expected_fingerprint=None):
    data=catalogue()
    if expected_fingerprint is not None and expected_fingerprint!=data['fingerprint']:raise ValueError('Template library changed; refresh before choosing')
    row=next((r for r in data['templates'] if r['id']==template_id),None)
    if row is None:raise ValueError('Unknown creative template')
    return row

def reference_chart(width=360,height=240):
    """Authored signal chart, clearly labelled as such by every consuming UI."""
    import numpy as np,cv2
    x=np.linspace(0,1,width,dtype=np.float32);y=np.linspace(0,1,height,dtype=np.float32)
    hsv=np.empty((height,width,3),np.float32);hsv[...,0]=x[None,:]*359;hsv[...,1]=.65
    hsv[...,2]=.12+.83*(1-y[:,None]);rgb=cv2.cvtColor(hsv,cv2.COLOR_HSV2RGB)
    rgb[-height//5:]=x[None,:,None]
    return np.round(np.clip(rgb,0,1)*255).astype('uint8')[...,::-1].copy()

def example(template_id,bypass=False):
    return _example(template_id,bypass,catalogue()['fingerprint'])

@lru_cache(maxsize=160)
def _example(template_id,bypass,fingerprint):
    import cv2
    from core_contracts import ColorSourceProfile
    from sequence_color.contracts import Grade
    from .contracts import Stack
    from .processing import process
    row=entry(template_id,fingerprint)
    if row['kind']!='colour':
        frame=type_reference(row,1500000,4000000,bypass=bypass)
        ok,png=cv2.imencode('.png',frame)
        if not ok:raise ValueError('Template example could not be encoded')
        return png.tobytes()
    frame=reference_chart()
    if not bypass:
        profile=ColorSourceProfile(primaries='bt709',transfer='bt709',matrix='bt709',color_range='full',bit_depth=8,status='TAGGED',detection_confidence=1,hdr_classification='SDR')
        grade=Grade(source_sha256='0'*64,profile=profile,vnext=Stack(development=row['recipe']))
        frame=process(frame,grade)
    ok,png=cv2.imencode('.png',frame)
    if not ok:raise ValueError('Template example could not be encoded')
    return png.tobytes()

def type_reference(row,local_us,duration_us,width=360,height=640,*,bypass=False):
    import numpy as np
    from typography_intelligence.rendering import render
    from editing_core.composition import alpha_over
    background=np.empty((height,width,4),np.uint8);background[:]=[32,33,30,255]
    if not bypass:background=alpha_over(background,render(row['recipe'],width,height,local_us,duration_us))
    return background[...,[2,1,0]].copy()

def example_implementation():
    from editing_core.provenance import content_sha256
    return object_sha256({name:content_sha256(ROOT/name) for name in ('color_vnext/template_library.py','typography_intelligence/rendering.py','typography_intelligence/choreography.py','typography_intelligence/contracts.py')})

def example_movie(template_id):
    from editing_core.provenance import content_sha256
    data=catalogue();row=entry(template_id)
    if row['kind']=='colour':raise ValueError('Colour looks use still references and the existing actual-footage review')
    folder=ROOT/'reference_library/creative_templates_20261022/examples'
    manifest=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
    if manifest['library_sha256']!=data['fingerprint'] or manifest['implementation_sha256']!=example_implementation():raise ValueError('Template examples need fresh native preparation')
    record=next((r for r in manifest['examples'] if r['template_id']==template_id),None)
    path=folder/(template_id+'.mp4')
    if not record or record['file']!=path.name or content_sha256(path)!=record['sha256']:raise ValueError('Template example bytes changed')
    return path
