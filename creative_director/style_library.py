"""Research knowledge for the existing Director; never an executable LUT/preset."""
from functools import lru_cache
import json
from pathlib import Path
from editing_core.provenance import object_sha256

ROOT=Path(__file__).resolve().parents[1]
LIBRARY=ROOT/'docs/NEPTUNE_CREATIVE_STYLE_LIBRARY.json'
SOURCES=ROOT/'docs/NEPTUNE_CREATIVE_STYLE_SOURCES.json'
UNQUALIFIED=('video_through_text','text_mask_zoom_through','optical_flow_morph',
             'automatic_pose_alignment','calibrated_film_emulation','grain','bloom','halation','high_depth_hdr')

def _read(path):
    data=path.read_bytes()
    if len(data)>1024*1024:raise ValueError('Style knowledge exceeds its bounded size')
    return data.decode('utf-8')

@lru_cache(maxsize=2)
def _validated(library_text,source_text):
    library=json.loads(library_text);sources=json.loads(source_text)['sources']
    dimensions=library['dimensions'];styles=library['styles'];ids=set()
    references={s['id'] for s in sources}
    if len(dimensions)!=18 or len(set(dimensions))!=18 or not 1<=len(styles)<=100:
        raise ValueError('Invalid style knowledge dimensions or count')
    for style in styles:
        if style['style_id'] in ids:raise ValueError('Duplicate style identity')
        ids.add(style['style_id'])
        if set(style['dimensions'])!=set(dimensions) or not all(style['dimensions'].values()):
            raise ValueError('Incomplete style knowledge')
        if not set(style['dimensions']['reference_examples'])<=references:raise ValueError('Unknown style reference')
        if style['status']!='DESIGN_HYPOTHESIS_NOT_A_QUALIFIED_PRESET':raise ValueError('Unqualified style status')
    return {'version':library['schema_version'],'styles':styles,'sources':sources,
            'fingerprint':object_sha256({'library':library,'sources':sources})}

def knowledge():
    # Return detached data; neither callers nor cached runs may modify the authority.
    import copy
    return copy.deepcopy(_validated(_read(LIBRARY),_read(SOURCES)))

def catalogue():
    data=knowledge()
    return {'version':data['version'],'fingerprint':data['fingerprint'],
            'styles':[{k:s[k] for k in ('style_id','name','family')} for s in data['styles']],
            'unqualified_effects':list(UNQUALIFIED),'max_recommendations':3,
            'scope':'Reviewed direction and editable existing finishing controls; no automatic creative understanding',
            'limits':{'sources':12,'shots':24,'seconds':60,'model_calls':0}}
