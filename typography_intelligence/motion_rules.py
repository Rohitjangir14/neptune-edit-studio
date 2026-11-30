"""Versioned research directions -> editable native proposals, never a writer."""
import copy,json
from functools import lru_cache
from pathlib import Path
from typing import Literal
from pydantic import Field
from .contracts import Strict,Motion,Typography,ParagraphMotion,Phase
from editing_core.provenance import object_sha256,content_sha256
from editing_core.caption_quality import _type_hold,type_reading_requirement

ROOT=Path(__file__).resolve().parents[1]
LIBRARY=ROOT/'docs/NEPTUNE_TYPE_MOTION_RULES_V1.json'
SOURCES=ROOT/'docs/NEPTUNE_TYPE_MOTION_SOURCES_20261022.json'
POLICY='motion-guidance-snapshot-v1'

class Direction(Strict):
    id:str=Field(pattern=r'^[a-z][a-z_]{2,40}$')
    name:str=Field(min_length=1,max_length=100)
    use_when:str=Field(min_length=10,max_length=300)
    avoid_when:str=Field(min_length=10,max_length=300)
    purposes:list[str]=Field(min_length=1,max_length=10)
    recipe:Literal['simple','paragraph_cascade']
    motion:Motion
    sources:list[str]=Field(min_length=1,max_length=10)

def _validate(data):
    if set(data)!={'directions','sources'}:raise ValueError('Invalid motion knowledge')
    library=data['directions'];sources=data['sources']
    if library['version']!='type-motion-directions-v1' or library['status']!='EDITORIAL_HYPOTHESES_REQUIRING_NATIVE_REVIEW':
        raise ValueError('Invalid motion direction version/status')
    if not 1<=len(library['rules'])<=24 or not 1<=len(library['principles'])<=16:raise ValueError('Unbounded motion directions')
    ids={s['id'] for s in sources['sources']}
    if len(ids)!=len(sources['sources']):raise ValueError('Duplicate motion source')
    if any(not s['url'].startswith('https://') for s in sources['sources']):raise ValueError('Invalid motion source URL')
    rules=[Direction.model_validate(r) for r in library['rules']]
    if len({r.id for r in rules})!=len(rules):raise ValueError('Duplicate motion direction')
    purposes={'hook','story','context','emphasis','offer','cta','fact','spoken_caption','lyric','brand'}
    for rule in rules:
        if not set(rule.sources)<=ids or not set(rule.purposes)<=purposes:raise ValueError('Unknown motion source/purpose')
    return data

@lru_cache(maxsize=2)
def _parse(directions,sources):return _validate({'directions':json.loads(directions),'sources':json.loads(sources)})

def knowledge():
    values=[]
    for path in [LIBRARY,SOURCES]:
        raw=path.read_bytes()
        if not 0<len(raw)<=65536:raise ValueError('Motion knowledge exceeds bounded size')
        values.append(raw.decode('utf8'))
    return copy.deepcopy(_parse(*values))

def snapshot():
    data=knowledge()
    return {'policy':POLICY,'data':data,'sha256':object_sha256(data),'implementation_sha256':content_sha256(__file__)}

def validate_snapshot(value):
    if (not isinstance(value,dict) or set(value)!={'policy','data','sha256','implementation_sha256'}
            or value['policy']!=POLICY or object_sha256(value['data'])!=value['sha256']):
        raise ValueError('Motion guidance snapshot changed')
    if len(json.dumps(value).encode('utf8'))>32768:raise ValueError('Motion guidance snapshot exceeds bounded size')
    _validate(value['data'])
    return value

