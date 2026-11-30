"""Explicit human audio annotations. No recognition, sound detection or writer."""
from __future__ import annotations

import copy
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from .provenance import object_sha256, content_sha256
from .caption_editing import BINDING_KEY, CaptionEditError

KEY = 'caption_accessibility_v1'
REVIEWS = 'caption_audio_reviews_v1'


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class AudioSource(Strict):
    media_id: str = Field(min_length=1, max_length=240)
    resolver_uri: str = Field(min_length=1, max_length=1000)
    fingerprint: str = Field(min_length=1)
    source_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')

    @model_validator(mode='after')
    def managed(self):
        uri=self.resolver_uri.replace('\\','/')
        if uri.startswith('/') or ':' in uri.split('/')[0] or '..' in uri.split('/'):
            raise ValueError('Audio review requires a managed relative source')
        return self


class AudioProof(Strict):
    version: Literal['audio-review-v1'] = 'audio-review-v1'
    context_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    sources: list[AudioSource] = Field(min_length=1, max_length=200)

    @model_validator(mode='after')
    def unique(self):
        if len({s.media_id for s in self.sources}) != len(self.sources):
            raise ValueError('Audio source identities must be distinct')
        return self


class Annotation(Strict):
    version: Literal['caption-accessibility-v1'] = 'caption-accessibility-v1'
    kind: Literal['speech','sound_event'] = 'speech'
    speaker: str | None = Field(default=None, min_length=1, max_length=80)
    language: str = Field(default='und', min_length=2, max_length=63,
                          pattern=r'^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8}){0,5}$')
    verifier: Literal['explicit_user'] = 'explicit_user'
    automatic_identification: Literal[False] = False
    action_id: str = Field(min_length=1, max_length=240)
    cue_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    audio_review_id: str = Field(pattern=r'^[a-f0-9]{64}$')

    @model_validator(mode='after')
    def valid_label(self):
        if self.speaker is not None and (self.speaker!=self.speaker.strip() or any(c in self.speaker for c in '\r\n[]')):
            raise ValueError('Use a plain, single-line speaker label without brackets')
        if self.kind=='sound_event' and self.speaker is not None:
            raise ValueError('Put the sound source in its event label, not a speech speaker field')
        return self


def kind(item):
    annotation=item.metadata.get(KEY)
    return annotation.get('kind') if isinstance(annotation,dict) else item.metadata.get('caption_kind','speech')


def cue_fingerprint(item):
    return object_sha256({'id':item.item_id,'start':item.timeline_start_us,'end':item.timeline_end_us,
        'text':item.text,'words':[w.model_dump(mode='json') for w in item.words],
        'source':item.metadata.get(BINDING_KEY),'kind':kind(item)})


def audio_context(timeline):
    """Inputs consumed by the existing canonical audio graph, excluding picture/text."""
    rows=[];media={}
    for track in timeline.tracks:
        if track.kind!='audio' or track.muted:continue
        for item in track.items:
            if not item.enabled:continue
            asset=timeline.media[item.media_id]
            if asset.has_audio is False:continue
            media[item.media_id]={'media_id':item.media_id,'resolver_uri':asset.resolver_uri,'fingerprint':asset.fingerprint}
            rows.append({'track':track.track_id,'item':item.item_id,'media':item.media_id,
                'start':item.timeline_start_us,'end':item.timeline_end_us,'in':item.source_in_us,'out':item.source_out_us,
                'speed':[item.speed_num,item.speed_den],'audio':item.audio.model_dump(mode='json') if item.audio else None,
                'properties':{k:item.properties[k] for k in ('role','gain','loop','fade_in_us','fade_out_us') if k in item.properties}})
    return {'items':rows,'media':sorted(media.values(),key=lambda m:m['media_id']),
        'mix':timeline.project_settings.get('audio_mix',{}),'duration':timeline.duration_us,
        'fps':[timeline.fps_num,timeline.fps_den]}


def capture_audio_proof(timeline,resolve):
    context=audio_context(timeline)
    if not context['media']:
        raise CaptionEditError('The current mix has no enabled audio sources to review.',code='caption_audio_review_required')
    if len(context['media'])>200:
        raise CaptionEditError('Review at most 200 distinct audio recordings in this annotation workflow.')
    hashes={};sources=[]
    for source in context['media']:
        uri=source['resolver_uri']
        if uri not in hashes:hashes[uri]=content_sha256(resolve(uri))
        sources.append({**source,'source_sha256':hashes[uri]})
    return AudioProof(context_sha256=object_sha256(context),sources=sources)


