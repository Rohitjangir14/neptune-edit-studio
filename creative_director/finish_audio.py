"""Reviewed finishing cues compiled into the existing canonical audio graph.

No music reselection, mixer replacement, source reconstruction, automatic sonic
semantics, or ProjectManager writer. Actual playback still requires audition.
"""
from __future__ import annotations
import copy,math
from fractions import Fraction
from pathlib import Path
from typing import Literal
import av,numpy as np
from pydantic import Field,model_validator
from color_vnext.contracts import Strict
from editing_core.audio_models import AudioRights,AudioControls,AudioMixControls
from editing_core.actions import EditAction,EditPlan
from editing_core.adapters import legacy_state_to_timeline
from editing_core.engine import EditEngine
from editing_core.media import resolve_canonical_media
from editing_core.provenance import content_sha256,object_sha256
from audio_intelligence.assets import register_audio
from .contracts import Actor

class AudioBoundary(Strict):
    before_clip_id:str=Field(min_length=1,max_length=200)
    after_clip_id:str=Field(min_length=1,max_length=200)
    cut_us:int=Field(ge=0)

class AudioCue(Strict):
    uri:str=Field(min_length=1,max_length=600)
    source_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')
    start_us:int=Field(ge=0)
    end_us:int=Field(gt=0)
    source_in_us:int=Field(default=0,ge=0)
    source_out_us:int=Field(gt=0)
    role:Literal['sfx','ambience']='sfx'
    gain_db:float=Field(default=-12,ge=-96,le=12)
    fade_in_us:int=Field(default=25000,ge=0,le=5_000_000)
    fade_out_us:int=Field(default=100000,ge=0,le=5_000_000)
    highpass_hz:float=Field(default=0,ge=0,le=1000)
    lowpass_hz:float=Field(default=0,ge=0,le=20000)
    pan:float=Field(default=0,ge=-1,le=1)
    rights:AudioRights
    reason:str=Field(min_length=20,max_length=2000)
    image_ids:list[str]=Field(min_length=1,max_length=20)
    boundary:AudioBoundary
    @model_validator(mode='after')
    def interval(self):
        duration=self.end_us-self.start_us
        if not 20_000<=duration<=60_000_000:raise ValueError('Sound cue must be 20ms..60s')
        if self.source_out_us-self.source_in_us!=duration:raise ValueError('Sound cue source/output durations must agree; no implicit audio stretch')
        if self.fade_in_us+self.fade_out_us>duration:raise ValueError('Sound cue fades overlap')
        if self.lowpass_hz and self.lowpass_hz<=self.highpass_hz:raise ValueError('Invalid sound cue filter ordering')
        if not self.start_us<=self.boundary.cut_us<=self.end_us:raise ValueError('Sound bridge/accent must include its cited picture cut')
        return self

def measure_range(path,start_us,end_us):
    """Decoded interval meters only; these measurements are not listening."""
    total=0.;count=0;peak=0.;channels=0
    with av.open(str(path)) as container:
        stream=container.streams.audio[0]
        origin=Fraction(stream.start_time)*stream.time_base if stream.start_time is not None else Fraction(0)
        low,high=Fraction(start_us,1_000_000),Fraction(end_us,1_000_000)
        if start_us:container.seek(round((low+origin)*av.time_base),backward=True)
        for frame in container.decode(audio=0):
            begin=Fraction(frame.pts)*frame.time_base-origin if frame.pts is not None else None
            if begin is None:raise ValueError('Audio cue has missing sample timestamps')
            if begin>=high:break
            data=frame.to_ndarray();channels=len(frame.layout.channels)
            if not frame.format.is_planar:data=data.reshape(-1,channels).T
            first=max(0,math.ceil((low-begin)*frame.sample_rate))
            last=min(frame.samples,math.ceil((high-begin)*frame.sample_rate))
            if last<=first:continue
            values=data[:,first:last].astype(np.float64)
            if np.issubdtype(data.dtype,np.unsignedinteger):
                midpoint=(np.iinfo(data.dtype).max+1)/2;values=(values-midpoint)/midpoint
            elif np.issubdtype(data.dtype,np.integer):values/=float(max(abs(np.iinfo(data.dtype).min),np.iinfo(data.dtype).max))
            if not np.isfinite(values).all():raise ValueError('Audio cue contains nonfinite samples')
            peak=max(peak,float(np.abs(values).max()));total+=float(np.square(values).sum());count+=values.size
    if not count or not peak:raise ValueError('Audio cue selected interval is empty or silent')
    return {'sample_peak_dbfs':20*math.log10(max(peak,1e-12)),'rms_dbfs':10*math.log10(max(total/count,1e-24)),
            'decoded_scalar_samples':count,'channels':channels,'method':'decoded selected audio samples; no qualified listening'}

