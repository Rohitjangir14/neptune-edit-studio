"""Exact rendered alternatives and explicit creative preference, above the editor.

The attached agent supplies taste and semantic judgement. These contracts verify
what was compared; they deliberately do not pretend to measure originality.
"""
import json,os,tempfile
from pathlib import Path
from typing import Literal
import cv2,numpy as np
from pydantic import Field
from .contracts import Strict
from .rendering import render
from editing_core.composition import alpha_over
from editing_core.provenance import object_sha256,content_sha256,save_manifest

class Concept(Strict):
    alternative_id:str=Field(min_length=1,max_length=80)
    candidate_sha256:str=Field(pattern=r'^[0-9a-f]{64}$')
    inspected_frame_indices:list[int]=Field(min_length=1,max_length=12)
    creative_idea:str=Field(min_length=20,max_length=1000)
    viewer_feeling:str=Field(min_length=10,max_length=500)
    dominant:Literal['subject','text','environment','product','graphic_structure']
    visual_character:str=Field(min_length=20,max_length=800)
    image_relationship:str=Field(min_length=20,max_length=1000)
    line_breaks:str=Field(min_length=10,max_length=800)
    color_relationship:str=Field(min_length=10,max_length=800)
    graphic_language:str=Field(min_length=10,max_length=800)
    polish:str=Field(min_length=10,max_length=800)
    context_specificity:str=Field(min_length=20,max_length=1000)
    tradeoff:str=Field(min_length=20,max_length=1000)

class Contrast(Strict):
    first:str
    second:str
    kind:Literal['different_idea','refinement']
    distinction:str=Field(min_length=30,max_length=1200)

class Window(Strict):
    start_us:int=Field(ge=0)
    end_us:int=Field(gt=0)
    preference:list[str]=Field(min_length=1,max_length=20)
    comparisons:list[Contrast]=Field(default_factory=list,max_length=190)
    why_this_order:str=Field(min_length=30,max_length=1500)
    why_not_simpler:str=Field(min_length=20,max_length=1000)
    why_not_no_text:str=Field(min_length=20,max_length=1000)

class ArtDirection(Strict):
    exploration_id:str=Field(pattern=r'^[0-9a-f]{64}$')
    concepts:list[Concept]=Field(default_factory=list,max_length=20)
    windows:list[Window]=Field(min_length=1,max_length=8)

def candidate_key(alt):
    # Copy classification and grounding are also part of the reviewed candidate.
    return object_sha256({k:alt.model_dump(mode='json')[k] for k in
        ('alternative_id','start_us','end_us','design','copy_kind','grounding')})

def implementation_key():
    root=Path(__file__).resolve().parent
    files=list(root.glob('*.py'))+list((root/'fonts').glob('*'))
    files += [root.parent/'editing_core/composition.py',root.parent/'editing_core/api.py',root.parent/'performance_pipeline/native_review.py']
    return object_sha256({str(p.relative_to(root.parent)):content_sha256(p)
                          for p in sorted(files) if p.is_file()})

def exploration_path(store,job_id,exploration_id):
    if len(exploration_id)!=64 or any(c not in '0123456789abcdef' for c in exploration_id):
        raise ValueError('Invalid design exploration id')
    return store.path(job_id)/'explorations'/exploration_id

def prepare_exploration(state,store,review):
    """Readonly project operation. Uses canonical picture evidence and alpha-over.

    Candidates are diagnostic proposals, not applied edits or approved designs.
    Every-frame safety is still mandatory at plan time.
    """
    job=store.current(state,review.job_id)
    ids=[a.alternative_id for a in review.alternatives]
    if len(set(ids))!=len(ids):raise ValueError('Duplicate alternatives')
    descriptor={'policy':'art-direction-v1','job_id':review.job_id,
        'implementation':implementation_key(),
        'candidates':{a.alternative_id:candidate_key(a) for a in review.alternatives}}
    eid=object_sha256(descriptor);directory=exploration_path(store,review.job_id,eid)
    if (directory/'packet.json').exists():
        return load_exploration(state,store,review.job_id,eid)
    directory.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.explore_',dir=directory.parent) as temp:
        staging=Path(temp);entries=[]
        for n,alt in enumerate(review.alternatives):
            if not any(a<=alt.start_us and alt.end_us<=b for a,b in job['intervals']):
                raise ValueError('Candidate lies outside source-reviewed window')
            rows=[f for f in job['frames'] if alt.start_us<=f['time_us']<alt.end_us]
            if not rows:raise ValueError('No source frames for candidate')
            phases=alt.design.choreography if alt.design else []
            arrive=max((p.phase.arrive for p in phases),default=.15)
            depart=min((p.phase.depart for p in phases),default=.9)
            fractions=[arrive/2,(arrive+depart)/2,(depart+1)/2]
            samples=[]
            for label,fraction in zip(('entry','hold','exit'),fractions):
                stamp=alt.start_us+round(fraction*(alt.end_us-alt.start_us))
                row=min(rows,key=lambda f:(abs(f['time_us']-stamp),f['index']))
                source=store.path(review.job_id)/row['file']
                if content_sha256(source)!=row['sha256']:raise ValueError('Source review image changed')
                bgr=cv2.imread(str(source))
                if bgr is None:raise ValueError('Source review image unavailable')
                h,w=bgr.shape[:2];rgba=np.dstack([bgr[...,::-1],np.full((h,w),255,np.uint8)])
                if alt.design:
                    rgba=alpha_over(rgba,render(alt.design.model_dump(mode='json'),w,h,
                        row['time_us']-alt.start_us,alt.end_us-alt.start_us))
                file=f'{n:02d}_{label}.png'
                if not cv2.imwrite(str(staging/file),rgba[...,:3][...,::-1]):raise OSError('Failed to save candidate frame')
                samples.append({'phase':label,'index':row['index'],'time_us':row['time_us'],
                    'file':file,'sha256':content_sha256(staging/file),
                    'url':f'/api/typography/jobs/{review.job_id}/explorations/{eid}/images/{file}'})
            entries.append({'alternative_id':alt.alternative_id,'candidate_sha256':candidate_key(alt),'samples':samples})
        store.current(state,review.job_id)
        packet={**descriptor,'exploration_id':eid,'entries':entries,
            'status':'diagnostic_only; safety and human design review pending'}
        save_manifest(staging/'packet.json',packet)
        try:os.rename(staging,directory)
        except FileExistsError:return load_exploration(state,store,review.job_id,eid)
    return packet

