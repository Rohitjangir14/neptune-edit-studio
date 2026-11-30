"""Continuous native Type/audio drafts, executed by the existing Runtime owner."""
import io,time,wave
from fractions import Fraction
from pathlib import Path
from .delivery import choose,_load
from editing_core.actions import EditPlan
from editing_core.adapters import legacy_state_to_timeline,timeline_to_legacy_state
from editing_core.engine import EditEngine
from editing_core.models import CanonicalTimeline
from editing_core.provenance import object_sha256,content_sha256,save_manifest
from editing_core.timebase import output_frame_count,output_frame_time_us
from owned_process import run as owned_run
from editing_core.export_validation import validate_source_endpoints

POLICY='native-type-motion-review-v1'
MAX_US=12000000
MAX_FRAMES=360
MAX_PNG_BYTES=256*1024*1024
from performance_pipeline.native_review import frame_window,crop_mix,check_movie,submit_native

def prepare(state,store,job_id,delivery_id,alternative_id,*,replacement_text=None,copy_confirmed=False,start_us=None,end_us=None):
    if state.get('fx_config'):raise ValueError('Legacy fx_config effects require the full shared export; moving review stopped to avoid losing saved effects')
    review,_=_load(state,store,job_id,delivery_id)
    alt=next((a for a in review.alternatives if a.alternative_id==alternative_id),None)
    if alt is None:raise ValueError('Choose words from the current creative delivery')
    if (start_us is None)!=(end_us is None):raise ValueError('Provide both motion review boundaries')
    start_us=alt.start_us if start_us is None else start_us;end_us=alt.end_us if end_us is None else end_us
    if not alt.start_us<=start_us<end_us<=alt.end_us:raise ValueError('Motion section must remain within the selected text window')
    timeline=legacy_state_to_timeline(state);first,stop=frame_window(timeline,start_us,end_us)
    result=choose(state,store,job_id,delivery_id,alternative_id,replacement_text=replacement_text,copy_confirmed=copy_confirmed)
    dry=EditEngine().dry_run(state,EditPlan.model_validate(result['plan']))
    if not dry['valid']:raise ValueError('Canonical editor rejected the motion draft')
    candidate=timeline_to_legacy_state(CanonicalTimeline.model_validate(dry['timeline']),state)
    public={'policy':POLICY,'job_id':job_id,'delivery_id':delivery_id,'choice':alternative_id,'plan_sha256':result['plan_sha256'],
            'revision':state['revision'],'first_frame':first,'stop_frame':stop,'frames':stop-first,
            'fps_num':timeline.fps_num,'fps_den':timeline.fps_den,'output_start_us':output_frame_time_us(first,timeline.fps_num,timeline.fps_den),
            'requested_start_us':start_us,'requested_end_us':end_us,'duration_seconds':float(Fraction((stop-first)*timeline.fps_den,timeline.fps_num)),
            'omitted':result['omitted'],'manual_rewrite':result['manual_rewrite'],
            'limits':['Native picture frames with the saved edited mix; encoded review only, not a final export.',
                      'No automatic song, beat, emotion or human creative acceptance claim. Complete saved mix may need to render before cropping.']}
    return candidate,public

def submit(manager,store,runtime,state,candidate,public):
    original_sha=object_sha256(state)
    def current():
        current=manager.get_state()
        if current.get('revision')!=state['revision'] or object_sha256(current)!=original_sha:raise ValueError('Project changed during motion review')
        store.current(current,public['job_id'])
    return submit_native(runtime,candidate,lambda:manager.get_state()['revision'],public,current,
        source_check=validate_source_endpoints,movie_check=check_movie,encode=owned_run)
