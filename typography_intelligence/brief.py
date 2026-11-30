"""Source-bound creative requests for an attached reviewer; no model invocation."""
import json
import hashlib
from pathlib import Path
from pydantic import Field,field_validator
from typing import Literal
from .contracts import Strict
from editing_core.provenance import object_sha256,content_sha256,save_manifest

POLICY='creative-brief-v1'

class MotionPreference(Strict):
    rule_id:str=Field(pattern=r'^[a-z][a-z_]{2,40}$')
    library_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')

def validate_motion_preference(value,snapshot):
    preference=MotionPreference.model_validate(value).model_dump(mode='json')
    if not snapshot or preference['library_sha256']!=snapshot['sha256']:
        raise ValueError('Motion library changed; choose a direction from the current library')
    if preference['rule_id'] not in {r['id'] for r in snapshot['data']['directions']['rules']}:
        raise ValueError('Unknown preferred motion direction')
    return preference

def taste_path():
    return Path(__file__).resolve().parents[1]/'memory/CREATIVE_TASTE.md'

def taste_snapshot():
    data=taste_path().read_bytes()
    if not data or len(data)>16000:raise ValueError('Saved taste must contain 1..16000 UTF-8 bytes; review the profile or disable it for this brief')
    text=data.decode('utf8')
    return {'policy':'creative-taste-snapshot-v1','name':text.splitlines()[0].lstrip('# ').strip(),
            'source':'memory/CREATIVE_TASTE.md','sha256':hashlib.sha256(data).hexdigest(),'text':text}

def validate_taste(snapshot):
    if (not isinstance(snapshot,dict) or set(snapshot)!={'policy','name','source','sha256','text'}
            or snapshot['policy']!='creative-taste-snapshot-v1' or snapshot['source']!='memory/CREATIVE_TASTE.md'
            or not isinstance(snapshot['text'],str) or not 0<len(snapshot['text'].encode('utf8'))<=16000
            or hashlib.sha256(snapshot['text'].encode('utf8')).hexdigest()!=snapshot['sha256']):
        raise ValueError('Saved taste snapshot changed; prepare the brief again')

class CreativeBrief(Strict):
    treatment:Literal['poetry','reflection','chosen_words','verified_song_line']='chosen_words'
    desired_feeling:str=Field(min_length=1,max_length=240)
    audience:str=Field(min_length=1,max_length=240)
    scene_notes:str=Field(min_length=1,max_length=1800)
    music_notes:str=Field(min_length=1,max_length=1000)
    wording_notes:str=Field(default='',max_length=800)

    @field_validator('desired_feeling','audience','scene_notes','music_notes')
    @classmethod
    def meaningful(cls,value):
        if not value.strip():raise ValueError('Describe the creative direction using nonempty words')
        return value.strip()

def _path(store,job_id,brief_id):
    if len(brief_id)!=64 or any(c not in '0123456789abcdef' for c in brief_id):raise ValueError('Invalid creative brief identity')
    return store.path(job_id)/'briefs'/(brief_id+'.json')

def _evidence(store,job):
    if 'native_review' not in job:raise ValueError('Prepare native scene evidence before requesting creative words')
    rows=job['frames']
    if not rows:raise ValueError('Creative review needs actual picture evidence')
    for row in rows:
        if row['file']!=f"{row['index']:06d}.png":raise ValueError('Invalid creative evidence image')
        if content_sha256(store.path(job['job_id'])/row['file'])!=row['sha256']:raise ValueError('Creative evidence image changed')
    return object_sha256(rows)

def prepare(state,store,job_id,raw_brief,*,use_saved_taste=True,motion_preference=None):
    job=store.current(state,job_id);brief=CreativeBrief.model_validate(raw_brief)
    descriptor={'policy':POLICY,'job_id':job_id,'brief':brief.model_dump(mode='json'),
                'evidence_sha256':_evidence(store,job)}
    if not isinstance(use_saved_taste,bool):raise ValueError('Choose whether to use the saved taste explicitly')
    if use_saved_taste:descriptor['taste']=taste_snapshot()
    from .motion_rules import snapshot as motion_snapshot
    descriptor['motion_rules']=motion_snapshot()
    if motion_preference is not None:
        descriptor['motion_preference']=validate_motion_preference(motion_preference,descriptor['motion_rules'])
    identity=object_sha256(descriptor)
    save_manifest(_path(store,job_id,identity),descriptor|{'brief_id':identity})
    return current(state,store,job_id,identity)

