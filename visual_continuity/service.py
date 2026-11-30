"""Review real two-source boundaries without a parallel editing system."""
import copy,json,math,os,shutil,time,uuid,threading
from pathlib import Path
import cv2
from editing_core.adapters import legacy_state_to_timeline, timeline_to_legacy_state
from editing_core.actions import EditAction, EditPlan
from editing_core.engine import EditEngine
from editing_core.models import CanonicalTimeline
from editing_core.provenance import content_sha256, object_sha256
from editing_core.rendering import TimelineFrameReader, output_dimensions
from editing_core.transitions import BoundaryTransition
from editing_core.timebase import output_frame_count
from performance_pipeline.runtime import shared_runtime
from .analysis import SourceEvidence, relationship
from .contracts import Prepare, Candidate, Acceptance
from job_manager import atomic_job_json,ACTIVE_STATUSES

POLICY='visual-continuity-reviewed-1'
def identity(state):return object_sha256({k:v for k,v in state.items() if k!='last_modified'})

class Continuity:
    def __init__(self,manager,root='data/visual_continuity',resolve=None,runtime=None):
        from editing_core.media import resolve_canonical_media
        self.manager=manager;self.root=Path(root).resolve();self.resolve=resolve or resolve_canonical_media
        self._runtime=runtime;self.sources=SourceEvidence(self.root/'source_evidence')
        self.lock=threading.RLock();self.cancel_waiters={}
    @property
    def runtime(self):
        if self._runtime is None:self._runtime=shared_runtime()
        return self._runtime
    def directory(self,rid):
        if len(rid)!=32 or any(c not in '0123456789abcdef' for c in rid):raise ValueError('Invalid continuity review ID')
        return self.root/'reviews'/rid
    def save(self,record):
        folder=self.directory(record['id']);folder.mkdir(parents=True,exist_ok=True)
        value=copy.deepcopy(record);value['record_sha256']=object_sha256(value)
        atomic_job_json(folder/'review.json',value)
    def load(self,rid):
        record=json.loads((self.directory(rid)/'review.json').read_text(encoding='utf-8'))
        seal=record.pop('record_sha256')
        if record['id']!=rid or object_sha256(record)!=seal:raise ValueError('Continuity record changed')
        if record['status']=='cancel_requested':
            phases=[self.runtime.status(jid)['phase'] for jid in record.get('motion',{}).get('jobs',{}).values()]
            if not any(phase in ACTIVE_STATUSES for phase in phases):
                record['status']='interrupted' if 'interrupted' in phases else 'cancelled';self.save(record)
        return record
    def fresh(self,record,revision=None):
        if record['status'] in ('cancel_requested','cancelled','interrupted'):raise ValueError('Cancelled review or interrupted continuity review')
        state=self.manager.get_state()
        if state['revision']!=record['revision'] or (revision is not None and revision!=record['revision']):raise ValueError('Stale continuity revision')
        if identity(state)!=record['state_sha256']:raise ValueError('Continuity project changed')
        if self.runtime.implementation!=record['implementation']:raise ValueError('Continuity implementation changed')
        for uri,digest in record['sources'].items():
            if content_sha256(self.resolve(uri))!=digest:raise ValueError('Continuity source changed')
        for row in record['images']:
            if content_sha256(self.directory(record['id'])/row['file'])!=row['sha256']:raise ValueError('Continuity evidence pixels changed')
        if record.get('candidate_dependencies') is not None:
            if self.runtime.snapshot(record['candidate_state'])['media']!=record['candidate_dependencies']:
                raise ValueError('Continuity candidate mask/source dependencies changed')
        return state
    def capabilities(self):
        return {'policy':POLICY,'scope':'One two-source boundary in a timeline up to ten seconds',
                'types':['clean_cut','composition_match_cut','motion_bridge','occlusion_reveal'],
                'semantic_selection':'Human or explicitly recorded attached-agent observations; no autonomous video model',
                'masking':'Existing source-space evidence; concealed cut and full exit required',
                'music':'User description only; no automatic audio listening',
                'reliability':'Native NumPy crash remains undiagnosed; isolated review required',
                'acceptance':'Full moving Original/Proposed comparison and explicit human assessment'}
    def targets(self):
        state=self.manager.get_state();tl=legacy_state_to_timeline(state);clips=tl.track('video').items
        return {'revision':state['revision'],'boundaries':[
            {'from_item_id':a.item_id,'to_item_id':b.item_id,'cut_us':b.timeline_start_us,
             'from_source':tl.media[a.media_id].resolver_uri,'to_source':tl.media[b.media_id].resolver_uri,
             'protected':tl.track('video').locked or a.locked or b.locked}
            for a,b in zip(clips,clips[1:]) if a.enabled and b.enabled and a.media_id!=b.media_id and a.timeline_end_us==b.timeline_start_us]}
    def prepare(self,request):
        request=Prepare.model_validate(request);state=copy.deepcopy(self.manager.get_state())
        if state['revision']!=request.expected_revision:raise ValueError('Stale continuity revision')
        if state.get('color_grading',{}).get('enabled'):raise ValueError('Bypass legacy global Color before continuity review')
        tl=legacy_state_to_timeline(state);track,a=tl.item(request.from_item_id);_,b=tl.item(request.to_item_id)
        if track.kind!='video' or a not in tl.track('video').items or b not in tl.track('video').items or not a.enabled or not b.enabled or a.timeline_end_us!=b.timeline_start_us:raise ValueError('Choose adjacent enabled primary video clips')
        if tl.duration_us>10_000_000 or len(tl.track('video').items)>8:raise ValueError('Review requires a timeline <=10s and <=8clips')
        if track.locked or a.locked or b.locked:raise ValueError('Boundary source is locked')
        if a.media_id==b.media_id:raise ValueError('Cross-video review requires separate media')
        hashes={m.resolver_uri:content_sha256(self.resolve(m.resolver_uri)) for m in tl.media.values()}
        if hashes[tl.media[a.media_id].resolver_uri]==hashes[tl.media[b.media_id].resolver_uri]:raise ValueError('Distinct real video content is required')
        if any(e.from_item_id in (a.item_id,b.item_id) or e.to_item_id in (a.item_id,b.item_id) for e in tl.composition.transitions):raise ValueError('Existing transition is protected; explicitly remove it before a new review')
        rid=uuid.uuid4().hex;folder=self.directory(rid);folder.mkdir(parents=True)
        start=time.perf_counter();raw=[self.sources.edge(self.resolve(tl.media[c.media_id].resolver_uri), c.source_out_us if i==0 else c.source_in_us, 'exit' if i==0 else 'entry') for i,c in enumerate((a,b))]
        width,height=output_dimensions(tl,state)
        factor=min(1,360/max(width,height));reader=TimelineFrameReader(tl,self.resolve,max(2,round(width*factor)),max(2,round(height*factor)))
        images=[]
        try:
            for c,source in zip((a,b),raw):
                for row in source['images']:
                    # Exact source/clip projection even outside the visible trim handles.
                    path=self.resolve(tl.media[c.media_id].resolver_uri)
                    pixels=reader._graded_picture(reader._capture_frame(path,row['source_us'],clip_id=c.item_id),c,row['source_us'])
                    ok,encoded=cv2.imencode('.png',pixels)
                    if not ok:raise RuntimeError('Could not encode review image')
                    file=f'{object_sha256(c.item_id)[:24]}_{row["source_frame"]}.png';(folder/file).write_bytes(encoded.tobytes())
                    images.append({'id':'i_'+object_sha256([c.item_id,row['source_frame'],content_sha256(folder/file)])[:24],
                        'file':file,'sha256':content_sha256(folder/file),'clip_id':c.item_id,'source_us':row['source_us'],
                        'source_frame':row['source_frame'],'width':pixels.shape[1],'height':pixels.shape[0]})
        finally:reader.release()
        record={'id':rid,'policy':POLICY,'revision':state['revision'],'snapshot':state,'state_sha256':identity(state),
                'implementation':self.runtime.implementation,'sources':hashes,'request':request.model_dump(mode='json'),
                'source_evidence':raw,'relationship':relationship(*raw),'images':images,
                'analysis_seconds':time.perf_counter()-start,'candidate':None,'plan':None,'motion':None,'status':'awaiting_visual_direction'}
        self.fresh(record);self.save(record);return self.public(record)
    def propose(self,rid,request):
        request=Candidate.model_validate(request);record=self.load(rid);state=self.fresh(record,request.expected_revision)
        if record['status']=='cancelled':raise ValueError('Cancelled review cannot be proposed again')
        if record['candidate'] is not None:raise ValueError('Immutable candidate already exists; prepare a new review to adjust it')
        images={r['id']:r for r in record['images']}
        if any(i not in images for i in request.examined_images) or set(images[i]['clip_id'] for i in request.examined_images)!={record['request']['from_item_id'],record['request']['to_item_id']}:raise ValueError('Visual observations must cite actual evidence from both source clips')
        if request.kind not in ('clean_cut','composition_match_cut') and len(request.why_not_cut)<30:raise ValueError('Explain why the transition improves the actual clean cut')
        if request.kind!='occlusion_reveal' and request.mask_binding is not None:raise ValueError('A mask binding belongs only to an occlusion reveal')
        actions=[];tl=legacy_state_to_timeline(state)
        if request.kind=='motion_bridge':
            if not record['relationship']['motion_bridge_supported']:raise ValueError('Measured source motion does not support this bridge; preserve cut or review another boundary')
            if request.duration_us>800_000:raise ValueError('Motion bridge duration exceeds existing validated scope')
            motion=record['source_evidence'][0]['flow']
            norm=max(math.hypot(motion['vx'],motion['vy']),1e-8)
            effect=BoundaryTransition(transition_id='continuity_'+rid[:16],from_item_id=record['request']['from_item_id'],to_item_id=record['request']['to_item_id'],family='directional_bridge',duration_us=request.duration_us,strength=request.strength,direction_x=motion['vx']/norm,direction_y=motion['vy']/norm)
        elif request.kind=='occlusion_reveal':
            if request.mask_binding is None:raise ValueError('Existing reviewed source mask evidence is required')
            effect=BoundaryTransition(transition_id='continuity_'+rid[:16],from_item_id=record['request']['from_item_id'],to_item_id=record['request']['to_item_id'],family='occlusion_reveal',duration_us=request.duration_us,mask_binding=request.mask_binding)
            from temporal_masking.transition import validate_transition_binding
            validate_transition_binding(tl,effect,self.resolve)
        else:effect=None
        if effect:
            actions=[EditAction(action_type='SET_TRANSITION',target_ids=[effect.from_item_id,effect.to_item_id],parameters={'transition':effect.model_dump(mode='json')},origin='model_assisted' if request.actor.kind=='attached_agent' else 'user',reason=request.rationale,evidence=[{'policy':POLICY,'review_id':rid,'actor':request.actor.model_dump(),'request':request.model_dump(mode='json'),'relationship':record['relationship']}])]
        plan=EditPlan(expected_revision=state['revision'],actions=actions,origin='model_assisted' if request.actor.kind=='attached_agent' else 'user',summary=request.rationale)
        result=EditEngine().dry_run(state,plan)
        if not result['valid']:raise ValueError('Candidate violates canonical editing protections: '+str(result['rejected_actions']))
        proposal=timeline_to_legacy_state(CanonicalTimeline.model_validate(result['timeline']),state)
        dependencies=self.runtime.snapshot(proposal)['media']
        record.update(candidate=request.model_dump(mode='json'),plan=plan.model_dump(mode='json'),candidate_state=proposal,candidate_dependencies=dependencies,status='ready_for_motion')
        record['candidate_sha256']=object_sha256([record['plan'],record['candidate'],record['state_sha256'],record['implementation']])
        self.fresh(record);self.save(record);return self.public(record)
    def motion(self,rid,revision):
        record=self.load(rid);self.fresh(record,revision)
        if record['status']!='ready_for_motion':raise ValueError('No reviewed candidate to render')
        if record['motion']:return self.motion_status(rid)
        jobs={}
        try:
            for name,state in [('original',record['snapshot']),('proposed',record['candidate_state'])]:
                jobs[name]=self.runtime.submit(state,lambda:self.manager.get_state()['revision'],max_side=640)['id']
        except Exception:
            for jid in jobs.values():self.runtime.cancel(jid)
            raise
        record['motion']={'jobs':jobs,'receipts':{}};self.save(record);return self.motion_status(rid)
    def motion_status(self,rid):
        record=self.load(rid);self.fresh(record)
        if not record['motion']:raise ValueError('No motion review requested')
        result={};changed=False
        for name,jid in record['motion']['jobs'].items():
            status=self.runtime.status(jid);result[name]=status
            if status['phase']=='completed':
                source=self.runtime.root/'jobs'/jid/status['files']['video'];target=self.directory(rid)/(name+'.mp4')
                existing=record['motion']['receipts'].get(name)
                if existing:
                    if not target.exists() or content_sha256(target)!=existing['video_sha256']:
                        raise ValueError('Published motion review bytes changed')
                    result[name]['receipt']=existing
                    continue
                if not target.exists():shutil.copyfile(source,target)
                elif content_sha256(target)!=content_sha256(source):raise ValueError('Unexpected review video already exists')
                cap=cv2.VideoCapture(str(target));count=int(cap.get(cv2.CAP_PROP_FRAME_COUNT));w,h=int(cap.get(3)),int(cap.get(4));cap.release()
                tl=legacy_state_to_timeline(record['snapshot'])
                if count!=output_frame_count(tl.duration_us,tl.fps_num,tl.fps_den):raise ValueError('Review video frame count mismatch')
                payload={'policy':POLICY,'review_id':rid,'kind':name,'revision':record['revision'],'candidate_sha256':record['candidate_sha256'],
                         'implementation':record['implementation'],'video_sha256':content_sha256(target),'frame_count':count,'width':w,'height':h}
                receipt={**payload,'receipt_sha256':object_sha256(payload)}
                record['motion']['receipts'][name]=receipt;result[name]['receipt']=receipt;changed=True
        if changed:self.save(record)
        return result
    def cancel(self,rid,revision):
        # Project/source freshness prevents publication, never owned cleanup.
        with self.lock:
            record=self.load(rid)
            if record['revision']!=revision:raise ValueError('Stale continuity revision')
            if record['status'] in ('cancelled','interrupted'):return {'id':rid,'status':record['status']}
            job_ids=list(record.get('motion',{}).get('jobs',{}).values()) if record.get('motion') else []
            for jid in job_ids:self.runtime.cancel(jid)
            active=any(self.runtime.status(jid)['phase'] in ACTIVE_STATUSES for jid in job_ids)
            record['status']='cancel_requested' if active else 'cancelled';self.save(record)
            if active and rid not in self.cancel_waiters:
                def acknowledge():
                    try:
                        while any(self.runtime.status(jid)['phase'] in ACTIVE_STATUSES for jid in job_ids):time.sleep(.05)
                        with self.lock:self.load(rid)
                    finally:
                        with self.lock:self.cancel_waiters.pop(rid,None)
                thread=threading.Thread(target=acknowledge,name='neptune-continuity-cancel-ack',daemon=True)
                self.cancel_waiters[rid]=thread;thread.start()
            return {'id':rid,'status':record['status']}
    def accept(self,rid,request):
        request=Acceptance.model_validate(request);record=self.load(rid);state=self.fresh(record,request.expected_revision)
        if record['status'] in ('cancelled','cancel_requested','interrupted','recovery_required'):raise ValueError('Cancelled or interrupted review cannot be accepted')
        if request.actor.kind!='human' or not request.full_motion_reviewed:raise ValueError('Full moving comparison and human acceptance are required')
        if not record.get('motion') or len(record['motion']['receipts'])!=2:raise ValueError('Render both actual boundary comparisons before accepting')
        for name,digest in [('original',request.original_receipt),('proposed',request.proposed_receipt)]:
            rec=record['motion']['receipts'][name]
            if rec['receipt_sha256']!=digest or rec['video_sha256']!=content_sha256(self.directory(rid)/(name+'.mp4')):raise ValueError('Motion review bytes/receipt changed')
        result=EditEngine().validate(state,EditPlan.model_validate(record['plan']))
        if not result['valid']:raise ValueError('Reviewed plan is no longer valid')
        record['human_acceptance']=request.model_dump(mode='json');self.save(record)
        return {'plan':record['plan'],'no_op':not record['plan']['actions'],'human_acceptance':record['human_acceptance']}
    def public(self,record):
        return {k:copy.deepcopy(record[k]) for k in ('id','policy','revision','request','source_evidence','relationship','images','analysis_seconds','candidate','candidate_sha256','status','motion') if k in record}
