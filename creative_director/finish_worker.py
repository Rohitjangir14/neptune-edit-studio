"""Supervised finishing adapters: existing canonical engine and shared renderer only."""
import copy,json,time,hashlib,shutil
from pathlib import Path
import cv2,numpy as np
from editing_core.adapters import legacy_state_to_timeline,timeline_to_legacy_state
from editing_core.actions import EditAction,EditPlan
from editing_core.engine import EditEngine
from editing_core.models import CanonicalTimeline
from editing_core.media import resolve_canonical_media
from editing_core.provenance import content_sha256,object_sha256
from media_probe import probe_video_color_profile
from performance_pipeline.runtime import Runtime

def project(state,actions,style_context=None,color_identity=None):
    p=EditPlan(expected_revision=state['revision'],actions=actions,origin='model_assisted',summary='Reviewed coherent finishing, existing canonical tools')
    if style_context:
        p.evidence.append({'creative_style_recipe':copy.deepcopy(style_context)})
    if color_identity:
        p.evidence.append({'sequence_color_identity':copy.deepcopy(color_identity)})
    r=EditEngine().dry_run(state,p)
    if not r['valid']:raise ValueError(str(r['rejected_actions']))
    return timeline_to_legacy_state(CanonicalTimeline.model_validate(r['timeline']),state),p

def evidence(state,out,runtime_root):
    timeline=legacy_state_to_timeline(state);w,h=timeline.output_settings['width'],timeline.output_settings['height']
    runtime=Runtime(runtime_root,gpu=True);reader=runtime.reader(runtime.snapshot(state),w,h);images={};shots=[]
    try:
        for clip in timeline.track('video').items:
            if not clip.enabled:continue
            samples=[]
            for ratio in (.08,.5,.92):
                us=clip.timeline_start_us+round((clip.timeline_end_us-clip.timeline_start_us)*ratio)
                frame=reader.read(us)
                if frame is None:raise ValueError('Current source pixels unavailable')
                iid='f_'+object_sha256([clip.item_id,us,object_sha256(clip.model_dump(mode='json'))])[:24]
                ok,data=cv2.imencode('.png',frame)
                if not ok:raise ValueError('Source evidence encoding failed')
                b=data.tobytes();(out/(iid+'.png')).write_bytes(b)
                source_us=clip.source_in_us+round((us-clip.timeline_start_us)*clip.speed_num/clip.speed_den)
                images[iid]={'id':iid,'sha256':hashlib.sha256(b).hexdigest(),'clip_id':clip.item_id,'media_id':clip.media_id,'output_us':us,'source_us':source_us,'width':w,'height':h,'view':'Current canonical picture, including existing color/framing'}
                y=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY);samples.append({'output_us':us,'mean_luma_code':float(np.mean(y)),'luma_p10_p50_p90':[float(x) for x in np.percentile(y,[10,50,90])]})
            shots.append({'clip_id':clip.item_id,'item_id':clip.item_id,'media_id':clip.media_id,'name':timeline.media[clip.media_id].original_name,'start_us':clip.timeline_start_us,'end_us':clip.timeline_end_us,'source_in_us':clip.source_in_us,'source_out_us':clip.source_out_us,'locked':clip.locked,'properties':clip.properties,'transform':clip.transform.model_dump(mode='json'),'image_ids':[i for i,r in images.items() if r['clip_id']==clip.item_id],'measurements':samples})
    finally:reader.release();runtime.close()
    return images,shots

