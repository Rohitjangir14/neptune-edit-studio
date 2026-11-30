"""Immutable evidence publication and strict content validation."""
from __future__ import annotations
import json,sys,os,time,threading,subprocess,tempfile,shutil,uuid
from pathlib import Path
from collections import OrderedDict
from editing_core.provenance import content_sha256
from performance_pipeline.cache import key
from .contracts import Request,Evidence,evidence_key
from owned_process import popen

class EvidenceReader:
    def __init__(self,path):
        self.path=Path(path).resolve()
        if self.path.stat().st_size>16*1024*1024:raise ValueError('Evidence manifest exceeds limit')
        self.evidence=Evidence.model_validate_json(self.path.read_text(encoding='utf-8'))
        self.manifest_sha=content_sha256(self.path);self.cached=OrderedDict()
    def files(self):
        for obj in self.evidence.objects:
            for frame in obj.frames:
                yield self.path.parent/frame.alpha_file,frame.alpha_sha256
                yield self.path.parent/frame.occupancy_file,frame.occupancy_sha256
    def validate(self):
        if content_sha256(self.path)!=self.manifest_sha:raise ValueError('Mask manifest changed')
        for path,digest in self.files():
            if not path.resolve().is_relative_to(self.path.parent):raise ValueError('Mask dependency escapes evidence directory')
            if content_sha256(path)!=digest:raise ValueError('Mask evidence bytes changed')
        return self
    def alpha(self,identity_id,index):
        import cv2
        obj=next((o for o in self.evidence.objects if o.identity_id==identity_id),None)
        if obj is None:raise ValueError('Mask identity missing')
        offset=index-self.evidence.request.first_frame
        if not 0<=offset<len(obj.frames):raise ValueError('No mask evidence for requested source frame')
        frame=obj.frames[offset];path=self.path.parent/frame.alpha_file
        # Revalidate before every cache access; pixel storage is bounded to two frames.
        if content_sha256(path)!=frame.alpha_sha256:raise ValueError('Mask alpha changed')
        if frame.alpha_file not in self.cached:
            image=cv2.imread(str(path),cv2.IMREAD_UNCHANGED)
            if image is None or image.ndim!=2 or image.dtype.name!='uint8' or image.shape!=(self.evidence.mask_height,self.evidence.mask_width):raise ValueError('Mask dimensions/type mismatch')
            self.cached[frame.alpha_file]=image
            while len(self.cached)>2:self.cached.popitem(last=False)
        return self.cached[frame.alpha_file].copy(),frame