def current(state,store,job_id,brief_id):
    job=store.current(state,job_id)
    raw=json.loads(_path(store,job_id,brief_id).read_text(encoding='utf8'))
    descriptor={key:raw[key] for key in ('policy','job_id','brief','evidence_sha256')}
    if 'taste' in raw:
        validate_taste(raw['taste']);descriptor['taste']=raw['taste']
    if 'motion_rules' in raw:
        from .motion_rules import validate_snapshot
        validate_snapshot(raw['motion_rules']);descriptor['motion_rules']=raw['motion_rules']
    if 'motion_preference' in raw:
        descriptor['motion_preference']=validate_motion_preference(raw['motion_preference'],raw.get('motion_rules'))
    if (raw.get('brief_id')!=brief_id or object_sha256(descriptor)!=brief_id
            or raw['policy']!=POLICY or raw['job_id']!=job_id):
        raise ValueError('Creative brief changed; prepare it again')
    brief=CreativeBrief.model_validate(raw['brief'])
    if raw['evidence_sha256']!=_evidence(store,job):raise ValueError('Creative evidence inventory changed')
    # A compact entry point, not a claim that nine stills qualify continuous action.
    rows=job['frames'];count=min(9,len(rows))
    indices=sorted({round(i*(len(rows)-1)/max(1,count-1)) for i in range(count)})
    samples=[{'index':rows[i]['index'],'time_us':rows[i]['time_us'],
              'url':f"/api/typography/jobs/{job_id}/frames/{rows[i]['index']}"} for i in indices]
    public={'brief_id':brief_id,'job_id':job_id,'revision':state['revision'],'brief':brief.model_dump(mode='json'),'taste':raw.get('taste'),'motion_rules':raw.get('motion_rules'),'motion_preference':raw.get('motion_preference'),
            'language':job['language'],'intervals':job['intervals'],'samples':samples,'frame_count':len(rows),
            'status':'awaiting_attached_review','provider_invoked':False,
            'request_url':f'/api/typography/jobs/{job_id}/briefs/{brief_id}',
            'job_url':f'/api/typography/jobs/{job_id}',
            'editor_url':f'/static/typography.html?job_id={job_id}&brief_id={brief_id}'}
    public['review_request']=_request(public)
    return public

def validate_intent(packet,intent):
    for name in ('treatment','desired_feeling'):
        if getattr(intent,name)!=packet['brief'][name]:
            raise ValueError('Creative response differs from the requested treatment or feeling; prepare the revised brief')

def _request(packet):
    brief=packet['brief']
    from .motion_rules import request_lines
    return '\n'.join([
        'NEPTUNE CREATIVE WORDS REVIEW — attached reviewer requested; not an automatic generation result.',
        f"Job: {packet['job_id']} | Revision: {packet['revision']} | Brief: {packet['brief_id']}",
        f"Open this request on the same Neptune server: {packet['request_url']}",
        f"Full native evidence inventory: {packet['job_url']} ({packet['frame_count']} frames)",
        f"Language: {packet['language']} | Output windows (microseconds): {json.dumps(packet['intervals'])}",
        *(['SAVED USER TASTE — guidance; the specific brief below takes precedence.',
            f"{packet['taste']['name']} | SHA256: {packet['taste']['sha256']}",packet['taste']['text'],
            '--- END SAVED TASTE ---'] if packet.get('taste') else ['No saved taste included in this request.']),
        *(request_lines(packet['motion_rules']) if packet.get('motion_rules') else []),
        'USER DIRECTION (intent, not verified observations or factual/lyric approval):',
        *[f'{name}: {value}' for name,value in brief.items()],
        '--- END USER DIRECTION ---',
        *([f"PREFERRED MOTION DIRECTION: {packet['motion_preference']['rule_id']} | library {packet['motion_preference']['library_sha256']}",
           'Use this preference to guide alternatives. If purpose, reading time or picture protection conflicts, explain the trade-off and propose a safer alternative; do not apply motion automatically.'] if packet.get('motion_preference') else []),
        'Inspect the actual source evidence. The following samples are an entry point, not continuous-motion proof:',
        *[f"Frame {row['index']} at {row['time_us']} us: {row['url']}" for row in packet['samples']],
        'Propose distinct scene-specific wording and presentation choices plus no added text. '
        'Explain why each line belongs to this moment, hierarchy, placement, entry, reading hold, exit and trade-offs.',
        'Separate visible observations, intended editorial meaning and uncertainty. Do not infer actual personal feelings, '
        'identity or causality from appearance. Preserve existing/manual text and protected subjects.',
        'Use original nonfactual words, existing approved verbatim facts, or exact verified lyric/source/audio contracts. '
        'No invented song words, track recognition, rights clearance, listening, beat/chorus or emotional certainty.',
        'Inspect moving and audible evidence when available; disclose missing evidence. A picture-only connector cannot hear music.',
        'Use the existing Type Review/explore/art-direction comparison workflow, inspect its native drafts, then publish '
        f"via POST /api/typography/delivery/publish with expected_revision={packet['revision']}, "
        f"brief_id={packet['brief_id']}, review and intent. Match the requested treatment and desired_feeling exactly; "
        'supply scene_reading and music_relationship from the actual review, with limitations.',
        'Return the resulting delivery editor URL. Do not apply text automatically; the user chooses or rewrites, '
        'reviews native motion/audio, then uses the normal guarded apply flow.',
    ])
