"""Read-only cues for an attached creative agent; never a beat-to-animation rule."""
import json
from pathlib import Path
import numpy as np
from editing_core.adapters import legacy_state_to_timeline
from editing_core.provenance import content_sha256,object_sha256


def cached_audio(path,root='data/audio_analysis_cache'):
    """Reuse Music V1's content-addressed evidence, including on CPU-only hosts."""
    digest=content_sha256(path);policy='audio-evidence-v1'
    file=Path(root)/(object_sha256({'content':digest,'policy':policy})+'.json')
    if not file.is_file():return None
    evidence=json.loads(file.read_text(encoding='utf-8'))
    if evidence.get('content_sha256')!=digest or evidence.get('policy')!=policy:
        raise ValueError('Cached Music evidence does not match source/policy')
    return evidence


def creative_context(state,store,job_id):
    job=store.current(state,job_id);timeline=legacy_state_to_timeline(state)
    visual=[]
    for start,end in job['intervals']:
        prior=None;changes=[]
        for stamp,frame in store.frames(job,start,end):
            gray=frame.astype(float).mean(axis=2)/255
            if prior is not None:changes.append(float(np.mean(np.abs(gray-prior))))
            prior=gray
        visual.append({'start_us':start,'end_us':end,'mean_frame_change':float(np.mean(changes)) if changes else 0,
                       'peak_frame_change':max(changes,default=0),'meaning':'appearance change, not a semantic camera-direction or subject tracker'})
    audio=[]
    for track in timeline.tracks:
        if track.kind!='audio' or track.muted:continue
        for item in track.items:
            if not item.enabled or (item.audio and item.audio.gain_db<=-60):continue
            if not any(a<item.timeline_end_us and b>item.timeline_start_us for a,b in job['intervals']):continue
            if len(audio)>=8:raise ValueError('Review fewer audio layers per typography context job')
            # Only acoustics of the actual audible source excerpt. Original camera
            # sound is equally eligible; role/name never supplies a lyric identity.
            asset=timeline.media[item.media_id];path=store.resolve(asset.resolver_uri)
            cached=cached_audio(path)
            for start,end in job['intervals']:
                a=max(start,item.timeline_start_us);b=min(end,item.timeline_end_us)
                if b<=a:continue
                rate=item.speed_num/item.speed_den
                source_a=item.source_in_us+(a-item.timeline_start_us)*rate
                source_b=min(item.source_out_us,item.source_in_us+(b-item.timeline_start_us)*rate)
                if source_b<=source_a:continue
                if source_b-source_a>60000000:
                    audio.append({'item_id':item.item_id,'status':'unknown','reason':'source-speed window exceeds bounded 60-second acoustic analysis'});continue
                if cached:
                    analysis=cached;offset=source_a/1e6
                else:
                    try:
                        from audio_intelligence.analysis import decode,analyze_samples
                    except ImportError as exc:
                        audio.append({'item_id':item.item_id,'status':'unavailable','reason':str(exc),
                                      'limitations':'No acoustic synchronization may be inferred from unavailable evidence'})
                        continue
                    analysis=analyze_samples(decode(path,source_a/1e6,(source_b-source_a)/1e6));offset=0
                length=(source_b-source_a)/1e6
                def mapped(seconds):return round(a+(seconds-offset)*1e6/rate)
                audio.append({'item_id':item.item_id,'media_id':item.media_id,'start_us':a,'end_us':b,
                    'source_start_us':round(source_a),'source_end_us':round(source_b),
                    'status':'acoustic_only','silent_source':analysis['silent'],
                    'sections':[{'start_us':mapped(max(offset,s['start'])),'end_us':mapped(min(offset+length,s['end'])),'character':s['character'],'change_db':s['change_db']} for s in analysis['sections'] if s['start']<offset+length and s['end']>offset],
                    'energy_samples':[{'time_us':mapped(t),'energy':round(e,3)} for t,e in zip(analysis['times'][::4],analysis['energy'][::4]) if offset<=t<offset+length],
                    'limitations':'Source acoustics only, not final mix loudness, speech/vocal recognition, exact lyric alignment or a mandatory motion cue'})
    store.current(state,job_id)
    return {'job_id':job_id,'binding':job['binding'],'visual':visual,'audio':audio,
            'lyric_status':'No exact-song/version/words/timing verification supplied; editorial cues cannot authorize lyrics',
            'instruction':'Judge anticipation/reveal/hold/exit against inspected imagery and these optional acoustic changes. Choose stillness freely. Do not map every pulse to animation.'}
