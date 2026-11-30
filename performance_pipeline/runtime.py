"""Preview-first execution of immutable canonical snapshots.

Visual and audio jobs have separate bounded pools. A new revision cancels its
obsolete visual consumers; unchanged audio is independently reusable. No worker
commits a project or invents lyrics/creative decisions.
"""
import atexit,copy,json,os,threading,time,uuid,tempfile,shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import cv2
from types import SimpleNamespace
from editing_core.adapters import legacy_state_to_timeline
from editing_core.media import resolve_canonical_media
from editing_core.provenance import content_sha256
from editing_core.rendering import output_dimensions
from editing_core.timebase import output_frame_count,output_frame_time_us
from .cache import Cache,key
from .reader import CachedReader
from .gpu_color import GPUColor
from .gpu_composition import GPUComposition
from .telemetry import ExportTelemetry
from .scheduling import PriorityExecutor
from .audio_payload import AudioPayload
from job_manager import ACTIVE_STATUSES,TERMINAL_STATUSES,atomic_job_json,JobManager
from owned_process import process_scope,ProcessCleanupError

_SHARED=None
_SHARED_LOCK=threading.Lock()
def shared_runtime():
    global _SHARED
    with _SHARED_LOCK:
        if _SHARED is None:
            _SHARED=Runtime();atexit.register(_SHARED.close)
        return _SHARED

