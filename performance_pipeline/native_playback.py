"""Saved timeline playback windows, through the existing native Runtime owner."""
from fractions import Fraction
from pathlib import Path
from pydantic import BaseModel,ConfigDict,Field,StrictBool,StrictInt
from typing import Literal
from editing_core.adapters import legacy_state_to_timeline
from editing_core.provenance import object_sha256,content_sha256
from editing_core.timebase import output_frame_time_us
from .native_review import frame_window,submit_native,MAX_US,MAX_FRAMES
from . import native_review
from editing_core.timebase import output_frame_count

class PlaybackRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_revision:StrictInt=Field(ge=1)
    request_key:str|None=Field(default=None,min_length=16,max_length=80,pattern=r'^[a-zA-Z0-9_-]+$')
    start_us:StrictInt=Field(ge=0)
    end_us:StrictInt|None=Field(default=None,ge=0)
    captions_visible:StrictBool=True
    overlays_visible:StrictBool=True
    audio_role:Literal['mix','voice','bgm','ambience','sfx']='mix'

def prepare(state,request):
    if state['revision']!=request.expected_revision:raise ValueError('Stale project revision')
    if state.get('fx_config'):raise ValueError('Legacy effects require the full shared export; native playback cannot omit them')
    timeline=legacy_state_to_timeline(state)
    total=output_frame_count(timeline.duration_us,timeline.fps_num,timeline.fps_den)
    budget=min(MAX_US,MAX_FRAMES*1000000*timeline.fps_den//timeline.fps_num)
    end=request.end_us if request.end_us is not None else min(timeline.duration_us,request.start_us+budget)
    start=request.start_us
    if total and 0<=start<end<=timeline.duration_us:
        start=min(start,output_frame_time_us(total-1,timeline.fps_num,timeline.fps_den))
    first,stop=frame_window(timeline,start,end)
    public={'policy':'saved-native-playback-v1','client_request':request.request_key,'revision':state['revision'],
            'first_frame':first,'stop_frame':stop,'frames':stop-first,'total_frames':total,
            'fps_num':timeline.fps_num,'fps_den':timeline.fps_den,
            'output_start_us':output_frame_time_us(first,timeline.fps_num,timeline.fps_den),
            'output_stop_us':output_frame_time_us(stop,timeline.fps_num,timeline.fps_den),
            'duration_seconds':float(Fraction((stop-first)*timeline.fps_den,timeline.fps_num)),
            'requested_start_us':request.start_us,'requested_end_us':end,
            'captions_visible':request.captions_visible,'overlays_visible':request.overlays_visible,
            'audio_role':request.audio_role,'state_sha256':object_sha256(state),
            'implementation_sha256':object_sha256([content_sha256(__file__),content_sha256(native_review.__file__),content_sha256(Path(__file__).resolve().parents[1]/'editing_core/api.py')]),
            'scope':'Saved native video and edited mix, bounded review window; no project mutation or final delivery claim.'}
    return public

def submit(manager,runtime,state,request):
    public=prepare(state,request)
    def current():
        if object_sha256(manager.get_state())!=public['state_sha256']:raise ValueError('Project changed during native playback preparation')
    timeline=legacy_state_to_timeline(state)
    tail=timeline.duration_us if public['stop_frame']==output_frame_count(timeline.duration_us,timeline.fps_num,timeline.fps_den) else None
    def existing():
        if request.request_key is None:return None
        for row in runtime.jobs.values():
            if row.get('review',{}).get('client_request')==request.request_key:
                if object_sha256(row['review'])!=object_sha256(public):raise ValueError('Playback request identity was reused for another review')
                return {'job':runtime.status(row['id']),'review':row['review']}
        return None
    with runtime.lock:
        found=existing()
        if found:return found
        try:
            job=submit_native(runtime,state,lambda:manager.get_state()['revision'],public,current,
                captions_visible=request.captions_visible,overlays_visible=request.overlays_visible,
                audio_role=request.audio_role,tail_duration_us=tail)
        except Exception:
            found=existing()
            if found:return found
            raise
        return {'job':job,'review':public}