def load_exploration(state,store,job_id,eid):
    store.current(state,job_id);directory=exploration_path(store,job_id,eid)
    packet=json.loads((directory/'packet.json').read_text(encoding='utf-8'))
    descriptor={k:packet[k] for k in ('policy','job_id','implementation','candidates')}
    if object_sha256(descriptor)!=eid or packet['job_id']!=job_id or packet['implementation']!=implementation_key():
        raise ValueError('Stale or changed design exploration')
    if {e['alternative_id']:e['candidate_sha256'] for e in packet['entries']}!=packet['candidates']:
        raise ValueError('Changed exploration candidate inventory')
    for entry in packet['entries']:
        for row in entry['samples']:
            if Path(row['file']).name!=row['file'] or not row['file'].endswith('.png'):
                raise ValueError('Invalid exploration image path')
            if content_sha256(directory/row['file'])!=row['sha256']:raise ValueError('Exploration image changed')
    return packet

def structural_key(alt):
    """A font/color/motion swap alone is not evidence of a different concept."""
    d=alt.design
    return object_sha256({'text':d.text,'box':d.box.model_dump(),'align':d.align,
        'graphics':[(g.kind,g.box.model_dump()) for g in d.graphics]})

def validate_direction(state,store,review):
    direction=review.art_direction
    if direction is None:return None
    packet=load_exploration(state,store,review.job_id,direction.exploration_id)
    by_id={a.alternative_id:a for a in review.alternatives}
    if packet['candidates']!={k:candidate_key(a) for k,a in by_id.items()}:
        raise ValueError('Critique is stale: candidate copy, design, interval or grounding changed')
    concepts={c.alternative_id:c for c in direction.concepts}
    text_ids={k for k,a in by_id.items() if a.design}
    if len(concepts)!=len(direction.concepts) or set(concepts)!=text_ids:
        raise ValueError('Critique every text concept exactly once')
    entries={e['alternative_id']:e for e in packet['entries']}
    for key,concept in concepts.items():
        if concept.candidate_sha256!=candidate_key(by_id[key]):raise ValueError('Critique design fingerprint changed')
        expected={s['index'] for s in entries[key]['samples']}
        if set(concept.inspected_frame_indices)!=expected:
            raise ValueError('Inspect exact candidate entry, hold and exit frames')
    groups={(a.start_us,a.end_us) for a in review.alternatives}
    if len(direction.windows)!=len(groups) or {(w.start_us,w.end_us) for w in direction.windows}!=groups:
        raise ValueError('Review every alternative window exactly once')
    ranks={};omissions={}
    for window in direction.windows:
        ids={k for k,a in by_id.items() if (a.start_us,a.end_us)==(window.start_us,window.end_us)}
        if len(window.preference)!=len(ids) or set(window.preference)!=ids:
            raise ValueError('Preference must cover every candidate and omission exactly once')
        omit=[key for key in ids if by_id[key].design is None]
        if len(omit)!=1:raise ValueError('Each creative window requires exactly one no-text option')
        distinct=False;compared=set()
        for comparison in window.comparisons:
            x,y=comparison.first,comparison.second
            if x==y or not {x,y}<=ids or not by_id[x].design or not by_id[y].design:
                raise ValueError('Compare two different text alternatives in the same window')
            compared.update((x,y))
            if comparison.kind=='different_idea':
                if structural_key(by_id[x])==structural_key(by_id[y]):
                    raise ValueError('Font, color or motion variants alone do not establish a different idea')
                if concepts[x].creative_idea.strip().casefold()==concepts[y].creative_idea.strip().casefold():
                    raise ValueError('Repeated creative idea is a refinement, not exploration')
                distinct=True
        if text_ids.intersection(ids) and (not distinct or compared!={key for key in ids if by_id[key].design}):
            raise ValueError('Compare every text candidate and at least two distinct creative ideas')
        ranks.update({key:n for n,key in enumerate(window.preference)})
        omissions.update({key:min(window.preference.index(o) for o in omit) for key in ids})
    return {'ranks':ranks,'omissions':omissions,'exploration_id':direction.exploration_id,
        'judgement':'attached-agent comparative critique; human visual acceptance pending',
        'windows':[w.model_dump(mode='json') for w in direction.windows],
        'concepts':[c.model_dump(mode='json') for c in direction.concepts]}
