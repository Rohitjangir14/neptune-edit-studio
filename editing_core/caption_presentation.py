"""Pure shared presentation of faithful speech and reviewed sound annotations."""
from __future__ import annotations

import re
from dataclasses import dataclass
from .caption_annotations import KEY, Annotation, kind, review_status, audio_context
from .provenance import object_sha256
from .caption_design import KEY as DESIGN


@dataclass
class PresentedCue:
    start_us: int
    end_us: int
    base: object
    display: object
    events: tuple
    prefix_tokens: int
    force_devanagari: bool


def enabled_items(timeline,track_id=None):
    track=timeline.track(track_id or 'caption')
    if track.kind!='caption' or track.muted:return []
    return [i for i in track.items if i.enabled]


def needs_presentation(items):
    return any(KEY in item.metadata or kind(item)=='sound_event' for item in items)


def cue_item_ids(cue):
    return list(dict.fromkeys([cue.base.item_id]+[e.item_id for e in cue.events]))


def quantized_cues(timeline,quantize,*,clock_name,track_id=None,allow_stale=False,required_ids=None):
    """Skip zero-length *fragments*, but never lose an entire logical cue."""
    rows=[];covered=set()
    for cue in presentation_cues(timeline,track_id=track_id,allow_stale=allow_stale):
        start,end=quantize(cue.start_us),quantize(cue.end_us)
        if end>start:
            rows.append((cue,start,end));covered.update(cue_item_ids(cue))
    required={i.item_id for i in enabled_items(timeline,track_id)} if required_ids is None else set(required_ids)
    if required-covered:
        raise ValueError(f'A caption/sound cue has no representable {clock_name}; review its interval')
    return rows


def delivery_findings(segments,minimum_us):
    return [{'code':'sidecar_segment_short','severity':'warning','cue':n,'actual_us':s['end_us']-s['start_us'],
        'required_us':minimum_us,'item_ids':s['item_ids'],
        'message':'A sidecar presentation split is shorter than this reading profile. The native phrase may remain continuous; review the delivery profile and player.'}
        for n,s in enumerate(segments,1) if s['end_us']-s['start_us']<minimum_us]


def presentation_cues(timeline,*,track_id=None,allow_stale=False):
    items=enabled_items(timeline,track_id)
    if len(items)>2000:raise ValueError('Review at most 2000 caption/sound items in one presentation track')
    changes={};context_sha256=object_sha256(audio_context(timeline))
    for item in items:
        if kind(item) not in ('speech','sound_event'):
            raise ValueError('Creative/editorial/lyric text requires separate Type delivery')
        if DESIGN not in item.style:
            raise ValueError('Apply a reviewed caption design to the enabled track before adding speaker/sound presentation')
        if kind(item)=='sound_event' and KEY not in item.metadata:raise ValueError('Sound events require explicit current audio-review evidence')
        if not allow_stale and KEY in item.metadata and review_status(timeline,item,context_sha256=context_sha256)!='reviewed':
            raise ValueError('Caption text/audio changed; review its speaker/sound annotation again')
        changes.setdefault(item.timeline_start_us,{'start':[],'end':[]})['start'].append(item)
        changes.setdefault(item.timeline_end_us,{'start':[],'end':[]})['end'].append(item)
    times=sorted(changes);active={};result=[]
    sounds=[item for item in items if kind(item)=='sound_event']
    # A transient Hindi sound label must not switch the speech font mid-phrase.
    force={item.item_id:bool(re.search('[\u0900-\u097f]',item.text+' '+
            str(item.metadata.get(KEY,{}).get('speaker') or '')+' '+
            ' '.join(event.text for event in sounds if event.timeline_start_us<item.timeline_end_us and event.timeline_end_us>item.timeline_start_us)))
           for item in items if kind(item)=='speech'}
    for n,start in enumerate(times[:-1]):
        for item in changes[start]['end']:active.pop(item.item_id,None)
        for item in changes[start]['start']:active[item.item_id]=item
        if not active:continue
        speech=[i for i in active.values() if kind(i)=='speech']
        events=tuple(sorted((i for i in active.values() if kind(i)=='sound_event'),key=lambda i:(i.timeline_start_us,i.item_id)))
        if len(speech)>1:raise ValueError('Overlapping dialogue needs an explicitly reviewed speaker rendition; do not hide either phrase')
        if len(events)>3:raise ValueError('More than three simultaneous sound labels need a simpler reviewed rendition')
        base=speech[0] if speech else events[0]
        annotation=Annotation.model_validate(base.metadata[KEY]) if KEY in base.metadata else None
        prefix=(annotation.speaker+': ') if speech and annotation and annotation.speaker else ''
        event_text=' '.join('['+event.text+']' for event in events)
        text=prefix+base.text if speech else ''
        if event_text:text+= ('\n' if text else '')+event_text
        display=base.model_copy(deep=True,update={'text':text})
        result.append(PresentedCue(start,times[n+1],base,display,events,len(prefix.split()),
            force.get(base.item_id, bool(re.search('[\u0900-\u097f]',text)))))
    return result