class Runtime:
    def __init__(self,root='data/performance_cache',resolve=resolve_canonical_media,*,gpu=True):
        self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True);self.resolve=resolve
        self.owner=JobManager(record_root=self.root/'.ownership');self.owner._claim_store()
        free=shutil.disk_usage(self.root).free
        budget=int(os.environ.get('NEPTUNE_FRAME_CACHE_BYTES',min(8*1024**3,max(64*1024**2,free//10))))
        self.cache=Cache(self.root/'derived',max_bytes=max(1,budget));self.assets=Cache(self.root/'assets',max_bytes=256*1024*1024);self.gpu=GPUColor(gpu);self.cpu=GPUColor(False)
        self.composition=GPUComposition(gpu,color_source=self.gpu)
        self.visual=PriorityExecutor()
        self.background=ThreadPoolExecutor(max_workers=2,thread_name_prefix='neptune-analysis')
        self.audio_pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='neptune-audio')
        self.lock=threading.RLock();self.jobs={};self.audio_tasks={};self.source_tasks={};self.closed=False
        repo=Path(__file__).resolve().parents[1]
        files=[p for folder in ('editing_core','performance_pipeline','sequence_color','color_vnext','typography_intelligence','audio_intelligence','temporal_masking','visual_continuity') for p in (repo/folder).rglob('*') if p.suffix in ('.py','.ttf') and p.is_file()]
        files += [repo/'export_engine.py',repo/'hw_encoder.py',repo/'transcribe_service.py',repo/'ffmpeg_runtime.py',repo/'render_backend.py']
        files += [repo/'editing_knowledge_base/color_grading/color_engine.py',repo/'core_contracts.py']
        self.implementation=key({str(p.relative_to(repo)):content_sha256(p) for p in files})
        try:self._load_jobs()
        except BaseException:
            self.visual.shutdown(wait=True,cancel_futures=True);self.background.shutdown(wait=True,cancel_futures=True);self.audio_pool.shutdown(wait=True,cancel_futures=True)
            self.gpu.close();self.cpu.close();self.composition.close();self.cache.close();self.assets.close();self.owner.close()
            raise
    def _persist_job(self,job):
        record={k:copy.deepcopy(v) for k,v in job.items() if k not in ('cancel','future','snapshot','audio_future')}
        snapshot=job.get('snapshot')
        if snapshot:record.update(saved_state=snapshot['state'],media=snapshot['media'])
        try:atomic_job_json(self.root/'jobs'/job['id']/'job.json',record)
        except OSError as exc:
            job.update(phase='recovery_required',error='Job record storage failed; outcome requires reconciliation: '+str(exc))
            raise
    def _release_terminal_job(self,job):
        # Persist source receipts before releasing worker-owned state. Artifacts
        # validate against that durable receipt on demand, including after reopen.
        if job['phase'] in TERMINAL_STATUSES:
            for name in ('snapshot','audio_future','future'):job.pop(name,None)
    def artifact_snapshot(self,jid):
        with self.lock:
            job=self.jobs[jid]
            if job.get('snapshot') is not None:return copy.deepcopy(job['snapshot'])
        record=json.loads((self.root/'jobs'/jid/'job.json').read_text(encoding='utf8'))
        state=record['saved_state']
        if record['id']!=jid or record['revision']!=state.get('revision',1):
            raise ValueError('Persisted preview identity or revision changed')
        # Specialist motion reviewers also need the exact timeline and revision.
        # Rehydrate on demand without retaining completed worker/PCM state.
        return {'state':state,'timeline':legacy_state_to_timeline(state),
                'media':record['media'],'revision':record['revision']}
    def _load_jobs(self):
        for path in (self.root/'jobs').glob('*/job.json'):
            record=json.loads(path.read_text(encoding='utf8'));jid=record['id']
            if path.parent.name!=jid or not all(c in '0123456789abcdef' for c in jid) or len(jid)!=32:
                raise RuntimeError('Invalid persisted performance job identity; preserve job storage')
            state=record.pop('saved_state',None);media=record.pop('media',{})
            record['cancel']=threading.Event()
            if state is not None:record['snapshot']={'state':state,'timeline':legacy_state_to_timeline(state),'media':media,'revision':record['revision']}
            if record['phase'] in ACTIVE_STATUSES:
                record.update(phase='interrupted',error='Server restarted before worker acknowledgement. Start a fresh preview; saved outputs remain preserved.',completed_at=time.time())
                self._persist_job(record)
            self._release_terminal_job(record)
            self.jobs[jid]=record
    def _request_cancel_locked(self,job):
        if job['phase'] not in ACTIVE_STATUSES:return False
        if job['phase']=='recovery_required':return False
        job['cancel'].set();job['phase']='cancel_requested';job['message']='Cancellation requested; waiting for worker cleanup'
        self._persist_job(job)
        future=job.get('future')
        if future is not None and future.cancel():
            def acknowledge():
                audio=job.get('audio_future')
                cleanup_error=None
                if audio is not None:
                    try:audio.result()
                    except ProcessCleanupError as exc:cleanup_error=str(exc)
                    except Exception:pass
                with self.lock:
                    if job['phase']=='cancel_requested':
                        job.update(phase='recovery_required' if cleanup_error else 'cancelled',completed_at=time.time(),error=cleanup_error,message='Audio cleanup requires recovery' if cleanup_error else 'Cancelled after queued work and audio finished')
                        self._persist_job(job)
                        self._release_terminal_job(job)
            threading.Thread(target=acknowledge,name='neptune-preview-cancel-ack',daemon=True).start()
        return True
    def snapshot(self,state):
        state=copy.deepcopy(state);tl=legacy_state_to_timeline(state)
        media={m:content_sha256(self.resolve(a.resolver_uri)) for m,a in tl.media.items()}
        from editing_core.source_normalization import validate_media
        validate_media(tl,self.resolve,media)
        from editing_core.caption_editing import CaptionEditError, validate_caption_binding
        for track in tl.tracks:
            if track.kind=='caption':
                for caption in track.items:
                    proof=validate_caption_binding(tl,caption)
                    if proof is not None and media.get(proof['media_id'])!=proof['source_sha256']:
                        raise CaptionEditError('Caption source bytes changed; source timing requires fresh verification',code='caption_source_invalid')
        for asset in tl.composition.derived_assets:
            media['matte:'+asset.matte_reference]=content_sha256(self.resolve(asset.matte_reference))
            from temporal_masking.composition import evidence_dependencies
            for path,digest in evidence_dependencies(asset,self.resolve).items():media['matte:'+path]=digest
        from color_vnext.masks import dependencies
        for path,digest in dependencies(tl,self.resolve).items():media['color-mask:'+path]=digest
        from temporal_masking.transition import transition_dependencies
        for path,digest in transition_dependencies(tl,self.resolve).items():media['transition-mask:'+path]=digest
        return {'state':state,'timeline':tl,'media':media,'revision':state.get('revision',1)}
    def valid_media(self,snapshot):
        return snapshot['media']==self.snapshot(snapshot['state'])['media']
    def source_future(self,kind,path,parameters,compute):
        """Deduplicate source-only analysis independently of visual revisions.

        Internal adapter: compute is trusted application code, never HTTP code.
        Results remain evidence; the caller retains revision/lock-safe applying.
        """
        path=Path(path).resolve();digest=content_sha256(path)
        k=key([self.implementation,kind,digest,parameters])
        def run():
            start=time.perf_counter();cached=self.assets.get(k,'analysis:'+kind)
            value=json.loads(cached) if cached is not None else compute()
            if content_sha256(path)!=digest:raise RuntimeError('Analysis source changed during work')
            if cached is None:self.assets.put(k,'analysis:'+kind,json.dumps(value,ensure_ascii=False,allow_nan=False).encode('utf-8'))
            return {'result':value,'source_sha256':digest,'cache_hit':cached is not None,'wall_seconds':time.perf_counter()-start}
        with self.lock:
            f=self.source_tasks.get(k)
            if f is not None and not f.done():return f
            for old in list(self.source_tasks):
                if self.source_tasks[old].done():del self.source_tasks[old]
            if len(self.source_tasks)>=4:raise ValueError('Source analysis queue busy')
            f=self.background.submit(run);self.source_tasks[k]=f;return f
    def reader(self,snapshot,w,h,cancel=None,executor=None,*,composition_executor=None):
        executor=self.gpu if executor is None else executor
        composition_executor=self.composition if composition_executor is None and executor.enabled else composition_executor
        return CachedReader(snapshot['timeline'],self.resolve,w,h,self.cache,snapshot['media'],self.implementation,executor,cancel,lambda:self.valid_media(snapshot),composition_executor=composition_executor)
    def frame(self,snapshot,index=0,max_side=640,cancel=None):
        tl=snapshot['timeline'];w,h=output_dimensions(tl,snapshot['state']);scale=min(1,max_side/max(w,h));w,h=max(1,round(w*scale)),max(1,round(h*scale))
        count=output_frame_count(tl.duration_us,tl.fps_num,tl.fps_den)
        if not 0<=index<count:raise ValueError('Preview index outside timeline')
        # A first still must not wait for optional driver compilation/device
        # trials. Use the same reference color math until compute is ready.
        vnext_ready=getattr(getattr(self.gpu,'vnext_executor',None),'device',None) is not None
        executor=self.gpu if self.gpu.context is not None or vnext_ready or not self.gpu.enabled else SimpleNamespace(enabled=False,process=self.gpu._cpu)
        # The first still avoids optional composition compilation as well.
        composition=self.composition if self.composition.context is not None else GPUComposition(False)
        r=self.reader(snapshot,w,h,cancel,executor=executor,composition_executor=composition)
        try:return r.read(output_frame_time_us(index,tl.fps_num,tl.fps_den))
        finally:r.release()
    def audio_key(self,s):
        tl=s['timeline'];tracks=[t.model_dump(mode='json') for t in tl.tracks if t.kind=='audio'];used={i['media_id'] for t in tracks for i in t['items'] if i.get('media_id')}
        # The canonical audio graph reads audio tracks only. The legacy adapter
        # already materializes camera/voice audio there. Visual-only edits must
        # not invalidate a soundtrack merely because a video clip changed.
        assets={m:tl.media[m].model_dump(mode='json') for m in used}
        return key([self.implementation,tracks,assets,tl.duration_us,tl.fps_num,tl.fps_den,tl.project_settings.get('audio_mix'),{m:s['media'][m] for m in used if m in s['media']}])
    def valid_audio_media(self,s):
        used={i.media_id for t in s['timeline'].tracks if t.kind=='audio' for i in t.items if i.media_id}
        return all(content_sha256(self.resolve(s['timeline'].media[m].resolver_uri))==s['media'][m] for m in used)
    def _audio(self,s):
        from editing_core.audio_rendering import render_audio
        k=self.audio_key(s);data=self.assets.get(k,'audio')
        if data is None:
            directory=tempfile.TemporaryDirectory(prefix='.audio_',dir=self.root)
            try:
                p=render_audio(s['timeline'],directory.name,self.resolve)
                data=AudioPayload(directory,p) if p and Path(p).stat().st_size>8*1024**2 else Path(p).read_bytes() if p else b''
                if isinstance(data,AudioPayload):
                    # Keep only the returned PCM in this newly owned work dir.
                    # Meter/float intermediates must not outlive audio rendering.
                    work=Path(directory.name).resolve();kept=Path(p).resolve()
                    for child in work.iterdir():
                        if child.is_file() and child.resolve()!=kept and child.resolve().is_relative_to(work):child.unlink()
                if not isinstance(data,AudioPayload):directory.cleanup()
            except BaseException:directory.cleanup();raise
            # Revalidate media before publishing expensive source-derived work.
            if not self.valid_audio_media(s):raise RuntimeError('Audio source changed during work')
            if not isinstance(data,AudioPayload):self.assets.put(k,'audio',data)
        return data
    def audio_future(self,s):
        k=self.audio_key(s)
        with self.lock:
            # Review files and completed receipts outlive consumers. The bounded
            # derived caches may evict their own data, never a published review.
            f=self.audio_tasks.get(k)
            if f is None or (f.done() and f.exception()):
                f=self.audio_pool.submit(self._audio,s);self.audio_tasks[k]=f
            # Completed large PCM bytes belong in the bounded cache, not an
            # indefinitely retained Future inventory.
            for old in list(self.audio_tasks):
                if old!=k and self.audio_tasks[old].done():del self.audio_tasks[old]
            return f
    def export(self,s,destination,*,max_side=None,backend='auto',cancel=None,audio_future=None,progress_callback=None,telemetry_callback=None):
        # Thread-pool operations do not inherit their caller's ContextVar.
        with process_scope(cancel):
            return self._export(s,destination,max_side=max_side,backend=backend,cancel=cancel,audio_future=audio_future,progress_callback=progress_callback,telemetry_callback=telemetry_callback)
    def submit_export(self,*args,**kwargs):
        # Final work supersedes unpublished preview consumers, retaining their
        # verified cached frames and immutable completed review URLs.
        queued=time.perf_counter()
        with self.lock:
            for job in self.jobs.values():
                if job['phase'] in ACTIVE_STATUSES:self._request_cancel_locked(job)
        def run():
            wait=time.perf_counter()-queued
            result=self.export(*args,**kwargs);result['queue_seconds']=wait;return result
        return self.visual.submit_priority(0,run)
    def _export(self,s,destination,*,max_side=None,backend='auto',cancel=None,audio_future=None,progress_callback=None,telemetry_callback=None):
        from export_engine import export_project
        s=copy.deepcopy(s);state=s['state'];tl=s['timeline'];w,h=output_dimensions(tl,state)
        if max_side:
            scale=min(1,max_side/max(w,h));w,h=max(2,round(w*scale/2)*2),max(2,round(h*scale/2)*2)
            tl.output_settings.update(width=w,height=h);state['canonical_timeline']=tl.model_dump(mode='json')
        start=time.perf_counter();identity=copy.deepcopy(state);identity.pop('revision',None)
        telemetry=ExportTelemetry(telemetry_callback,self.cpu if str(backend).lower()=='cpu' else self.gpu,self.composition,output_frame_count(tl.duration_us,tl.fps_num,tl.fps_den),backend)
        identity.pop('last_modified',None);identity.pop('canonical_project_revision',None)
        identity.get('canonical_timeline',{}).pop('project_revision',None)
        artifact_key=key([self.implementation,identity,s['media'],w,h,backend,self.gpu.enabled])
        cached=self.assets.get(artifact_key,'export')
        destination=Path(destination);destination.parent.mkdir(parents=True,exist_ok=True)
        def publish(staged):
            # Validate BEFORE replacing a user's existing export, including on
            # cache hits. Failed/cancelled work may only remove its own staging.
            if not self.valid_media(s):raise RuntimeError('Media changed during export; unpublished')
            if cancel and cancel():raise RuntimeError('Obsolete/cancelled export')
            # TemporaryDirectory creates private Windows permissions. Moving
            # its file preserves those permissions and can leave the exported
            # video unreadable to the normal application/browser. Copy into a
            # normal sibling file first; inherit destination permissions without
            # changing ACLs. The final replacement remains atomic.
            public_stage=destination.parent/('.export_'+uuid.uuid4().hex+destination.suffix)
            try:
                with open(staged,'rb') as source,public_stage.open('xb') as output:
                    shutil.copyfileobj(source,output,1024*1024)
                    output.flush();os.fsync(output.fileno())
                if not self.valid_media(s):raise RuntimeError('Media changed during export; unpublished')
                if cancel and cancel():raise RuntimeError('Obsolete/cancelled export')
                os.replace(public_stage,destination)
            finally:public_stage.unlink(missing_ok=True)
        if cached is not None:
            telemetry.emit({},[],phase='cached_export')
            if cancel and cancel():raise RuntimeError('Obsolete/cancelled export')
            with tempfile.TemporaryDirectory(prefix='.publish_',dir=destination.parent) as work:
                staged=Path(work)/destination.name;staged.write_bytes(cached);publish(staged)
            if progress_callback:progress_callback(100)
            return {'wall_seconds':time.perf_counter()-start,'phase':'complete','execution':telemetry.execution(),'export_cache_hit':True,'frames_computed':0,'base_frames_computed':0,'frame_compute_and_cache_seconds':0,'gpu':self.gpu.status(),'composition':self.composition.status(),'cache':self.cache_status()}
        a=audio_future or self.audio_future(s);readers=[]
        def factory(timeline,resolve,width,height):
            composition=None if str(backend).lower()=='cpu' else self.composition
            r=CachedReader(timeline,self.resolve,width,height,self.cache,s['media'],self.implementation,self.cpu if str(backend).lower()=='cpu' else self.gpu,cancel,lambda:self.valid_media(s),composition_executor=composition);readers.append(r);return r
        def provider(timeline,temp_dir,resolve):
            while not a.done():
                if cancel and cancel():raise RuntimeError('Export cancelled while waiting for audio')
                threading.Event().wait(.05)
            data=a.result()
            if not data:return None
            path=Path(temp_dir)/'soundtrack.wav'
            if isinstance(data,AudioPayload):data.copy_to(path)
            else:path.write_bytes(data)
            return str(path)
        metrics={}
        def progress(percent):
            telemetry.emit(metrics,readers)
            if progress_callback:progress_callback(percent)
        def stage(phase):telemetry.emit(metrics,readers,phase=phase)
        try:
            with tempfile.TemporaryDirectory(prefix='.publish_',dir=destination.parent) as work:
                staged=Path(work)/destination.name
                export_project(state,str(staged),canonical_timeline=tl,preferred_backend=backend,cancel_check=cancel,reader_factory=factory,audio_provider=provider,metrics=metrics,progress_callback=progress,stage_callback=stage)
                stage('publish')
                publish(staged)
        except BaseException as exc:
            failure={'wall_seconds':time.perf_counter()-start,'stages':metrics,'error':f'{type(exc).__name__}: {exc}','outcome':'failed','components':{k:sum(r.timings.get(k,0)+r.reader.timings.get(k,0) for r in readers) for k in ('decode_seconds','transform_seconds','color_seconds','cache_read_seconds','cache_write_seconds','composition_seconds')},'frames_computed':sum(r.computed for r in readers)}
            try:atomic_job_json(self.root/'failures'/(uuid.uuid4().hex+'.json'),failure)
            except OSError as diagnostic_error:failure['diagnostic_storage_error']=str(diagnostic_error)
            try:exc.neptune_metrics=failure
            except Exception:pass
            raise
        finally:
            # Shared audio cannot be killed just because one visual consumer left.
            try:a.result()
            except ProcessCleanupError:raise
            except Exception:pass
        self.assets.put_file(artifact_key,'export',destination)
        if progress_callback:progress_callback(100)
        return {'wall_seconds':time.perf_counter()-start,'phase':'complete','execution':telemetry.execution(),'stages':metrics,'components':{k:sum(r.timings.get(k,0)+r.reader.timings.get(k,0) for r in readers) for k in ('decode_seconds','transform_seconds','color_seconds','cache_read_seconds','cache_write_seconds','composition_seconds')},'decoders':[r.reader.decoder_stats for r in readers],'frame_cache_admitted':[r.persist for r in readers],'frame_compute_and_cache_seconds':sum(r.seconds for r in readers),'frames_computed':sum(r.computed for r in readers),'base_frames_computed':sum(r.base_computed for r in readers),'gpu':self.gpu.status(),'composition':self.composition.status(),'cpu_export':self.cpu.status(),'cache':self.cache_status()}
    def cache_status(self):
        a=self.cache.stats();b=self.assets.stats()
        return {**a,'hits':{k:a['hits'].get(k,0)+b['hits'].get(k,0) for k in a['hits'].keys()|b['hits'].keys()},'misses':{k:a['misses'].get(k,0)+b['misses'].get(k,0) for k in a['misses'].keys()|b['misses'].keys()},'retained_assets':b}
    def submit(self,state,current_revision,*,max_side=640,final=False,review_operation=None,review_metadata=None,review_audio_role=None):
        # Trusted application adapter for bounded native specialist reviews;
        # execution, audio, cancellation, receipts and downloads keep one owner.
        if review_operation is not None and not callable(review_operation):raise ValueError('Internal review operation must be callable')
        start=time.perf_counter();s=self.snapshot(state);jid=uuid.uuid4().hex;work=self.root/'jobs'/jid
        job={'id':jid,'revision':s['revision'],'created':time.time(),'phase':'queued','first_preview_seconds':None,'error':None,'cancel':threading.Event(),'files':{},'metrics':{},'snapshot':s}
        if review_metadata is not None:job['review']=copy.deepcopy(review_metadata)
        with self.lock:
            if self.closed:raise RuntimeError('Runtime is closed')
            for old in self.jobs.values():
                if old['revision']!=s['revision'] and old['phase'] in ACTIVE_STATUSES:self._request_cancel_locked(old)
            if sum(j['phase'] in ACTIVE_STATUSES for j in self.jobs.values())>=4:raise ValueError('Preview queue busy; wait for worker acknowledgement')
            work.mkdir(parents=True)
            self.jobs[jid]=job
            self._persist_job(job)
        def cancelled():return job['cancel'].is_set() or current_revision()!=s['revision']
        # Unsupported legacy post-layers remain on the full shared export. Never
        # present a partial first still as if it contains all saved operations.
        state=s['state'];heading=state.get('heading') or {};has_text=bool(heading.get('title') or heading.get('subtitle'))
        standalone=review_operation is None and not state.get('overlays') and not state.get('subtitles') and not (has_text and heading.get('enabled',has_text)) and not state.get('color_grading',{}).get('enabled')
        try:
            audio_snapshot=s
            if review_audio_role not in (None,'mix'):
                if review_audio_role not in ('voice','bgm','ambience','sfx'):raise ValueError('Unknown preview audio role')
                from editing_core.audio_rendering import role_of
                audio_snapshot=dict(s,timeline=s['timeline'].model_copy(deep=True))
                for track in audio_snapshot['timeline'].tracks:
                    if track.kind=='audio':track.items=[item for item in track.items if role_of(item)==review_audio_role]
                audio_snapshot['timeline'].project_settings.pop('audio_mix',None)
            audio=self.audio_future(audio_snapshot);job['audio_future']=audio
        except Exception as exc:
            with self.lock:
                job.update(phase='failed',error=str(exc),completed_at=time.time());self._persist_job(job)
                self._release_terminal_job(job)
            raise
        def run():
            outcome='failed';error=None;cleanup_confirmed=True
            try:
                with process_scope():
                    with self.lock:
                        if job['phase']=='queued':job['phase']='running';self._persist_job(job)
                    if cancelled():raise RuntimeError('Obsolete/cancelled preview')
                    if standalone:
                        image=self.frame(s,0,max_side,cancelled)
                        if cancelled():raise RuntimeError('Obsolete/cancelled preview')
                        p=work/'first.png';cv2.imwrite(str(p),image)
                        with self.lock:job['files']['first']='first.png';job['first_preview_seconds']=time.perf_counter()-start;self._persist_job(job)
                    def live_metrics(report):
                        with self.lock:job['metrics']=report
                    if review_operation is None:
                        report=self.export(s,work/'review.mp4',max_side=None if final else max_side,cancel=cancelled,audio_future=audio,telemetry_callback=live_metrics)
                    else:
                        with process_scope(cancelled):report=review_operation(s,work,cancelled,audio)
                        if not (work/'review.mp4').is_file():raise RuntimeError('Native review produced no video')
                    if cancelled():raise RuntimeError('Obsolete/cancelled preview')
                    atomic_job_json(work/'state.json',s['state'])
                    with self.lock:
                        if cancelled():raise RuntimeError('Obsolete/cancelled preview')
                        job['files']['video']='review.mp4';job['metrics']=report;outcome='completed'
            except Exception as exc:
                error=str(exc)
                if isinstance(exc,ProcessCleanupError):cleanup_confirmed=False
            finally:
                # A consumer cancellation does not cancel shared PCM work.
                # Its capacity is released only after that work has acknowledged.
                try:audio.result()
                except Exception as exc:
                    if isinstance(exc,ProcessCleanupError):cleanup_confirmed=False;error=str(exc)
                    if outcome=='completed':outcome='failed';error=str(exc)
                with self.lock:
                    if job['phase'] not in TERMINAL_STATUSES:
                        if not cleanup_confirmed:outcome='recovery_required'
                        elif cancelled():outcome='cancelled'
                        job.update(phase=outcome,error=error,completed_at=time.time(),total_seconds=time.perf_counter()-start)
                        if outcome!='completed':job['files']={}
                        elif job['first_preview_seconds'] is None:job['first_preview_seconds']=time.perf_counter()-start
                        self._persist_job(job)
                        self._release_terminal_job(job)
        try:
            with self.lock:job['future']=self.visual.submit(run)
        except Exception as exc:
            # PCM may already own a background slot even if visual enqueue fails.
            cleanup_error=None
            try:audio.result()
            except ProcessCleanupError as failure:cleanup_error=str(failure)
            except Exception:pass
            with self.lock:
                job.update(phase='recovery_required' if cleanup_error else 'failed',error=cleanup_error or str(exc),completed_at=time.time());self._persist_job(job)
                self._release_terminal_job(job)
            raise
        return self.status(jid)
    def status(self,jid):
        with self.lock:
            j=self.jobs[jid]
            return copy.deepcopy({k:v for k,v in j.items() if k not in ('cancel','future','snapshot','audio_future')})
    def cancel(self,jid):
        with self.lock:
            job=self.jobs[jid]
            # Cancellation stops work, it does not retract a published immutable
            # preview. Starting an export must not destroy the review's media URL.
            return self._request_cancel_locked(job)
    def close(self):
        with self.lock:
            if self.closed:return
            self.closed=True
        with self.lock:
            for j in self.jobs.values():self._request_cancel_locked(j)
        self.visual.shutdown(wait=True,cancel_futures=True);self.background.shutdown(wait=True,cancel_futures=True);self.audio_pool.shutdown(wait=True,cancel_futures=True);self.gpu.close();self.cpu.close();self.composition.close();self.cache.close();self.assets.close();self.audio_tasks.clear()
        if any(j['phase'] in ACTIVE_STATUSES for j in self.jobs.values()):raise RuntimeError('Runtime ownership cleanup still requires recovery')
        self.owner.close()
