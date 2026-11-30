"""Supervised source/sequence work. This process has no ProjectManager writer.

Native decode, NumPy, audio analysis and rendering faults stop this job, not Studio.
All timeline changes are dry-run canonical actions; only the parent may commit.
"""
import copy, json, os, sys, time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

def run(job):
    if job['stage'].startswith('editorial_'):
        from creative_director.editorial_worker import run_editorial
        return run_editorial(job)
    if job['stage'].startswith('finish_'):
        from creative_director.finish_worker import run_finish
        return run_finish(job)
    import cv2, numpy as np
    from editing_core.provenance import content_sha256, object_sha256
    from editing_core.models import MediaAsset, CanonicalTimeline
    from editing_core.actions import EditPlan, EditAction, PlanOrigin
    from editing_core.engine import EditEngine
    from editing_core.adapters import legacy_state_to_timeline, timeline_to_legacy_state
    from editing_core.media import resolve_canonical_media
    from editing_core.pts_decoder import PTSDecoder
    from editing_core.source_clock import presentation_index, frame_at
    from selects_engine.models import SelectsBudget, SourceMoment, OrderedSelectSequence
    from selects_engine.session import MultiSourceSelectsSession
    from selects_engine.analyzer import MomentAnalyzer
    from selects_engine.plan_builder import SelectsPlanBuilder
    from editing_core.smart_reframe import FramingMode
    from media_probe import probe_video_color_profile
    if job['stage']=='register':
        from selects_engine.session import register_media_path
        from audio_intelligence.assets import register_audio
        registered=[]
        for uri in job['uris']:
            path=resolve_canonical_media(uri)
            if job.get('kind')=='music': registered.append(register_audio(uri,{'status':'user_supplied'}).model_dump(mode='json'));continue
            if Path(path).suffix.lower() in {'.png','.jpg','.jpeg','.webp','.bmp'}:
                frame=cv2.imread(path,cv2.IMREAD_COLOR)
                if frame is None:raise ValueError('Unsupported or unreadable photograph')
                digest=content_sha256(path)
                registered.append(MediaAsset(media_id='media_'+digest[:16],resolver_uri=uri,original_name=Path(uri).name,fingerprint=digest,duration_us=6_000_000,width=frame.shape[1],height=frame.shape[0],fps_num=30,fps_den=1,has_audio=False,probe_status='probed_valid').model_dump(mode='json'))
            else:registered.append(register_media_path(uri).model_dump(mode='json'))
        return {'sources':registered}
    out=Path(job['directory']);out.mkdir(parents=True,exist_ok=True)
    started=time.perf_counter();state=job['state'];request=job['request'];sources=[MediaAsset.model_validate(a) for a in job['sources']]
    source_audio_policy=request.get('source_audio_policy','preserve')
    if source_audio_policy not in ('preserve','music_only'):raise ValueError('Unsupported source-audio policy')
    for a in sources:
        if content_sha256(resolve_canonical_media(a.resolver_uri))!=a.fingerprint: raise ValueError('Source bytes changed')
    if job['stage']=='analyze':
        session=MultiSourceSelectsSession(budget=SelectsBudget(target_duration_us=round(request['target_seconds']*1e6)),analyzer=MomentAnalyzer(cache_dir=job['analysis_cache']))
        videos=[a for a in sources if Path(a.resolver_uri).suffix.lower() not in {'.png','.jpg','.jpeg','.webp','.bmp'}]
        if videos:
            report,plan,sequence=session.run(videos,expected_revision=state['revision'],current_timeline=legacy_state_to_timeline(state))
            analysis=report.model_dump(mode='json');suggested=[{'media_id':m.media_id,'start_us':m.source_start_us,'end_us':m.source_end_us,'reason':m.score_breakdown.explanation if m.score_breakdown else 'Technically usable source interval'} for m in sequence.items]
        else: analysis={'warnings':['Still photographs require reviewed hold durations'],'all_moments':[]};suggested=[]
        images={};profiles={}
        for a in sources:
            path=resolve_canonical_media(a.resolver_uri);still=Path(path).suffix.lower() in {'.png','.jpg','.jpeg','.webp','.bmp'}
            profiles[a.media_id]=probe_video_color_profile(path).model_dump(mode='json')
            stamps=None if still else presentation_index(path);decoder=None if still else PTSDecoder(path,stamps)
            try:
                times=[min(a.duration_us-1,round(a.duration_us*r)) for r in (.05,.25,.5,.75,.95)]
                times += [round((s['start_us']+s['end_us'])/2) for s in suggested if s['media_id']==a.media_id]
                for us in sorted(set(times)):
                    index=0 if still else frame_at(stamps,us)
                    frame=cv2.imread(path,cv2.IMREAD_COLOR) if still else decoder.read(index)
                    if frame is None: raise ValueError('Evidence source frame unavailable')
                    ok,data=cv2.imencode('.png',frame)
                    if not ok: raise ValueError('Image encoding failed')
                    digest=object_sha256([a.fingerprint,index,us]);iid='r_'+digest[:24];b=data.tobytes();(out/(iid+'.png')).write_bytes(b)
                    images[iid]={'id':iid,'sha256':__import__('hashlib').sha256(b).hexdigest(),'media_id':a.media_id,'source_us':0 if still else round(float(stamps[index])*1e6),'source_frame_index':index,'width':frame.shape[1],'height':frame.shape[0]}
            finally:
                if decoder: decoder.close()
            if still: suggested.append({'media_id':a.media_id,'start_us':0,'end_us':min(a.duration_us,4_000_000),'reason':'Still photograph; hold length is an editable technical suggestion'})
        for s in suggested: s['image_ids']=[i for i,r in images.items() if r['media_id']==s['media_id']]
        return {'images':images,'profiles':profiles,'analysis':analysis,'suggested_shots':suggested,'cache':session.analyzer.cache_stats,'wall_seconds':time.perf_counter()-started}

    if job['stage']=='export':
        from performance_pipeline.runtime import Runtime
        import shutil
        candidate=job['candidate']
        if not candidate:raise ValueError('Exact reviewed candidate required for export')
        runtime=Runtime(job['runtime_root'],gpu=True)
        try:
            v=runtime.submit(candidate,lambda:state['revision'],max_side=640,final=True)
            while True:
                status=runtime.status(v['id'])
                if status['phase'] in ('failed','cancelled'):raise RuntimeError('Renderer failed: '+str(status.get('error')))
                if status['phase']=='completed':break
                time.sleep(.05)
            shutil.copy2(runtime.root/'jobs'/v['id']/status['files']['video'],out/'export.mp4')
        finally:runtime.close()
        return {'candidate_sha256':object_sha256(candidate),'metrics':{'export':status},'video_hashes':{'export':content_sha256(out/'export.mp4')},'wall_seconds':time.perf_counter()-started}
    proposal=job['proposal'];shots=proposal['shots'];assets={a.media_id:a for a in sources};engine=EditEngine();tl=legacy_state_to_timeline(state)
    actions=[]
    if tl.duration_us:
        actions.append(EditAction(action_type='REMOVE_RANGE',interval={'start_us':0,'end_us':tl.duration_us},parameters={'ripple':True},reason='Explicitly requested replacement with a new editable Reel'))
    actions.extend([EditAction(action_type='CLEAR_UNUSED_MEDIA',reason='Explicit new Reel clears only unused old media metadata after protected timeline removal; files and undo history remain intact'),EditAction(action_type='SET_OUTPUT_FORMAT',parameters={'width':request['width'],'height':request['height'],'fps_num':30,'fps_den':1},reason='Requested Reel canvas and canonical frame clock'),EditAction(action_type='UPDATE_PROJECT_SETTINGS',parameters={'heading':{'enabled':False}},reason='New Reel does not inherit unrelated legacy global headings')])
    for action in actions:
        action.origin=PlanOrigin.RULE if proposal['actor']['kind']=='rule' else PlanOrigin.MODEL_ASSISTED
        action.metadata['creative_actor']=proposal['actor']
    def project(steps):
        p=EditPlan(expected_revision=state['revision'],actions=steps);r=engine.dry_run(state,p)
        if not r['valid']: raise ValueError(str(r['rejected_actions']))
        return timeline_to_legacy_state(CanonicalTimeline.model_validate(r['timeline']),state)
    empty=project(actions);emptytl=legacy_state_to_timeline(empty)
    moments=[SourceMoment(moment_id='reviewed_'+str(i),media_id=s['media_id'],source_start_us=s['start_us'],source_end_us=s['end_us'],duration_us=s['end_us']-s['start_us'],evidence=[{'image_ids':s['image_ids'],'actor':proposal['actor'],'reason':s['reason']}]) for i,s in enumerate(shots)]
    seq=OrderedSelectSequence(items=moments,total_duration_us=sum(m.duration_us for m in moments),ordering_strategy='attached_review' if proposal['actor']['kind']!='rule' else 'technical_selects')
    assembly=SelectsPlanBuilder().build_plan(seq,assets,state['revision'],emptytl,clear_existing=False,default_framing_mode=FramingMode.CONTAIN,include_audio=source_audio_policy!='music_only')
    for i,a in enumerate(assembly.actions):
        a.parameters['item_id']='reel_shot_'+str(i);a.origin=PlanOrigin.RULE if proposal['actor']['kind']=='rule' else PlanOrigin.MODEL_ASSISTED;a.reason=shots[i]['reason'];a.metadata['creative_actor']=proposal['actor']
        from creative_director.reel_contracts import ReviewedFraming
        framing=ReviewedFraming.model_validate({key:shots[i][key] for key in ('framing_mode','transform') if key in shots[i]})
        if framing.framing_mode=='MANUAL':
            transform=framing.transform.model_dump(mode='json')
            a.parameters.update(transform=transform,framing_mode='MANUAL');a.metadata['framing_mode']='MANUAL'
            a.metadata['reviewed_framing']={'mode':'MANUAL','transform':copy.deepcopy(transform),'basis':'Explicit operator review; no automatic subject tracking'}
        elif framing.framing_mode=='COVER':
            from editing_core.smart_reframe import compute_clip_framing
            asset=assets[shots[i]['media_id']]
            transform,mode=compute_clip_framing(asset,shots[i]['start_us'],shots[i]['end_us'],request['width'],request['height'],mode=FramingMode.COVER,video_path=resolve_canonical_media(asset.resolver_uri))
            a.parameters.update(transform=transform.model_dump(),framing_mode=mode.value);a.metadata['framing_mode']=mode.value
    actions+=assembly.actions;base=project(actions)
    audio_report={'status':'no_music','limitations':['No soundtrack supplied']}
    if request.get('music_uri'):
        from audio_intelligence.director import AudioDirector
        audio=AudioDirector(cache_dir=job['audio_cache']).plan(base,request['music_uri'],request['music_rights'],align_cuts=proposal.get('align_cuts',False),source_audio_policy=source_audio_policy)
        audio_report=audio['report']
        if audio['plan']: actions += EditPlan.model_validate(audio['plan']).actions
    baseline=project(actions)
    from color_vnext.contracts import Stack
    from sequence_color.contracts import Grade
    from core_contracts import ColorSourceProfile
    for i,s in enumerate(shots):
        color=s.get('color')
        if not color: continue
        color=copy.deepcopy(color);assumed=color.pop('assumed_sdr',False)
        color['technical']['interpretation']='reviewed_sdr_assumption' if assumed else 'metadata_sdr'
        color['provenance']={'workflow':'creative-director-reel-1','actor':proposal['actor'],'image_ids':s['image_ids'],'source_sha256':assets[s['media_id']].fingerprint,'reason':s['reason'],'acceptance':'draft_not_human_qualified'}
        stack=Stack.model_validate(color)
        grade=Grade(source_sha256=assets[s['media_id']].fingerprint,profile=ColorSourceProfile.model_validate(job['profiles'][s['media_id']]),vnext=stack,look='Reviewed Reel direction',group_id='reel_'+str(i))
        actions.append(EditAction(action_type='SET_SEQUENCE_COLOR',target_ids=['reel_shot_'+str(i)],parameters={'grade':grade.model_dump(mode='json')},origin='model_assisted',reason=s['reason'],evidence=[{'image_ids':s['image_ids'],'actor':proposal['actor']}]))
    candidate=project(actions);plan=EditPlan(expected_revision=state['revision'],actions=actions,origin='rule' if proposal['actor']['kind']=='rule' else 'model_assisted',summary=proposal['rationale'] or 'Measured editable Reel draft',evidence=[{'creative_actor':proposal['actor'],'uncertainties':proposal['uncertainties']}])
    if job['stage']=='prepare':
        return {'plan':plan.model_dump(mode='json'),'candidate':candidate,'baseline':baseline,'audio_report':audio_report,'wall_seconds':time.perf_counter()-started}
    from performance_pipeline.runtime import Runtime
    import shutil
    runtime=Runtime(job['runtime_root'],gpu=True);metrics={};images={}
    try:
        states={'original':baseline,'draft':candidate} if job['stage']=='draft' else {'export':candidate}
        for label,c in states.items():
            v=runtime.submit(c,lambda:state['revision'],max_side=640,final=label=='export')
            while True:
                status=runtime.status(v['id'])
                if status['phase'] in ('failed','cancelled'): raise RuntimeError('Renderer failed: '+str(status.get('error')))
                if status['phase']=='completed': break
                time.sleep(.05)
            src=runtime.root/'jobs'/v['id']/status['files']['video'];shutil.copy2(src,out/(label+'.mp4'));metrics[label]=status
        if job['stage']=='draft':
            from editing_core.rendering import TimelineFrameReader
            t=legacy_state_to_timeline(candidate);reader=TimelineFrameReader(t,resolve_canonical_media,request['width'],request['height'])
            try:
                for clip in t.track('video').items:
                    for ratio in (.15,.5,.85):
                        us=clip.timeline_start_us+round((clip.timeline_end_us-clip.timeline_start_us)*ratio);frame=reader.read(us)
                        ok,data=cv2.imencode('.png',frame)
                        if not ok:raise RuntimeError('Rendered evidence encoding failed')
                        iid='d_'+object_sha256([clip.item_id,us,data.tobytes().hex()])[:24];b=data.tobytes();(out/(iid+'.png')).write_bytes(b)
                        images[iid]={'id':iid,'sha256':__import__('hashlib').sha256(b).hexdigest(),'media_id':clip.media_id,'output_us':us,'width':frame.shape[1],'height':frame.shape[0]}
            finally: reader.release()
    finally:runtime.close()
    return {'plan':plan.model_dump(mode='json'),'candidate':candidate,'audio_report':audio_report,'images':images,'metrics':metrics,'video_hashes':{k:content_sha256(out/(k+'.mp4')) for k in states},'wall_seconds':time.perf_counter()-started}

if __name__=='__main__':
    path=Path(sys.argv[1]);job=json.loads(path.read_text(encoding='utf8'))
    try:result=run(job)
    except Exception as exc:
        __import__('traceback').print_exc();result={'error':str(exc)[:2000]}
    target=Path(job['directory'])/'result.json';tmp=target.with_suffix('.tmp');tmp.write_text(json.dumps(result,allow_nan=False),encoding='utf8');os.replace(tmp,target)
