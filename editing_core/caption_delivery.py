"""Canonical caption sidecars. Creative Type is never converted into dialogue."""
from __future__ import annotations

import html
import hashlib
from .adapters import legacy_state_to_timeline
from .caption_editing import validate_bound_media


def _stamp(us, separator):
    milliseconds = (us + 500) // 1000
    seconds, ms = divmod(milliseconds, 1000)
    minutes, sec = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    return f'{hours:02}:{minute:02}:{sec:02}{separator}{ms:03}'


def selected_caption_track(timeline,track_id=None):
    tracks = [t for t in timeline.tracks if t.kind == 'caption' and not t.muted and any(i.enabled for i in t.items)]
    if track_id is None:
        if len(tracks) != 1:
            raise ValueError('Select exactly one enabled caption track for delivery')
        track = tracks[0]
    else:
        track = next((t for t in tracks if t.track_id == track_id), None)
        if track is None:
            raise ValueError('Selected caption track is missing, muted or empty')
    return track


def caption_sidecar(state, fmt, *, track_id=None, resolve=None):
    if fmt not in ('srt', 'vtt'):
        raise ValueError('Choose srt or vtt caption delivery')
    timeline = legacy_state_to_timeline(state)
    track=selected_caption_track(timeline,track_id)
    items = [i for i in track.items if i.enabled]
    if resolve is not None:
        validate_bound_media(timeline, resolve, [i.item_id for i in items])
        from .caption_annotations import validate_media
        validate_media(timeline,resolve,{i.item_id for i in items})
    from .caption_presentation import needs_presentation, quantized_cues
    for item in items:
        if item.metadata.get('caption_kind') in ('creative','editorial','lyric'):
            raise ValueError('Editorial text and lyrics require separate delivery, not a speech caption sidecar')
    if needs_presentation(items):
        events=[(start*1000,end*1000,c.display.text) for c,start,end in quantized_cues(timeline,lambda us:(us+500)//1000,
            clock_name='millisecond event',track_id=track.track_id)]
    else:
        events=[(i.timeline_start_us,i.timeline_end_us,i.text) for i in items]
    blocks = ['WEBVTT\n'] if fmt == 'vtt' else []
    for index, (start_us,end_us,event_text) in enumerate(events, 1):
        if not event_text.strip() or end_us > timeline.duration_us:
            raise ValueError('Caption text and final interval must be valid before delivery')
        # Millisecond formats cannot faithfully represent a collapsed event.
        if (end_us + 500) // 1000 <= (start_us + 500) // 1000:
            raise ValueError('Caption interval collapses at millisecond delivery precision')
        text = event_text.replace('\r\n', '\n').replace('\r', '\n')
        text = '\n'.join(line for line in text.split('\n') if line.strip())
        text = html.escape(text, quote=False)
        separator = '.' if fmt == 'vtt' else ','
        blocks.append(f'{index}\n{_stamp(start_us, separator)} --> {_stamp(end_us, separator)}\n{text}\n')
    return '\n'.join(blocks) + '\n'


def caption_delivery_manifest(state,*,track_id=None,resolve=None,profile='social_review'):
    """Language/review identity and exact sidecar hashes, without source filenames."""
    from .caption_annotations import KEY,kind,review_status
    timeline=legacy_state_to_timeline(state);track=selected_caption_track(timeline,track_id)
    items=[i for i in track.items if i.enabled]
    if resolve is not None:
        validate_bound_media(timeline,resolve,[i.item_id for i in items])
        from .caption_annotations import validate_media
        validate_media(timeline,resolve,{i.item_id for i in items})
    from .caption_presentation import needs_presentation,quantized_cues,cue_item_ids,delivery_findings
    from .caption_quality import PROFILES
    if profile not in PROFILES:raise ValueError('Unknown caption reading profile')
    if needs_presentation(items):
        segments=[{'start_us':start*1000,'end_us':end*1000,'item_ids':cue_item_ids(c)}
                  for c,start,end in quantized_cues(timeline,lambda us:(us+500)//1000,clock_name='millisecond event',track_id=track.track_id)]
    else:segments=[{'start_us':((i.timeline_start_us+500)//1000)*1000,'end_us':((i.timeline_end_us+500)//1000)*1000,'item_ids':[i.item_id]} for i in items]
    files={fmt:{'filename':f'neptune-captions.{fmt}','sha256_utf8':hashlib.sha256(
        caption_sidecar(state,fmt,track_id=track.track_id).encode('utf-8')).hexdigest()} for fmt in ('srt','vtt')}
    return {'version':'neptune-caption-delivery-v1','project_revision':state['revision'],'track_id':track.track_id,
        'declared_language_tags':sorted({i.metadata.get(KEY,{}).get('language','und') for i in items}),
        'text_policy':'Original reviewed text; no translation or script conversion applied. Language tags are customer declarations.',
        'style_policy':'SRT/WebVTT contain plain text and intervals; burn-in fonts, motion and word emphasis are not included.',
        'automatic_speaker_or_sound_identification':False,'files':files,
        'presentation':[{'cue':n,**segment} for n,segment in enumerate(segments,1)],
        'reading_profile':profile,'delivery_findings':delivery_findings(segments,PROFILES[profile]['min_us']),
        'items':[{'id':i.item_id,'kind':kind(i),'start_us':i.timeline_start_us,'end_us':i.timeline_end_us,
            'speaker':i.metadata.get(KEY,{}).get('speaker'),'language':i.metadata.get(KEY,{}).get('language','und'),
            'annotation_review':review_status(timeline,i)} for i in items]}