def compile_audio_cues(state,cues,*,images=None,resolve=resolve_canonical_media,actor=None):
    """Return typed ADD_AUDIO_ITEM actions plus an honest engineering receipt.

    Exact soundtrack items and master controls must survive the pure dry-run.
    The caller owns evidence presentation, rendered review and transactional apply.
    """
    if len(cues)>8:raise ValueError('Finishing supports at most eight justified audio cues')
    timeline=legacy_state_to_timeline(state);track=timeline.track('audio')
    if not cues:
        return [],{'policy':'reviewed-cues-1','cues':[],'existing_audio_items_unchanged':True,'master_controls_unchanged':True,'qualified_audio_listening':False,'source_decode_checks':0,'reason':'Explicit no-sound-design decision preserves even a locked soundtrack'}
    if track.locked or track.muted:raise ValueError('Locked or muted audio track protects finishing')
    if any(item.locked for item in track.items):raise ValueError('Locked soundtrack items protect finishing')
    mix=AudioMixControls.model_validate(timeline.project_settings.get('audio_mix',{}))
    operator=Actor.model_validate(actor).model_dump(mode='json') if actor is not None else {'kind':'rule','name':'Canonical cue compiler; no autonomous hearing'}
    origin='user' if operator['kind']=='human' else 'model_assisted' if operator['kind']=='attached_agent' else 'rule'
    picture=sorted([item for item in timeline.track('video').items if item.enabled],key=lambda i:(i.timeline_start_us,i.item_id))
    pairs={(a.item_id,b.item_id):(a,b) for a,b in zip(picture,picture[1:])}
    checked={};actions=[];records=[]
    for index,raw in enumerate(cues):
        cue=AudioCue.model_validate(raw)
        if cue.end_us>timeline.duration_us:raise ValueError('Audio cue exceeds the existing Reel duration')
        pair=pairs.get((cue.boundary.before_clip_id,cue.boundary.after_clip_id))
        if pair is None:raise ValueError('Audio cue cites nonadjacent picture clips')
        before,after=pair
        if before.timeline_end_us!=after.timeline_start_us or cue.boundary.cut_us!=before.timeline_end_us:raise ValueError('Audio cue cut/source mapping changed')
        for clip in pair:
            asset=timeline.media[clip.media_id]
            if clip.media_id not in checked:checked[clip.media_id]=content_sha256(resolve(asset.resolver_uri))
            if checked[clip.media_id]!=asset.fingerprint:raise ValueError('Audio cue picture source bytes changed')
        if images is not None:
            if any(i not in images for i in cue.image_ids):raise ValueError('Unregistered audio cue pixel citation')
            if not any(images[i].get('media_id') in (before.media_id,after.media_id) for i in cue.image_ids):raise ValueError('Audio cue citations do not support this boundary')
        if cue.rights.status not in ('owned','licensed','user_supplied'):raise ValueError('Audio cue is not cleared for production')
        if not cue.rights.source:raise ValueError('Audio cue rights require provenance')
        path=resolve(cue.uri)
        if content_sha256(path)!=cue.source_sha256:raise ValueError('Audio cue source bytes changed')
        asset=register_audio(cue.uri,cue.rights.model_dump())
        if asset.fingerprint!=cue.source_sha256 or cue.source_out_us>asset.duration_us:raise ValueError('Audio cue source interval/hash is invalid')
        meters=measure_range(path,cue.source_in_us,cue.source_out_us)
        if content_sha256(path)!=cue.source_sha256:raise ValueError('Audio cue source changed during measurement')
        # Do not demand a new master or quietly change musical levels to rescue
        # an overloaded effect. The reviewed cue remains below sample full scale.
        estimated_peak=meters['sample_peak_dbfs']+cue.gain_db
        if estimated_peak>-.1:raise ValueError('Audio cue level exceeds safe individual sample headroom; reduce its gain')
        envelope=[{'source_us':cue.source_in_us,'gain':0 if cue.fade_in_us else 1}]
        if cue.fade_in_us:envelope.append({'source_us':cue.source_in_us+cue.fade_in_us,'gain':1})
        if cue.fade_out_us:envelope.append({'source_us':cue.source_out_us-cue.fade_out_us,'gain':1})
        envelope.append({'source_us':cue.source_out_us,'gain':0 if cue.fade_out_us else 1})
        by_time={row['source_us']:row for row in envelope};envelope=[by_time[t] for t in sorted(by_time)]
        controls=AudioControls(role=cue.role,gain_db=cue.gain_db,envelope=envelope,highpass_hz=cue.highpass_hz,lowpass_hz=cue.lowpass_hz,pan=cue.pan)
        binding={'before_clip_id':before.item_id,'after_clip_id':after.item_id,'cut_us':cue.boundary.cut_us,
                 'before_source_sha256':checked[before.media_id],'after_source_sha256':checked[after.media_id]}
        identity=object_sha256({'source':cue.source_sha256,'cue':cue.model_dump(mode='json'),'actor':operator})[:20]
        actions.append(EditAction(action_id='finishing_audio_'+identity,action_type='ADD_AUDIO_ITEM',
            interval={'start_us':cue.start_us,'end_us':cue.end_us},parameters={'item_id':'finishing_audio_'+identity,'media':asset.model_dump(mode='json'),
                'source_in_us':cue.source_in_us,'source_out_us':cue.source_out_us,'audio':controls.model_dump(mode='json')},
            origin=origin,reason=cue.reason,evidence=[{'image_ids':cue.image_ids,'boundary':binding,'source_sha256':cue.source_sha256}],
            metadata={'creative_actor':operator,'finishing_audio':'reviewed-cues-1','boundary':binding,'audition':'human_listening_pending'}))
        records.append({'uri':cue.uri,'source_sha256':cue.source_sha256,'role':cue.role,'boundary':binding,
                        'meters':meters,'estimated_individual_peak_dbfs':estimated_peak,'rights':cue.rights.model_dump(),'audition':'No qualified listening'})
    validation=EditEngine().dry_run(state,EditPlan(expected_revision=state['revision'],actions=actions))
    if not validation['valid']:raise ValueError('Canonical audio cue plan rejected: '+str(validation['rejected_actions']))
    revised=validation['timeline'];after_audio=next(t for t in revised['tracks'] if t['kind']=='audio')['items']
    original={item.item_id:item.model_dump(mode='json') for item in track.items}
    if any(next((item for item in after_audio if item['item_id']==iid),None)!=value for iid,value in original.items()):raise ValueError('Finishing changed existing audio items')
    if revised['project_settings'].get('audio_mix')!=timeline.project_settings.get('audio_mix'):raise ValueError('Finishing changed master audio settings')
    return actions,{'policy':'reviewed-cues-1','cues':records,'existing_audio_items_unchanged':True,'master_controls_unchanged':True,
                    'master_peak_policy_db':mix.true_peak_db,'master_normalization':mix.normalize,
                    'final_mix_loudness_and_peaks':'Must be measured after the actual shared render; individual meters do not establish mix safety',
                    'qualified_audio_listening':False,'source_decode_checks':len(checked)}