class Store:
    def __init__(self,root='data/masking_evidence',*,repo=None,cuda_python=None,dependencies=None,max_bytes=4*1024**3):
        self.repo=Path(repo or Path(__file__).resolve().parents[1]).resolve()
        self.root=Path(root).resolve();self.root.mkdir(parents=True,exist_ok=True)
        default_python=self.repo/'data/masking_runtime'/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
        self.cuda_python=Path(cuda_python or os.environ.get('NEPTUNE_MASKING_PYTHON',default_python))
        from .dependencies import dependency_root
        self.dependencies=dependency_root(self.repo,dependencies)
        self.max_bytes=max_bytes;self.lock=threading.Lock()
    def python(self,request):return str(self.cuda_python) if request.device=='cuda' else sys.executable
    def deployment_status(self):
        """Cheap host preflight; readiness is not model/edge qualification."""
        from .dependencies import verify_dependencies
        try:
            deps=verify_dependencies(self.dependencies)
            return {'available':True,'dependency_mode':deps['mode'],'dependency_root':str(self.dependencies),
                    'verified_dependency_files':len(deps['files']),'cuda_python_present':self.cuda_python.is_file(),
                    'model_inference_qualified':False,'network_downloads':0}
        except (ValueError,RuntimeError,OSError) as exc:
            return {'available':False,'error':str(exc),'model_inference_qualified':False,'network_downloads':0}
    def fingerprint(self,request):
        # Hash deployed model code, configs, weights, adapter and dependency
        # metadata. Editing text/color/audio never changes this identity.
        models=self.repo/'data/masking_models'
        folder=models/('sam2' if request.provider=='sam2.1-tiny' else 'EfficientTAM')
        files=[p for p in folder.rglob('*') if p.is_file() and p.suffix in ('.py','.yaml')]
        files.append(models/('sam2.1_hiera_tiny.pt' if request.provider=='sam2.1-tiny' else 'efficienttam/efficienttam_ti_512x512.pt'))
        if request.refinement=='vitmatte-small':files.extend(models/'vitmatte'/n for n in ('config.json','preprocessor_config.json','model.safetensors'))
        files.extend(self.repo/'temporal_masking'/n for n in ('__init__.py','contracts.py','quality.py','reassessment.py','worker.py','dependencies.py'))
        files.extend(self.repo/'editing_core'/n for n in ('source_clock.py','pts_decoder.py'))
        from .dependencies import verify_dependencies
        dependency_fingerprint=verify_dependencies(self.dependencies)
        # Include framework identity from the selected execution environment.
        import importlib.metadata
        environment=self.cuda_python.parent.parent
        runtime_paths=[environment/'Lib/site-packages'] if os.name=='nt' else list((environment/'lib').glob('python*/site-packages'))
        distributions=importlib.metadata.distributions(path=[str(p) for p in runtime_paths]) if request.device=='cuda' else importlib.metadata.distributions()
        versions={d.metadata['Name']:d.version for d in distributions if d.metadata.get('Name','').lower() in ('torch','torchvision','numpy','pillow','av')}
        return {'files':{str(p.relative_to(self.repo)).replace('\\','/'):content_sha256(p) for p in sorted(set(files))},'dependencies':dependency_fingerprint,'frameworks':versions,'precision':'float32','hole_fill_extension':False,'forward_memory_adapter':'bounded-v1'}
    def generate(self,source,request,*,cancel=lambda:False,current_revision=None,expected_revision=None,publication_guard=None):
        request=Request.model_validate(request);source=Path(source).resolve()
        verified_stamp=None
        def check(full=False):
            nonlocal verified_stamp
            if cancel():raise RuntimeError('Cancelled masking work; not published')
            if current_revision and current_revision()!=expected_revision:raise RuntimeError('Stale masking revision; not published')
            stat=source.stat();stamp=(stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns)
            if full or stamp!=verified_stamp:
                if content_sha256(source)!=request.source_sha256:raise ValueError('Mask source content changed')
                verified_stamp=stamp
        check(full=True);fingerprint=self.fingerprint(request);eid=evidence_key(request,fingerprint);destination=self.root/eid
        def hit():
            p=destination/'evidence.json'
            if not p.is_file():return None
            reader=EvidenceReader(p).validate()
            if reader.evidence.evidence_id!=eid or reader.evidence.request!=request or reader.evidence.provider_fingerprint!=fingerprint:raise ValueError('Cached evidence identity mismatch')
            check(full=True);return {'path':str(p),'evidence_id':eid,'cache_hit':True,'segmentation_reruns':0,'tracking_reruns':0}
        # One model process at a time per store; waiting checks cancellation.
        while not self.lock.acquire(timeout=.1):check()
        try:
            cached=hit()
            if cached:return cached
            check()
            if not Path(self.python(request)).is_file():raise ValueError('Configured masking Python is unavailable; use CPU or install the optional runtime')
            used=sum(p.stat().st_size for p in self.root.rglob('*') if p.is_file())
            # Never evict media referenced by projects. Require explicit storage
            # maintenance instead of deleting referenced evidence automatically.
            if used>=self.max_bytes:raise ValueError('Mask evidence storage budget reached')
            # Quality-policy fixes must not throw away expensive valid model
            # pixels. Model/source/prompt changes never enter this reuse path.
            from .reassessment import same_inference,reassess
            for prior in sorted(self.root.glob('*/evidence.json')):
                check()
                candidate=EvidenceReader(prior)
                if candidate.evidence.request!=request or not same_inference(candidate.evidence.provider_fingerprint,fingerprint):continue
                size=sum(p.stat().st_size for p,d in candidate.files())
                if used+size>self.max_bytes:raise ValueError('Mask reassessment exceeds storage budget')
                publication=self.root/('.publish_'+uuid.uuid4().hex);publication.mkdir()
                try:
                    reassess(candidate,source,publication,fingerprint,eid,check)
                    check(full=True)
                    if self.fingerprint(request)!=fingerprint:raise ValueError('Model/adapter changed during reassessment')
                    publish=lambda:os.replace(publication,destination)
                    if publication_guard:publication_guard(publish)
                    else:publish()
                finally:
                    if publication.exists() and publication.resolve().is_relative_to(self.root):shutil.rmtree(publication)
                return {'path':str(destination/'evidence.json'),'evidence_id':eid,'cache_hit':False,'inference_cache_hit':True,'segmentation_reruns':0,'tracking_reruns':0}
            with tempfile.TemporaryDirectory(prefix='.masking_',dir=self.root) as work:
                stage=Path(work);output=stage/'result';output.mkdir()
                payload={'repo':str(self.repo),'dependencies':str(self.dependencies),'source':str(source),'request':request.model_dump(mode='json'),'fingerprint':fingerprint,'evidence_id':eid,'output':str(output)}
                spec=stage/'request.json';spec.write_text(json.dumps(payload,allow_nan=False),encoding='utf-8')
                with (stage/'worker.log').open('wb') as log:
                    env=os.environ.copy();env.update(PYTHONDONTWRITEBYTECODE='1',PYTHONFAULTHANDLER='1',OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1')
                    proc=popen([self.python(request),'-B',str(self.repo/'temporal_masking/worker.py'),str(spec)],cwd=self.repo,stdout=log,stderr=subprocess.STDOUT,env=env,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                    start=time.monotonic()
                    try:
                        while proc.poll() is None:
                            check()
                            if time.monotonic()-start>3600:raise RuntimeError('Masking worker exceeded one-hour execution bound')
                            if sum(p.stat().st_size for p in output.glob('*') if p.is_file())+used>self.max_bytes:raise RuntimeError('Mask evidence storage budget exceeded; not published')
                            time.sleep(.1)
                    except BaseException:
                        proc.terminate()
                        try:proc.wait(timeout=10)
                        except subprocess.TimeoutExpired:proc.kill();proc.wait(timeout=10)
                        raise
                    finally:proc.close(timeout=10)
                if proc.returncode:
                    tail=(stage/'worker.log').read_text(encoding='utf-8',errors='replace')[-6000:]
                    raise RuntimeError(f'Masking provider failed (exit {proc.returncode}; no fallback result published): {tail}')
                evidence=EvidenceReader(output/'evidence.json').validate().evidence
                if evidence.evidence_id!=eid or evidence.request!=request:raise ValueError('Worker returned wrong evidence binding')
                check(full=True)
                if self.fingerprint(request)!=fingerprint:raise ValueError('Model/adapter changed during inference; not published')
                shutil.copyfile(stage/'worker.log',output/'worker.log')
                # Python's private TemporaryDirectory ACL must not become the
                # published media directory ACL on Windows. Copy bytes into a
                # normal sibling staging directory inheriting the managed root,
                # then atomically rename it. No security settings are changed.
                publication=self.root/('.publish_'+uuid.uuid4().hex)
                try:
                    shutil.copytree(output,publication,copy_function=shutil.copyfile)
                    check(full=True)
                    publish=lambda:os.replace(publication,destination)
                    if publication_guard:publication_guard(publish)
                    else:publish()
                finally:
                    if publication.exists() and publication.resolve().is_relative_to(self.root):shutil.rmtree(publication)
            return {'path':str(destination/'evidence.json'),'evidence_id':eid,'cache_hit':False,'segmentation_reruns':evidence.metrics['segmentation_runs'],'tracking_reruns':evidence.metrics['tracking_steps']}
        finally:self.lock.release()