def catalogue():
    packet=snapshot()
    examples=ROOT/'reference_library/motion_20261022/neptune_examples/manifest.json'
    available=False
    if examples.exists():
        try:
            saved=json.loads(examples.read_text(encoding='utf8'))
            available=saved.get('library_sha256')==packet['sha256'] and saved.get('implementation_sha256')==example_implementation()
        except (OSError,ValueError):pass
    return {'fingerprint':packet['sha256'],'version':packet['data']['directions']['version'],
            'status':packet['data']['directions']['status'],'rules':packet['data']['directions']['rules'],
            'principles':packet['data']['directions']['principles'],
            'unsupported_effects':packet['data']['directions']['unsupported_effects'],
            'sources':packet['data']['sources'],'examples_available':available,
            'static_support_proposals':{'option':'preserve_static_support','default':False,'requires_explicit_motion_replacement':True,
                'supported':['fade','slide','paragraph_cascade','still_fallback'],'excluded':['animated_support','weight_settle','legacy_scrim_or_rule']},
            'scope':'Reviewed native proposals; no automatic footage/music understanding or popularity score.'}

def example_implementation():
    names=['typography_intelligence/motion_rules.py','typography_intelligence/rendering.py','typography_intelligence/choreography.py','typography_intelligence/contracts.py','editing_core/caption_quality.py']
    return object_sha256({name:content_sha256(ROOT/name) for name in names})

def example_file(rule_id):
    if rule_id not in {r['id'] for r in knowledge()['directions']['rules']}:raise ValueError('Unknown motion direction')
    folder=ROOT/'reference_library/motion_20261022/neptune_examples';saved=json.loads((folder/'manifest.json').read_text(encoding='utf8'))
    if saved.get('library_sha256')!=object_sha256(knowledge()) or saved.get('implementation_sha256')!=example_implementation():
        raise ValueError('Motion examples need fresh native preparation')
    row=next((r for r in saved['examples'] if r['rule_id']==rule_id),None)
    path=folder/(rule_id+'.mp4')
    if not row or row['file']!=str(path.relative_to(ROOT)) or not path.resolve().is_relative_to(ROOT.resolve()):raise ValueError('Invalid motion example')
    if content_sha256(path)!=row['sha256']:raise ValueError('Motion example bytes changed')
    return path

def request_lines(packet):
    validate_snapshot(packet);library=packet['data']['directions']
    return ['MOTION DIRECTION LIBRARY — contextual hypotheses; the specific brief wins.',
        f"Version: {library['version']} | SHA256: {packet['sha256']}",
        *[f"- {rule['id']}: {rule['name']}. {rule['use_when']} Avoid: {rule['avoid_when']}" for rule in library['rules']],
        'Keep one motion family; protect the complete reading hold and important picture areas. Offer stillness/no text.',
        'Use GET /api/typography/motion-rules and POST /api/typography/motion-rules/propose for editable native specs. '
        'The proposal endpoint requires the current catalogue fingerprint and revision. It never applies an edit.',
        'For existing static graphic supports, explicitly choose preserve_static_support=true and replace_existing_motion=true to propose text-only fade/slide/phrase motion; supports stay exact. Animated supports and weight-settle composition abstain. Native review still applies.',
        'Inspect entry, hold and exit in the normal native exploration/movie review. Unsupported film effects are not replicas.',
        '--- END MOTION DIRECTION LIBRARY ---']

