"""Bounded editorial stages executed by the existing supervised Reel worker."""
import copy,time,shutil
from pathlib import Path
from editing_core.provenance import content_sha256,object_sha256

def run_editorial(job):
    stage=job['stage'];out=Path(job['directory']);out.mkdir(parents=True,exist_ok=True)
    if stage=='editorial_packet':
        from .story_evidence import prepare_packet
        source=next(a for a in job['sources'] if a['media_id']==job['packet_request']['media_id'])
        return prepare_packet(source,job['packet_request'],job['packet_root'])
    if stage=='editorial_prepare':
        from .reel_worker import run
        return run({**job,'stage':'prepare'})
    prepared=copy.deepcopy(job['prepared'])
    if not prepared:raise ValueError('Exact prepared candidate required')
    if stage=='editorial_window':
        from .local_preview import render_window
        p=job['window_request']
        return render_window(prepared['candidate'],p['start_us'],p['end_us'],out,job['runtime_root'],p['max_side'],p['include_audio'])
    if stage=='editorial_score':
        from .motion_score import compile_score,preflight_score
        from editing_core.actions import EditAction,EditPlan
        from editing_core.engine import EditEngine
        from editing_core.adapters import legacy_state_to_timeline,timeline_to_legacy_state
        from editing_core.models import CanonicalTimeline
        tl=legacy_state_to_timeline(prepared['candidate']);actions=EditPlan.model_validate(prepared['plan']).actions
        # Remove the last prepared score as a unit, avoiding merged obsolete keys.
        old=set(prepared.get('score_layer_ids',[]))
        actions=[a for a in actions if a.parameters.get('layer',{}).get('layer_id') not in old]
        source_plan=EditPlan.model_validate(prepared['plan']);source_plan.actions=list(actions)
        source_dry=EditEngine().dry_run(job['state'],source_plan)
        if not source_dry['valid']:raise ValueError(str(source_dry['rejected_actions']))
        source_state=timeline_to_legacy_state(CanonicalTimeline.model_validate(source_dry['timeline']),job['state'])
        groups=[];layers=[];accepted=True
        intervals=[]
        for n,score in enumerate(job['scores']):
            if any(score['start_us']<e and score['end_us']>s for s,e in intervals):raise ValueError('Overlapping independent graphic groups need one coordinated score')
            intervals.append((score['start_us'],score['end_us']))
            from performance_pipeline.runtime import Runtime
            pre_runtime=Runtime(job['runtime_root'],gpu=True)
            try:pre=preflight_score(score,pre_runtime.snapshot(source_state),job['runtime_root'],out/('group_'+str(n)),runtime=pre_runtime)
            finally:pre_runtime.close()
            groups.append(pre);accepted=accepted and bool(pre.get('accepted',pre.get('valid',False)))
            compiled=compile_score(score,job['request']['width'],job['request']['height'],tl.fps_num,tl.fps_den)
            layers.extend(compiled)
            for layer in compiled:
                data=layer.model_dump(mode='json') if hasattr(layer,'model_dump') else layer
                actions.append(EditAction(action_type='ADD_COMPOSITION_LAYER',parameters={'layer':data},origin='model_assisted',reason=score['rationale'],metadata={'creative_actor':score['actor'],'motion_score_group':score['group_id']}))
        plan=EditPlan.model_validate(prepared['plan']);plan.actions=actions
        dry=EditEngine().dry_run(job['state'],plan)
        if not dry['valid']:raise ValueError(str(dry['rejected_actions']))
        candidate=timeline_to_legacy_state(CanonicalTimeline.model_validate(dry['timeline']),job['state'])
        review={'accepted':accepted,'groups':groups,'scores':job['scores'],'plan_sha256':object_sha256(plan.model_dump(mode='json')),'creative_acceptance':False,'human_acceptance':False,'reason':'All-frame technical preflight; real local/full motion review still required'}
        if accepted:prepared.update(plan=plan.model_dump(mode='json'),candidate=candidate,score_layer_ids=[l.layer_id if hasattr(l,'layer_id') else l['layer_id'] for l in layers],scores=job['scores'])
        return {'accepted':accepted,'prepared':prepared,'review':review}
    if stage!='editorial_render':raise ValueError('Unknown editorial stage')
    from performance_pipeline.runtime import Runtime
    from editing_core.adapters import legacy_state_to_timeline
    import cv2
    started=time.perf_counter();runtime=Runtime(job['runtime_root'],gpu=True);metrics={};images={}
    try:
        for label,candidate in (('original',prepared['baseline']),('draft',prepared['candidate'])):
            submitted=runtime.submit(candidate,lambda:job['state']['revision'],max_side=640,final=False)
            while True:
                status=runtime.status(submitted['id'])
                if status['phase'] in ('failed','cancelled'):raise RuntimeError('Renderer failed: '+str(status.get('error')))
                if status['phase']=='completed':break
                time.sleep(.05)
            shutil.copyfile(runtime.root/'jobs'/submitted['id']/status['files']['video'],out/(label+'.mp4'));metrics[label]=status
        candidate=prepared['candidate'];tl=legacy_state_to_timeline(candidate)
        reader=runtime.reader(runtime.snapshot(candidate),job['request']['width'],job['request']['height'])
        try:
            for clip in tl.track('video').items:
                for ratio in (.15,.5,.85):
                    us=clip.timeline_start_us+round((clip.timeline_end_us-clip.timeline_start_us)*ratio);frame=reader.read(us)
                    ok,data=cv2.imencode('.png',frame)
                    if not ok:raise RuntimeError('Proof frame encoding failed')
                    iid='d_'+object_sha256([clip.item_id,us,data.tobytes().hex()])[:24];(out/(iid+'.png')).write_bytes(data.tobytes())
                    images[iid]={'id':iid,'sha256':content_sha256(out/(iid+'.png')),'media_id':clip.media_id,'output_us':us,'width':frame.shape[1],'height':frame.shape[0]}
        finally:reader.release()
    finally:runtime.close()
    return {'plan':prepared['plan'],'candidate':prepared['candidate'],'audio_report':prepared['audio_report'],'images':images,'metrics':metrics,'video_hashes':{k:content_sha256(out/(k+'.mp4')) for k in ('original','draft')},'wall_seconds':time.perf_counter()-started,'provenance':{'editorial_tools':'reviewed source moments and coordinated canonical motion score','human_acceptance':False,'autonomous_creative_calls':0}}
