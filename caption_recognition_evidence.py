"""Immutable recognition diagnostics, never calibrated correctness/alignment proof.

Lightweight shared contract for the recognizer and canonical caption adapters;
no model, application, storage or rendering imports.
"""
from __future__ import annotations
import hashlib,json,math
from collections import Counter,defaultdict
from typing import Literal
from pydantic import BaseModel,ConfigDict,Field,StrictInt,StrictFloat,model_validator

KEY='caption_recognition_v1'
RAW_KEY='recognition_v1'
POLICY='neptune-whisper-cpu-int8-diagnostics-v1'

def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode('utf8')).hexdigest()

def score(value,*,probability=False):
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value):return None
    if probability and not 0<=value<=1:return None
    return float(value)

class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)

class Context(Strict):
    model: str=Field(min_length=1,max_length=1000)
    policy: str=POLICY
    requested_language: str | None=None
    reported_language: str | None=None
    language_mode: Literal['requested','automatic']='automatic'
    language_probability: StrictFloat | None=Field(default=None,ge=0,le=1)
    avg_logprob: StrictFloat | None=None
    no_speech_probability: StrictFloat | None=Field(default=None,ge=0,le=1)

class Word(Strict):
    word: str=Field(min_length=1,max_length=240)
    start_us: StrictInt=Field(ge=0)
    end_us: StrictInt=Field(ge=0)
    probability: StrictFloat | None=Field(default=None,ge=0,le=1)
    context_id: str=Field(pattern=r'^[a-f0-9]{64}$')
    @model_validator(mode='after')
    def ordered(self):
        if self.end_us<self.start_us:raise ValueError('Recognition diagnostic word interval is invalid')
        return self

class RawEvidence(Strict):
    version: str='speech-recognition-diagnostics-v1'
    contexts: dict[str,Context]
    words: list[Word]=Field(max_length=2000)
    @model_validator(mode='after')
    def referenced(self):
        if self.version!='speech-recognition-diagnostics-v1':raise ValueError('Unknown recognition diagnostic version')
        for identity,context in self.contexts.items():
            if identity!=digest(context.model_dump(mode='json')):raise ValueError('Recognition diagnostic context changed')
        if any(word.context_id not in self.contexts for word in self.words):raise ValueError('Missing recognition diagnostic context')
        return self

class Evidence(RawEvidence):
    source_sha256: str=Field(pattern=r'^[a-f0-9]{64}$')

def raw_evidence(words,contexts):
    used={w['context_id'] for w in words}
    return RawEvidence(contexts={key:value for key,value in contexts.items() if key in used},words=words).model_dump(mode='json')

def bind(raw,selected_words,source_sha256):
    """Map only exact selected original source tokens (including occurrence trims)."""
    parsed=RawEvidence.model_validate(raw)
    by_word=defaultdict(list)
    for w in parsed.words:by_word[(w.start_us,w.end_us,w.word)].append(w.model_dump(mode='json'))
    entries=[]
    for word,start,end in selected_words:
        if not by_word[(start,end,word)]:raise ValueError('Recognition diagnostics do not match the source word records')
        entries.append(by_word[(start,end,word)].pop(0))
    return Evidence(source_sha256=source_sha256,**raw_evidence(entries,{k:v.model_dump(mode='json') for k,v in parsed.contexts.items()})).model_dump(mode='json')

def split_metadata(original,left,right,cut):
    """Slice exact word clocks; otherwise preserve historical raw evidence intact."""
    if KEY not in original.metadata:return
    evidence=Evidence.model_validate(original.metadata[KEY])
    proof=original.metadata.get('caption_source_v1')
    records=proof.get('source_words',[]) if proof else []
    if [(w.start_us,w.end_us) for w in evidence.words]!=[(r['start_us'],r['end_us']) for r in records]:return
    contexts={k:v.model_dump(mode='json') for k,v in evidence.contexts.items()}
    for part,words in ((left,evidence.words[:cut]),(right,evidence.words[cut:])):
        part.metadata[KEY]=Evidence(source_sha256=evidence.source_sha256,**raw_evidence([w.model_dump(mode='json') for w in words],contexts)).model_dump(mode='json')

def merge_metadata(left,right,metadata):
    """Retain known raw records without manufacturing diagnostics for missing words."""
    values=[Evidence.model_validate(i.metadata[KEY]) for i in (left,right) if KEY in i.metadata]
    if not values:return
    if len({v.source_sha256 for v in values})!=1:raise ValueError('Recognition diagnostic source hashes differ')
    contexts={};words={}
    for value in values:
        for identity,context in value.contexts.items():contexts[identity]=context.model_dump(mode='json')
        for word in value.words:
            entry=word.model_dump(mode='json')
            words[digest(entry)]=entry
    ordered=sorted(words.values(),key=lambda w:(w['start_us'],w['end_us'],w['word'],w['context_id']))
    metadata[KEY]=Evidence(source_sha256=values[0].source_sha256,**raw_evidence(ordered,contexts)).model_dump(mode='json')

def review(item,*,source_binding_valid=True):
    if KEY not in item.metadata:return None
    evidence=Evidence.model_validate(item.metadata[KEY]);proof=item.metadata.get('caption_source_v1')
    if not source_binding_valid or not proof or proof.get('source_sha256')!=evidence.source_sha256:
        return {'status':'historical_source_unavailable','words':[],
            'note':'Original recognition diagnostics are retained; they do not describe the current caption/source.'}
    lookup=defaultdict(list)
    for w in evidence.words:lookup[(w.start_us,w.end_us,w.word)].append(w)
    current_keys=Counter((source['start_us'],source['end_us'],word.word) for word,source in zip(item.words,proof['source_words']))
    result=[]
    for word,source in zip(item.words,proof['source_words']):
        key=(source['start_us'],source['end_us'],word.word)
        entries=lookup.get(key,[])
        entry=entries[0] if len(entries)==1 and current_keys[key]==1 else None
        context=evidence.contexts[entry.context_id].model_dump(mode='json') if entry else None
        result.append({'word':word.word,'source_start_us':source['start_us'],'source_end_us':source['end_us'],
            'probability':entry.probability if entry else None,'matched_original_record':entry is not None,'context':context})
    return {'status':'exact_original_records' if len(result)==len(item.words) and all(w['matched_original_record'] for w in result) else 'historical_or_partial',
        'words':result,'note':'Model-reported diagnostic values are not calibrated correctness or audible alignment scores. Original source audio can differ from the edited mix; all words still need review.'}