def propose(raw_design,rule_id,duration_us,*,expected_fingerprint,replace_existing_motion=False,reduced_motion=False,preserve_static_support=False):
    if type(duration_us) is not int or not 0<duration_us<=120000000:raise ValueError('Choose a positive bounded text duration')
    if any(type(value) is not bool for value in (replace_existing_motion,reduced_motion,preserve_static_support)):raise ValueError('Explicit boolean motion choices required')
    data=knowledge();fingerprint=object_sha256(data)
    if expected_fingerprint!=fingerprint:raise ValueError('Motion library changed; review the current catalogue')
    spec=Typography.model_validate(raw_design);rules={r['id']:Direction.model_validate(r) for r in data['directions']['rules']}
    if rule_id not in rules:raise ValueError('Unknown motion direction')
    rule=rules[rule_id];required=type_reading_requirement(spec)
    result={'rule_id':rule_id,'library_sha256':fingerprint,'requires_native_review':True,'project_mutated':False,
            'duration_us':duration_us,'required_hold_us':required,'status':'abstain','design':None}
    def refuse(reason):return result|{'reason':reason}
    if spec.purpose not in rule.purposes:return refuse('This direction does not match the declared text purpose; choose another direction.')
    if spec.graphics:
        if not preserve_static_support:return refuse('Existing authored graphics need a composed native review; this proposal will not replace them.')
        if any(graphic.phase is not None for graphic in spec.graphics):return refuse('Animated graphic support is protected; only explicitly preserved static support can be composed.')
        if spec.scrim or spec.rule:return refuse('Legacy text support needs an explicit composed redesign; it is preserved.')
    if (spec.choreography or spec.motion.kind!='still') and not replace_existing_motion:
        return refuse('Existing authored motion is protected; explicitly choose replacement to propose a change.')
    if duration_us<required:return refuse('The complete message needs more reading time even when still; extend the slot or approve shorter copy.')
    raw=spec.model_dump(mode='json');raw['choreography']=[];notes=[];available=duration_us-required
    if reduced_motion or available<100000:
        raw['motion']=Motion(kind='still',reason='Stable complete-message hold takes priority.').model_dump(mode='json')
        notes.append('Still fallback preserves reading time.' if not reduced_motion else 'Explicit reduced-motion choice uses still typography.')
    elif rule.recipe=='paragraph_cascade':
        paragraphs=spec.text.split('\n')
        if not 2<=len(paragraphs)<=4 or any(not p.strip() for p in paragraphs):return refuse('Phrase cascade requires two to four authored nonempty lines; copy is not split automatically.')
        if spec.scrim or spec.rule:return refuse('Existing legacy text support requires an explicit composed redesign; it is preserved.')
        enter=min(rule.motion.enter_us,available*2//3);leave=min(rule.motion.exit_us,available-enter)
        raw['motion']=Motion(kind='still',reason=rule.motion.reason).model_dump(mode='json')
        raw['choreography']=[ParagraphMotion(paragraph=i,phase=Phase(begin=(enter*i/len(paragraphs))/duration_us,
            arrive=(enter*(i+1)/len(paragraphs))/duration_us,depart=(duration_us-leave)/duration_us,finish=1,easing='EASE_OUT'),
            from_y_em=.35,reveal='up').model_dump(mode='json') for i in range(len(paragraphs))]
    else:
        motion=rule.motion.model_copy(deep=True);motion.enter_us=min(motion.enter_us,available*2//3)
        motion.exit_us=min(motion.exit_us,available-motion.enter_us)
        if spec.graphics:
            # The rasterizer uses paragraph choreography when graphics exist.
            # Preserve the support exactly; never pretend a simple Motion field
            # animates that composed path or silently approximate weight changes.
            if motion.kind not in ('fade','slide'):return refuse('This direction cannot yet be composed with authored support; choose a fade, slide or still treatment.')
            paragraphs=spec.text.split('\n')
            if not 1<=len(paragraphs)<=8 or any(not p.strip() for p in paragraphs):return refuse('Composed support requires one to eight authored nonempty lines; copy is not split automatically.')
            sizes={style.paragraph:style.size or spec.size for style in spec.paragraph_styles}
            raw['motion']=Motion(kind='still',reason=motion.reason).model_dump(mode='json')
            raw['choreography']=[ParagraphMotion(paragraph=i,phase=Phase(begin=0,arrive=motion.enter_us/duration_us,
                depart=(duration_us-motion.exit_us)/duration_us,finish=1,easing='EASE_OUT'),
                from_y_em=motion.offset_y/sizes.get(i,spec.size) if motion.kind=='slide' else 0).model_dump(mode='json') for i in range(len(paragraphs))]
            notes.append('Static authored graphics are preserved exactly; text uses the existing paragraph clock. Review the complete composition before applying.')
        else:raw['motion']=motion.model_dump(mode='json')
    candidate=Typography.model_validate(raw);hold=_type_hold(candidate,duration_us)
    if hold<required:return refuse('Proposed motion leaves insufficient complete-message hold; keep the current design.')
    return result|{'status':'proposal','design':candidate.model_dump(mode='json'),'actual_hold_us':hold,'notes':notes,
                   'reason':rule.motion.reason,'limitations':['Structural timing only; native fit/contrast/protected-region, source/art-direction and user-choice gates still apply.','No beat/lyric/scene inference or reference-footage/audio is added.']}
