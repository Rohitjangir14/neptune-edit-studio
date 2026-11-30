"""Reel branch of the existing Director, not an alternative editing controller."""
import copy,json,os,re,shutil,subprocess,sys,threading,time,uuid
from pathlib import Path
from editing_core.engine import EditEngine
from editing_core.actions import EditPlan
from editing_core.adapters import legacy_state_to_timeline
from editing_core.provenance import content_sha256,object_sha256
from editing_core.media import resolve_canonical_media
from .reel_contracts import ReelRequest,ReelProposal,ReelApply
from .finish_contracts import FinishRequest,FinishProposal,FinishRender,FinishSelections
from .editorial_session import EditorialSession
from .style_session import StyleSession
from job_manager import atomic_job_json,JobManager
from owned_process import popen,terminate_tree
from project_manager import PersistenceError

POLICY='creative-director-reel-1'
ROOT=Path(__file__).resolve().parents[1]

class ReelSession(StyleSession,EditorialSession):
    def __init__(self,director):
        self.director=director;self.manager=director.manager;self.root=director.root/'reels';self.root.mkdir(parents=True,exist_ok=True)
        self.lock=threading.RLock();self.running={};self.processes={};self.registration_busy=False
        self.owner=JobManager(record_root=self.root/'.ownership')
    def claim_owner(self):
        if self.owner._store_lock is None:self.owner._claim_store()
    def release_owner(self):
        if not self.running and not self.registration_busy:self.owner.close()
    def identity(self,state):
        return object_sha256({k:v for k,v in state.items() if k!='last_modified'})
    def implementation(self):
        folders=('creative_director','selects_engine','editing_core','audio_intelligence','color_vnext','sequence_color','performance_pipeline','typography_intelligence','editing_knowledge_base')
        files=[p for folder in folders for p in (ROOT/folder).glob('*.py')]+[ROOT/n for n in ('media_probe.py','core_contracts.py','export_engine.py','hw_encoder.py','ffmpeg_runtime.py','render_backend.py')]
        files+=list((ROOT/'typography_intelligence/fonts').glob('*'))
        from .style_library import LIBRARY,SOURCES
        files += [LIBRARY,SOURCES]
        return object_sha256({str(p.relative_to(ROOT)):content_sha256(p) for p in files})
    def directory(self,rid):
        if not re.fullmatch('[a-f0-9]{32}',rid):raise ValueError('Unknown Reel review')
        return self.root/rid
    def save(self,run):
        atomic_job_json(self.directory(run['id'])/'run.json',{'record':run,'sha256':object_sha256(run)})
    def load(self,rid):
        envelope=json.loads((self.directory(rid)/'run.json').read_text(encoding='utf8'));run=envelope['record']
        if object_sha256(run)!=envelope['sha256']:raise ValueError('Review record changed; prepare again')
        if run['phase'] in ('analyzing','drafting','exporting','designing','reviewing_sources','preparing_edit','preflighting','local_preview','cancel_requested') and rid not in self.running:
            self.claim_owner()
            try:run.update(phase='interrupted',error='Interrupted worker; prepare a fresh review. Saved project, outputs and review receipts remain preserved.');self.save(run)
            finally:self.release_owner()
        return run
    def fresh(self,run,revision=None):
        state=self.manager.get_state();expected=run.get('applied_revision',run['request']['expected_revision'])
        if revision is not None and revision!=expected:raise ValueError('Stale project revision')
        if state['revision']!=expected or self.identity(state)!=run.get('applied_identity',run['project_identity']):raise ValueError('Stale project changed; preserve user edits and prepare again')
        if self.implementation()!=run['implementation']:raise ValueError('Editing implementation changed; prepare again')
        for a in run['sources']:
            if content_sha256(resolve_canonical_media(a['resolver_uri']))!=a['fingerprint']:raise ValueError('Source bytes changed')
        if run['request'].get('music_uri') and content_sha256(resolve_canonical_media(run['request']['music_uri']))!=run['music_sha256']:raise ValueError('Music bytes changed')
        for uri,digest in run.get('dependencies',{}).items():
            if content_sha256(resolve_canonical_media(uri))!=digest:raise ValueError('Finishing dependency bytes changed')
        if run['phase'] in ('cancelled','cancel_requested','interrupted','recovery_required'):raise ValueError('Review cancelled or interrupted; prepare a fresh review')
        return state
    def supervised(self,job,rid=None,timeout=900):
        p=Path(job['directory']);p.mkdir(parents=True,exist_ok=True);(p/'job.json').write_text(json.dumps(job),encoding='utf8')
        env=os.environ.copy();env['PYTHONPATH']=str(ROOT)+os.pathsep+env.get('PYTHONPATH','');env['OPENBLAS_NUM_THREADS']='1';env['OMP_NUM_THREADS']='1';env['PYTHONDONTWRITEBYTECODE']='1'
        start=time.perf_counter()
        with (p/'worker.log').open('wb') as log:
            def launch():return popen([sys.executable,'-B','-m','creative_director.reel_worker',str(p/'job.json')],env=env,stdout=log,stderr=subprocess.STDOUT)
            if rid:
                # Cancellation and process admission share the same lock: a
                # cancelled run cannot slip between checking and PID publication.
                with self.lock:
                    if self.load(rid)['phase'] in ('cancelled','cancel_requested','interrupted'):raise RuntimeError('Review cancelled before native worker admission')
                    process=launch();self.processes[rid]=process
            else:process=launch()
            try:code=process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                terminate_tree(process);raise RuntimeError('Analysis/render worker timed out; project unchanged')
            finally:
                if hasattr(process,'close'):process.close()
                if rid:
                    with self.lock:self.processes.pop(rid,None)
        if code!=0:raise RuntimeError(f'Native worker exited ({code}); project unchanged. See worker log; no original-image fallback.')
        result=json.loads((p/'result.json').read_text(encoding='utf8'))
        if 'error' in result:raise ValueError(result['error'])
        result['supervised_wall_seconds']=time.perf_counter()-start
        return result
    def register(self,uris,kind='video'):
        with self.lock:
            if self.running or self.registration_busy:raise ValueError('Another bounded Reel worker is running')
            self.claim_owner()
            self.registration_busy=True
        try:
            for u in uris:resolve_canonical_media(u)
            d=self.root/'registration'/uuid.uuid4().hex
            return self.supervised({'stage':'register','uris':uris,'kind':kind,'directory':str(d)},timeout=120)['sources']
        finally:
            with self.lock:self.registration_busy=False;self.release_owner()
    def capabilities(self):
        return {'policy':POLICY,'provider':self.director.provider.capabilities(),'autonomous_creative_judgment':False,'max_sources':12,'max_seconds':60,'scope':'Measured draft or explicitly recorded attached/human sequence direction; current-edit coordinated finishing; canonical draft apply, not aesthetic acceptance','worker_containment':True,'music_understanding':'Actual acoustic evidence; no semantic listening model','specialists':{'color':'Source-bound editable VNext controls and explicit shared direction/per-shot participation','motion':'Explicit reviewed tools; clean cuts by default','masking':'Optional reviewed expensive evidence, never automatic','typography':'Existing source-bound rendered alternatives/readability/backbone in unified finishing','sound':'Reviewed actual licensed cues, existing editable audio graph; listening qualification pending'}}
    def create(self,request):
        if self.running or self.registration_busy:raise ValueError('Another bounded Reel worker is running')
        req=ReelRequest.model_validate(request).model_dump(mode='json');state=self.manager.get_state()
        if state['revision']!=req['expected_revision']:raise ValueError('Stale project revision')
        if req['width']%2 or req['height']%2:raise ValueError('Output dimensions must be even')
        tl=legacy_state_to_timeline(state)
        if tl.duration_us and not req['replace_current']:raise ValueError('Explicit replacement consent is required for the current timeline')
        if any(t.locked or any(i.locked for i in t.items) for t in tl.tracks) or any(l.locked for l in tl.composition.layers):raise ValueError('Locked project content is protected')
        protected=[i.item_id for t in tl.tracks for i in t.items if i.provenance.origin=='user' or i.properties.get('sequence_color',{}).get('manual')]
        protected += [l.layer_id for l in tl.composition.layers if l.provenance.get('origin')=='user']
        if protected:raise ValueError('Manual or accepted edits are protected from automatic Reel replacement: '+', '.join(protected[:12])+'. Use a separate project or explicitly remove those edits in Studio first.')
        if state.get('color_grading',{}).get('enabled'):raise ValueError('Disable legacy global Color in Studio before developing source grades')
        sources=self.register(req['source_uris'])
        if len({a['fingerprint'] for a in sources})!=len(sources):raise ValueError('Duplicate underlying sources must not masquerade as independent clips')
        if sum(a['duration_us'] for a in sources)>3_600_000_000 or any(a['duration_us']>600_000_000 for a in sources):raise ValueError('Bounded review supports ten-minute sources and at most one hour total')
        if req.get('music_uri'):
            from editing_core.audio_models import AudioRights
            rights=AudioRights.model_validate(req['music_rights'])
            if rights.status not in ('licensed','owned','user_supplied'):raise ValueError('Use owned, licensed or authorized user-supplied music')
            self.register([req['music_uri']],'music')
        rid=uuid.uuid4().hex;run={'id':rid,'policy':POLICY,'request':req,'sources':sources,'project_identity':self.identity(state),'state':state,'implementation':self.implementation(),'phase':'analyzing','images':{},'versions':[],'human_acceptance':False,'autonomous_creative_calls':0}
        if req.get('music_uri'):run['music_sha256']=content_sha256(resolve_canonical_media(req['music_uri']))
        self.save(run);self.start(run,'analyze');return self.public(run)
    def start(self,run,stage):
        if self.running or self.registration_busy:raise ValueError('Another bounded Reel worker is running')
        rid=run['id'];number=len(run['versions'])+1;directory=self.directory(rid)/('evidence' if stage in ('analyze','finish_evidence') else f'v{number}' if stage in ('draft','finish_render') else f'design{number}' if stage=='finish_design' else 'export_v'+str(run['draft']['number']))
        job={'stage':stage,'directory':str(directory),'state':run['state'],'request':run['request'],'sources':run['sources'],'analysis_cache':str(self.root/'source_analysis'),'audio_cache':str(self.root/'audio_analysis'),'runtime_root':str(self.root/'runtime'),'proposal':run.get('proposal'),'profiles':run.get('profiles'),'candidate':run.get('draft',{}).get('candidate')}
        if run.get('kind')=='finishing':job.update(images=run['images'],design=run.get('design'),finish_review=run.get('finish_review'),review_root=str(self.directory(rid)),style_context=run.get('style_context'),color_identity=run.get('color_identity'))
        def work():
            try:
                result=self.supervised(job,rid)
                with self.lock:
                    current=self.load(rid)
                    if current['phase'] in ('cancelled','cancel_requested','interrupted'):return
                    self.fresh(current)
                    if stage in ('analyze','finish_evidence'):current.update(result,phase='evidence_ready')
                    elif stage=='finish_design':current.update(design=result,phase='design_ready')
                    elif stage in ('draft','finish_render'):
                        draft={**result,'number':number,'directory':str(directory)}
                        draft['receipt_sha256']=object_sha256({'plan':draft['plan'],'videos':draft['video_hashes'],'revision':current['request']['expected_revision'],'implementation':current['implementation']})
                        current['versions'].append(draft);current['draft']=draft;current['phase']='draft_ready'
                    else:current.update(export=result,export_directory=str(directory),export_receipt=current['draft']['receipt_sha256'],phase='applied' if current.get('applied_revision') else 'draft_ready')
                    self.save(current)
            except Exception as exc:
                with self.lock:
                    current=self.load(rid)
                    if current['phase'] not in ('cancelled','cancel_requested','interrupted'):current.update(phase='failed',error=str(exc)[:2000]);self.save(current)
            finally:self.worker_finished(rid)
        thread=threading.Thread(target=work,daemon=True)
        with self.lock:
            if self.running or self.registration_busy:raise ValueError('Another bounded Reel worker is running')
            self.claim_owner();self.running[rid]=thread
            try:thread.start()
            except Exception:
                self.running.pop(rid,None);self.release_owner();run.update(phase='failed',error='Worker thread could not start');self.save(run);raise
    def worker_finished(self,rid):
        with self.lock:
            current=self.load(rid)
            process=self.processes.get(rid)
            if process is not None:
                try:terminate_tree(process);self.processes.pop(rid,None)
                except Exception as exc:
                    current.update(phase='recovery_required',error='Owned worker cleanup was not acknowledged: '+str(exc)[:1000]);self.save(current)
                    return
            if current['phase']=='cancel_requested':current.update(phase='cancelled',message='Cancelled after owned worker tree stopped');self.save(current)
            self.running.pop(rid,None)
            self.release_owner()
    def finish_create(self,payload):
        if self.running or self.registration_busy:raise ValueError('Another bounded Reel worker is running')
        request=FinishRequest.model_validate(payload);state=self.manager.get_state()
        if state['revision']!=request.expected_revision:raise ValueError('Stale project revision')
        if state.get('color_grading',{}).get('enabled'):raise ValueError('Legacy global color is not supported in the reviewed finishing path')
        tl=legacy_state_to_timeline(state);clips=[c for c in tl.track('video').items if c.enabled]
        if not clips or len(clips)>24 or not 5_000_000<=tl.duration_us<=60_000_000:raise ValueError('Finish an existing five-to-sixty-second edit, up to24shots')
        sources=[tl.media[m].model_dump(mode='json') for m in dict.fromkeys(c.media_id for c in clips)]
        if len(sources)>12:raise ValueError('At most12independent sources per bounded finish')
        dependencies={a.resolver_uri:content_sha256(resolve_canonical_media(a.resolver_uri)) for a in tl.media.values()}
        if any(dependencies[a['resolver_uri']]!=a['fingerprint'] for a in sources):raise ValueError('Current source fingerprints changed')
        from editing_core.rendering import output_dimensions
        w,h=output_dimensions(tl,state)
        req={'expected_revision':state['revision'],'source_uris':[a['resolver_uri'] for a in sources],'music_uri':None,'brief':request.brief,'target_seconds':tl.duration_us/1e6,'width':w,'height':h,'replace_current':False}
        rid=uuid.uuid4().hex;run={'id':rid,'kind':'finishing','policy':POLICY,'request':req,'sources':sources,'dependencies':dependencies,'project_identity':self.identity(state),'state':state,'implementation':self.implementation(),'phase':'analyzing','images':{},'versions':[],'human_acceptance':False,'autonomous_creative_calls':0,'music_policy':'Exact existing audio graph preserved; additional editable cues only'}
        self.save(run);self.start(run,'finish_evidence');return self.public(run)
    def finish_propose(self,rid,payload,*,_style_context=None):
        if self.running or self.registration_busy:raise ValueError('Another bounded Reel worker is running')
        p=FinishProposal.model_validate(payload).model_dump(mode='json')
        run=self.load(rid);self.fresh(run,p['expected_revision'])
        from color_vnext.progression import LookProgression,validate_music
        if p.get('progression') is not None:validate_music(legacy_state_to_timeline(run['state']),LookProgression.model_validate(p['progression']),resolve_canonical_media)
        if run.get('kind')!='finishing' or run['phase'] not in ('evidence_ready','design_ready','draft_ready'):raise ValueError('Current Reel finishing evidence is not ready')
        if len(run['versions'])>=2:raise ValueError('At most one justified full-render finishing revision')
        if run['versions'] and len(p['revision_reason'])<30:raise ValueError('Revision requires actual rendered criticism')
        timeline=legacy_state_to_timeline(run['state'])
        clips={c.item_id:c for c in timeline.track('video').items}
        if len({s['clip_id'] for s in p['shots']})!=len(p['shots']):raise ValueError('Duplicate shot finishing decisions')
        for s in p['shots']:
            if s['clip_id'] not in clips:raise ValueError('Unknown source clip')
            rows=[run['images'].get(i) for i in s['image_ids']]
            if any(not row or row.get('clip_id')!=s['clip_id'] for row in rows):raise ValueError('Finishing decisions require that exact clip image evidence')
        from .color_identity import bind_identity
        identity=bind_identity(FinishProposal.model_validate(p),clips,run['images'],timeline.media)
        for cue in p['cues']:
            if any(i not in run['images'] for i in cue['image_ids']):raise ValueError('Unknown audio visual citation')
            uri=cue['uri'];actual=content_sha256(resolve_canonical_media(uri))
            if actual!=cue['source_sha256']:raise ValueError('Sound cue source changed')
            run['dependencies'][uri]=actual
        for row in run['images'].values():
            if content_sha256(self.directory(rid)/'evidence'/(row['id']+'.png'))!=row['sha256']:raise ValueError('Finishing pixels changed')
        if run.get('export'):
            run.setdefault('previous_exports',[]).append({'export':run.pop('export'),'directory':run.pop('export_directory'),'receipt':run.pop('export_receipt',None)})
        run.update(proposal=p,color_identity=identity,style_context=copy.deepcopy(_style_context),phase='designing');self.save(run);self.start(run,'finish_design');return self.public(run)
    def finish_render(self,rid,payload):
        if self.running or self.registration_busy:raise ValueError('Another bounded Reel worker is running')
        p=FinishRender.model_validate(payload).model_dump(mode='json');run=self.load(rid);self.fresh(run,p['expected_revision'])
        if run.get('kind')!='finishing' or run['phase']!='design_ready':raise ValueError('Review actual rendered design alternatives first')
        if run.get('color_identity'):
            review=p.get('color_review');images=run['design']['images']
            if not review or review['identity_sha256']!=run['color_identity']['identity_sha256']:
                raise ValueError('Review the actual rendered colour identity before motion rendering')
            if review['rendered_hashes']!={iid:row['sha256'] for iid,row in images.items()}:
                raise ValueError('Colour review requires every exact rendered image')
            for iid in images:self.design_media(rid,iid)
        if run['design'].get('typography') and not p.get('typography_review'):raise ValueError('Typography needs its actual inspected art-direction review')
        run.update(finish_review=p,phase='drafting');self.save(run);self.start(run,'finish_render');return self.public(run)
    def finish_select(self,rid,payload):
        p=FinishSelections.model_validate(payload).model_dump(mode='json');run=self.load(rid);self.fresh(run,p['expected_revision'])
        if run['phase']!='design_ready':raise ValueError('Rendered finishing designs are not ready')
        from .finish_selection import reviewed_selection
        type_review=reviewed_selection(run['design']['typography'],p) if run['design'].get('typography') else None
        return self.finish_render(rid,{k:p[k] for k in ('expected_revision','actor','assessment','color_review')}|{'typography_review':type_review})
    def design_media(self,rid,iid):
        run=self.load(rid)
        if run['phase']=='cancelled' or not run.get('design'):raise ValueError('Finishing designs unavailable')
        d=run['design'];rows={i:{**r,'path':str(Path(d['directory'])/(i+'.png'))} for i,r in d['images'].items()}
        rows.update({r['id']:r for r in (d.get('typography') or {}).get('images',[])})
        if iid not in rows:raise ValueError('Unknown rendered design image')
        row=rows[iid];path=Path(row['path']).resolve()
        if not path.is_relative_to(self.directory(rid).resolve()) or content_sha256(path)!=row['sha256']:raise ValueError('Finishing design pixels changed')
        return path
    def propose(self,rid,payload):
        if self.running or self.registration_busy:raise ValueError('Another bounded Reel worker is running')
        p=ReelProposal.model_validate(payload).model_dump(mode='json');run=self.load(rid);self.fresh(run,p['expected_revision'])
        if run['phase'] not in ('evidence_ready','draft_ready'):raise ValueError('Source evidence or draft is not ready')
        if len(run['versions'])>=2:raise ValueError('Bounded review allows one focused revision')
        if run['versions'] and len(p['revision_reason'])<30:raise ValueError('Revision requires criticism of the actual first render')
        if p['use_measured_proposal']:
            p.update(shots=copy.deepcopy(run['suggested_shots']),actor={'kind':'rule','name':'Existing technical Selects / Audio planners'},rationale='Measured technical draft; source windows and order do not establish semantic story or cinematic taste.',uncertainties=['No autonomous creative model configured','Technical search candidates are not finished story/moment judgments'])
        source_ids={a['media_id']:a for a in run['sources']};total=0
        for s in p['shots']:
            a=source_ids.get(s['media_id'])
            if not a or not 0<=s['start_us']<s['end_us']<=a['duration_us']:raise ValueError('Source range is outside registered original')
            if s['end_us']-s['start_us']<500_000:raise ValueError('Shot too short for this bounded workflow')
            if not s['image_ids'] or any(i not in run['images'] or run['images'][i]['media_id']!=s['media_id'] for i in s['image_ids']):raise ValueError('Cite inspected evidence from each selected source')
            still=Path(a['resolver_uri']).suffix.lower() in {'.png','.jpg','.jpeg','.webp','.bmp'}
            if not still and not any(s['start_us']-100_000<=run['images'][i]['source_us']<s['end_us']+100_000 for i in s['image_ids']):raise ValueError('Cited pixels do not support the selected source range')
            for i in s['image_ids']:
                if content_sha256(self.directory(rid)/'evidence'/(i+'.png'))!=run['images'][i]['sha256']:raise ValueError('Evidence pixels changed')
            total+=s['end_us']-s['start_us']
        if not 5_000_000<=total<=60_000_000:raise ValueError('Draft duration must be five to sixty seconds')
        if run.get('export'):
            run.setdefault('previous_exports',[]).append({'export':run.pop('export'),'directory':run.pop('export_directory'),'receipt':run.pop('export_receipt',None)})
        run.update(proposal=p,phase='drafting');self.save(run);self.start(run,'draft');return self.public(run)
    def apply(self,rid,payload):
        p=ReelApply.model_validate(payload);run=self.load(rid);state=self.fresh(run,p.expected_revision)
        if run['phase']!='draft_ready':raise ValueError('Rendered draft is not ready')
        draft=run['draft']
        actual_receipt=object_sha256({'plan':draft['plan'],'videos':draft['video_hashes'],'revision':run['request']['expected_revision'],'implementation':run['implementation']})
        if draft['receipt_sha256']!=actual_receipt:raise ValueError('Rendered draft plan binding changed')
        if p.receipt_sha256!=draft['receipt_sha256']:raise ValueError('Exact rendered draft receipt required')
        for label,digest in draft['video_hashes'].items():
            if content_sha256(Path(draft['directory'])/(label+'.mp4'))!=digest:raise ValueError('Rendered motion bytes changed')
        persistence_failure=None
        try:
            result=EditEngine().apply_plan(self.manager,EditPlan.model_validate(draft['plan']),description='Creative Director: apply editable Reel draft')
        except PersistenceError as exc:
            if not exc.committed:raise
            # Reconcile only this exact committed revision, never a later edit.
            try:committed=self.manager.get_state()
            except PersistenceError:raise exc
            if committed['revision']!=exc.revision:raise
            result={'revision':exc.revision,'state':committed};persistence_failure=exc
        run.update(phase='applied',applied_revision=result['revision'],applied_identity=self.identity(result['state']),draft_application={'actor':p.actor.model_dump(),'assessment':p.assessment,'receipt_sha256':p.receipt_sha256},human_acceptance=False)
        try:self.save(run)
        except OSError as exc:
            if persistence_failure is not None:raise persistence_failure from exc
            raise PersistenceError('Edit committed; Reel review record requires repair: '+str(exc),committed=True,revision=result['revision']) from exc
        if persistence_failure is not None:raise persistence_failure
        return {**self.public(run),'state':result['state']}
    def export(self,rid,revision):
        if self.running or self.registration_busy:raise ValueError('Another bounded Reel worker is running')
        run=self.load(rid);self.fresh(run,revision)
        if run['phase'] not in ('draft_ready','applied'):raise ValueError('Draft not ready for export')
        if run.get('export') and run.get('export_receipt')==run['draft']['receipt_sha256']:return self.public(run)
        run['phase']='exporting';self.save(run);self.start(run,'export');return self.public(run)
    def cancel(self,rid,revision):
        # Stale source/project/code prevents publication, but must not prevent
        # cleaning up a worker. Bind cancellation to this exact review revision
        # and serialize it with native process admission/PID publication.
        with self.lock:
            run=self.load(rid)
            expected=run.get('applied_revision',run['request']['expected_revision'])
            if revision!=expected:raise ValueError('Stale review revision')
            if run.get('applied_revision') is not None and run['phase']!='exporting':raise ValueError('Applied drafts are preserved; use normal Studio undo')
            if run['phase'] in ('cancelled','interrupted'):return self.public(run)
            run['phase']='cancel_requested' if rid in self.running else 'cancelled';self.save(run)
            p=self.processes.get(rid)
            if p is not None and p.poll() is None:p.terminate()
            return self.public(run)
    def public(self,run):
        result={k:copy.deepcopy(v) for k,v in run.items() if k not in ('state','project_identity','applied_identity')}
        current=self.manager.get_state()
        result['stale']=current['revision']!=run.get('applied_revision',run['request']['expected_revision']) or self.identity(current)!=run.get('applied_identity',run['project_identity']) or self.implementation()!=run['implementation']
        base='/api/creative-director/reels/'+run['id']
        for iid,row in result['images'].items():row['url']=base+'/images/'+iid
        if result.get('design'):
            d=result['design'];d.pop('candidate',None);d.pop('directory',None)
            for iid,row in d['images'].items():row['url']=base+'/design-images/'+iid
            if d.get('typography'):
                for row in d['typography']['images']:
                    row.pop('path',None);row['url']=base+'/design-images/'+row['id']
        for v in result['versions']:
            n=v['number'];v['preview_url']=base+f'/videos/{n}/draft';v['original_url']=base+f'/videos/{n}/original'
            for iid,row in v['images'].items():row['url']=base+f'/images/{iid}?version={n}'
            v.pop('candidate',None);v.pop('directory',None)
        if result.get('versions'):result['draft']=result['versions'][-1]
        if run.get('export'):result['export_url']=base+'/videos/0/export'
        return self.editorial_public(result,base)
    def media(self,rid,label,number=0,iid=None):
        # Immutable past review pixels remain inspectable after Studio edits.
        # Only proposing/applying/exporting needs current project/source/code
        # eligibility. The sealed record and exact artifact bytes still bind history.
        run=self.load(rid)
        # Completed historical artifacts survive cancellation of a later stage.
        if iid:
            if not 0<=number<=len(run['versions']):raise ValueError('Unknown image version')
            rows=run['images'] if not number else run['versions'][number-1]['images'];directory=self.directory(rid)/'evidence' if not number else Path(run['versions'][number-1]['directory'])
            if iid not in rows:raise ValueError('Unregistered image')
            path=directory/(iid+'.png');digest=rows[iid]['sha256']
        else:
            if label=='export' and run.get('export'):path=Path(run['export_directory'])/'export.mp4';digest=run['export']['video_hashes']['export']
            elif label in ('original','draft') and 1<=number<=len(run['versions']):v=run['versions'][number-1];path=Path(v['directory'])/(label+'.mp4');digest=v['video_hashes'][label]
            else:raise ValueError('Motion artifact not ready')
        if content_sha256(path)!=digest:raise ValueError('Review media bytes changed')
        return path