def run_finish(job):
    start=time.perf_counter();out=Path(job['directory']);out.mkdir(parents=True,exist_ok=True);state=job['state'];tl=legacy_state_to_timeline(state)
    if job['stage']=='finish_evidence':
        images,shots=evidence(state,out,job['runtime_root'])
        profiles={m:probe_video_color_profile(resolve_canonical_media(a.resolver_uri)).model_dump(mode='json') for m,a in tl.media.items() if any(c.media_id==m for c in tl.track('video').items)}
        return {'images':images,'shots':shots,'profiles':profiles,'wall_seconds':time.perf_counter()-start,'audio_evidence':{'policy':'Existing canonical soundtrack retained exactly','items':[i.model_dump(mode='json') for i in tl.track('audio').items],'mix':tl.project_settings.get('audio_mix'),'listening':'No installed audio-perception provider; acoustic measurements are not hearing'}}
    if job['stage']=='finish_design':
        from .finish_color import build_color_action
        from .finish_typography import prepare_typography_candidates
        proposal=job['proposal'];clips={c.item_id:c for c in tl.track('video').items};actions=[]
        from .finish_contracts import FinishProposal
        from .color_identity import bind_identity
        identity=bind_identity(FinishProposal.model_validate(proposal),clips,job.get('images',{}),tl.media)
        if identity != job.get('color_identity'):
            raise ValueError('Finishing colour identity binding changed before design')
        if identity:
            root=(Path(job['review_root'])/'evidence').resolve()
            for iid in {iid for shot in proposal['shots'] for iid in shot['image_ids']}:
                path=(root/(iid+'.png')).resolve()
                if not path.is_relative_to(root) or content_sha256(path)!=job['images'][iid]['sha256']:
                    raise ValueError('Colour identity source image pixels changed before design')
        style_context=job.get('style_context')
        from color_vnext.progression import LookProgression,validate_music
        progression=LookProgression.model_validate(proposal['progression']) if proposal.get('progression') is not None else None
        validate_music(tl,progression,resolve_canonical_media)
        groups={cid:g['group_id'] for g in (style_context or {}).get('groups',[]) for cid in g['clip_ids']}
        for s in proposal['shots']:
            c=clips[s['clip_id']];a=tl.media[c.media_id];actual=content_sha256(resolve_canonical_media(a.resolver_uri))
            color=build_color_action(c,a,s.get('color'),profile=job['profiles'][c.media_id],source_sha256=actual,actor=proposal['actor'],image_ids=s['image_ids'],reason=s['reason'],shared_look=proposal.get('shared_look'),shared_amount=s['shared_amount'],group_id=groups.get(c.item_id,'finish_'+object_sha256(proposal.get('shared_look'))[:12]),evidence={'sequence_rationale':proposal['rationale'],'style_direction':style_context} if style_context else {'sequence_rationale':proposal['rationale']},color_identity=job.get('color_identity'),color_exception=s.get('color_exception',''))
            if color:
                if progression is not None:color.parameters['grade']['progression']=progression.model_dump(mode='json')
                actions.append(color)
            if s.get('transform'):
                actions.append(EditAction(action_type='SET_TRANSFORM',target_ids=[c.item_id],parameters=s['transform'],reason=s['reason'],origin='model_assisted',evidence=[{'image_ids':s['image_ids'],'actor':proposal['actor']}]))
        candidate,base_plan=project(state,actions,style_context,identity)
        # Native grade/framing evidence is reviewed before paying for a full movie.
        images,shots=evidence(candidate,out,job['runtime_root'])
        typography=None
        if proposal['typography']:
            typography=prepare_typography_candidates(candidate,out/'type',job['request']['brief'],proposal['typography'])
        return {'base_plan':base_plan.model_dump(mode='json'),'candidate':candidate,'images':images,'shots':shots,'typography':typography,'directory':str(out),'wall_seconds':time.perf_counter()-start,'human_acceptance':False}
    design=job['design'];proposal=job['proposal'];review=job['finish_review'];actions=[EditAction.model_validate(a) for a in design['base_plan']['actions']];type_report=None
    if design.get('typography'):
        from .finish_typography import compile_reviewed_typography
        type_report=compile_reviewed_typography(design['candidate'],Path(design['directory'])/'type',design['typography']['preparation_id'],review['typography_review'],review['actor'])
        actions += [EditAction.model_validate(a) for a in type_report['plan']['actions']]
    from .finish_audio import compile_audio_cues
    interim,_=project(state,actions,job.get('style_context'),job.get('color_identity'))
    audio_actions,audio_report=compile_audio_cues(interim,proposal['cues'],images=job['images'],actor=review['actor'])
    actions+=audio_actions;candidate,plan=project(state,actions,job.get('style_context'),job.get('color_identity'))
    # Finishing never silently replans the song, editorial timing or source ranges.
    after=legacy_state_to_timeline(candidate)
    originals=[c.model_dump(mode='json') for c in tl.track('audio').items]
    after_originals=[c.model_dump(mode='json') for c in after.track('audio').items if c.item_id in {x.item_id for x in tl.track('audio').items}]
    if originals!=after_originals or tl.project_settings.get('audio_mix')!=after.project_settings.get('audio_mix'):raise ValueError('Finishing changed the existing soundtrack graph')
    runtime=Runtime(job['runtime_root'],gpu=True);metrics={}
    try:
        for label,c in (('original',state),('draft',candidate)):
            v=runtime.submit(c,lambda:state['revision'],max_side=640)
            while True:
                status=runtime.status(v['id'])
                if status['phase'] in ('failed','cancelled'):raise RuntimeError('Finishing render failed: '+str(status.get('error')))
                if status['phase']=='completed':break
                time.sleep(.05)
            shutil.copy2(runtime.root/'jobs'/v['id']/status['files']['video'],out/(label+'.mp4'));metrics[label]=status
    finally:runtime.close()
    images,_=evidence(candidate,out,job['runtime_root'])
    return {'plan':plan.model_dump(mode='json'),'candidate':candidate,'images':images,'metrics':metrics,'audio_report':audio_report,'typography_report':type_report,'video_hashes':{label:content_sha256(out/(label+'.mp4')) for label in ('original','draft')},'wall_seconds':time.perf_counter()-start,'baseline':'Exact existing edit including previous grades and unchanged music','finishing_assessment':review['assessment'],'human_acceptance':False}