def review_status(timeline,item,*,context_sha256=None):
    if KEY not in item.metadata:return 'unannotated'
    annotation=Annotation.model_validate(item.metadata[KEY])
    if annotation.cue_sha256!=cue_fingerprint(item):return 'cue_changed'
    proof=AudioProof.model_validate(timeline.project_settings.get(REVIEWS,{})[annotation.audio_review_id])
    if proof.context_sha256!=(context_sha256 or object_sha256(audio_context(timeline))):return 'audio_changed'
    return 'reviewed'


def validate_timeline(timeline):
    reviews=timeline.project_settings.get(REVIEWS,{})
    if not isinstance(reviews,dict) or len(reviews)>64:raise ValueError('Keep at most 64 referenced audio-review snapshots')
    for identity,proof in reviews.items():
        parsed=AudioProof.model_validate(proof)
        if identity!=object_sha256(parsed.model_dump(mode='json')):raise ValueError('Audio review snapshot identity changed')
    for track in timeline.tracks:
        for item in track.items:
            if KEY not in item.metadata:continue
            if track.kind!='caption':raise ValueError('Audio caption annotations belong to caption items')
            annotation=Annotation.model_validate(item.metadata[KEY])
            if annotation.audio_review_id not in reviews:raise ValueError('Caption audio-review reference is missing')
            if item.metadata.get('caption_kind',annotation.kind)!=annotation.kind:
                raise ValueError('A caption annotation cannot relabel creative/lyric text as speech')
            if annotation.kind=='sound_event':
                if item.words or BINDING_KEY in item.metadata or item.metadata.get('caption_kind')!='sound_event':
                    raise ValueError('Sound events are not timed spoken words or speech source bindings')
                if any(c in item.text for c in '\r\n[]') or not item.text.strip() or item.text!=item.text.strip():
                    raise ValueError('Use a plain single-line sound description without brackets')


def validate_media(timeline,resolve,selected=None,*,require_current=True):
    checked={};context=audio_context(timeline);context_sha256=object_sha256(context)
    for track in timeline.tracks:
        if track.kind!='caption':continue
        for item in track.items:
            if selected is not None and item.item_id not in selected:continue
            if KEY not in item.metadata:continue
            if not item.enabled or track.muted:continue
            annotation=Annotation.model_validate(item.metadata[KEY])
            if require_current and review_status(timeline,item,context_sha256=context_sha256)!='reviewed':
                raise CaptionEditError('Caption audio/text changed. Listen and review the speaker/sound annotation again.',code='caption_audio_review_stale')
            proof=AudioProof.model_validate(timeline.project_settings[REVIEWS][annotation.audio_review_id])
            if require_current and [s.model_dump(exclude={'source_sha256'}) for s in proof.sources]!=context['media']:
                raise CaptionEditError('Audio review does not cover exactly the current mix sources.',code='caption_audio_review_stale')
            for source in proof.sources:
                try:
                    if source.resolver_uri not in checked:checked[source.resolver_uri]=content_sha256(resolve(source.resolver_uri))
                except (OSError,ValueError) as exc:
                    raise CaptionEditError('Original reviewed audio bytes are unavailable.',code='caption_audio_review_stale') from exc
                if checked[source.resolver_uri]!=source.source_sha256:
                    raise CaptionEditError('Reviewed audio source bytes changed. Listen and review again.',code='caption_audio_review_stale')


def apply_annotation(timeline,action):
    """Canonical action handlers call this; it never writes or reads media."""
    if action.origin.value!='user':
        raise CaptionEditError('Speaker/sound assertions require an explicit user review.',code='caption_manual_protected')
    if action.interval is not None or action.time_us is not None:
        raise CaptionEditError('Use the explicit annotation fields, not a second clock.')
    track=timeline.track('caption')
    if track.locked or track.muted:raise CaptionEditError('Enable/unlock the caption track before annotation.',code='locked_target')
    params=copy.deepcopy(action.parameters);operation=action.action_type.value
    if params!={'clear':True} and any('caption_design_v1' not in i.style for i in track.items if i.enabled):
        raise CaptionEditError('Apply a reviewed caption design to the enabled track before adding speaker/sound presentation.')
    if operation=='ADD_SOUND_EVENT':
        if action.target_ids:raise CaptionEditError('New sound events do not replace another cue.')
        required={'item_id','text','start_us','end_us','language','audio_proof','confirmed_against_audio'}
        if set(params)!=required:raise CaptionEditError('Sound creation requires its exact label, times, language and audio review fields.')
        from .models import TimelineItem
        from .caption_design import KEY as DESIGN,CaptionDesign
        if type(params['start_us']) is not int or type(params['end_us']) is not int or not 0<=params['start_us']<params['end_us']<=timeline.duration_us:
            raise CaptionEditError('Supply a positive sound interval within the existing output timeline.')
        if any(i.item_id==params['item_id'] for t in timeline.tracks for i in t.items):raise CaptionEditError('Sound identity already exists.')
        style=timeline.project_settings.get(DESIGN,CaptionDesign().model_dump(mode='json'))
        item=TimelineItem(item_id=params['item_id'],item_type='caption',text=params['text'],
            timeline_start_us=params['start_us'],timeline_end_us=params['end_us'],style={DESIGN:copy.deepcopy(style)},
            metadata={'caption_kind':'sound_event'})
        track.items.append(item)
    else:
        if len(action.target_ids)!=1:raise CaptionEditError('Select exactly one caption identity.')
        found,item=timeline.item(action.target_ids[0])
        if found.track_id!=track.track_id or item.locked or not item.enabled:raise CaptionEditError('Select an enabled, unlocked primary caption.',code='locked_target')
        if params=={'clear':True}:
            if kind(item)=='sound_event':raise CaptionEditError('Remove a sound cue explicitly rather than converting it into speech.')
            item.metadata.pop(KEY,None);return
        if operation=='UPDATE_SOUND_EVENT':
            if kind(item)!='sound_event':raise CaptionEditError('Select a sound event.')
            required={'text','start_us','end_us','language','audio_proof','confirmed_against_audio'}
            if set(params)!=required:raise CaptionEditError('Supply the complete reviewed sound event.')
            if type(params['start_us']) is not int or type(params['end_us']) is not int or not 0<=params['start_us']<params['end_us']<=timeline.duration_us:
                raise CaptionEditError('Supply a positive sound interval within the output timeline.')
            item.text=params['text'];item.timeline_start_us=params['start_us'];item.timeline_end_us=params['end_us']
        else:
            if kind(item)!='speech' or set(params)!={'speaker','language','audio_proof','confirmed_against_audio'}:
                raise CaptionEditError('Speech annotation accepts only speaker, language and audio-review fields.')
    if params.get('confirmed_against_audio') is not True:
        raise CaptionEditError('Confirm this label and interval against the current audio.',code='caption_audio_review_required')
    proof=AudioProof.model_validate(params['audio_proof'])
    if proof.context_sha256!=object_sha256(audio_context(timeline)):
        raise CaptionEditError('The reviewed audio context changed.',code='caption_audio_review_stale')
    expected=audio_context(timeline)['media']
    if [s.model_dump(exclude={'source_sha256'}) for s in proof.sources]!=expected:
        raise CaptionEditError('Audio review must reference exactly the current mix sources.')
    item.metadata[KEY]=Annotation(kind=kind(item),speaker=params.get('speaker'),language=params['language'],
        action_id=action.action_id,cue_sha256=cue_fingerprint(item),
        audio_review_id=object_sha256(proof.model_dump(mode='json'))).model_dump(mode='json')
    reviews=copy.deepcopy(timeline.project_settings.get(REVIEWS,{}))
    reviews[item.metadata[KEY]['audio_review_id']]=proof.model_dump(mode='json')
    referenced={i.metadata[KEY]['audio_review_id'] for t in timeline.tracks for i in t.items if KEY in i.metadata}
    timeline.project_settings[REVIEWS]={identity:value for identity,value in reviews.items() if identity in referenced}
    from .models import Provenance
    item.provenance=Provenance(origin='user',reason='Explicitly reviewed audio caption annotation')
    validate_timeline(timeline)
    from .caption_presentation import quantized_cues
    from .caption_design_rendering import frame_boundary
    from .timebase import output_frame_count
    count=output_frame_count(timeline.duration_us,timeline.fps_num,timeline.fps_den)
    quantized_cues(timeline,lambda us:frame_boundary(us,count,timeline.fps_num,timeline.fps_den),
        clock_name='output frame',allow_stale=True,required_ids={item.item_id})
    quantized_cues(timeline,lambda us:(us+500)//1000,clock_name='millisecond event',allow_stale=True,required_ids={item.item_id})
