"""Source/revision-bound canonical frame jobs; never accepts a client preview file."""
import json, time, tempfile, os, threading
from pathlib import Path
import cv2
from editing_core.adapters import legacy_state_to_timeline
from editing_core.rendering import TimelineFrameReader, output_dimensions
from editing_core.media import resolve_canonical_media
from editing_core.provenance import object_sha256, content_sha256, save_manifest
from editing_core.timebase import output_frame_count, output_frame_time_us

_PREPARE_LOCK = threading.Lock()

class EvidenceStore:
    def __init__(self, root, resolve=resolve_canonical_media):
        self.root=Path(root); self.root.mkdir(parents=True,exist_ok=True); self.resolve=resolve

    def binding(self,state):
        timeline=legacy_state_to_timeline(state)
        return {'revision':state['revision'],'timeline':object_sha256(timeline.model_dump(mode='json')),
                'media':{key:content_sha256(self.resolve(asset.resolver_uri)) for key,asset in sorted(timeline.media.items())}}

    def path(self,job_id):
        if len(job_id)!=64 or any(c not in '0123456789abcdef' for c in job_id): raise ValueError('Invalid typography job id')
        return self.root/job_id

    def review_binding(self,state,native_text=False):
        binding=self.binding(state)
        if native_text:
            from performance_pipeline.runtime import shared_runtime
            binding['native_dependencies']=shared_runtime().snapshot(state)['media']
        return binding

    def current(self,state,job_id):
        job=json.loads((self.path(job_id)/'job.json').read_text(encoding='utf-8'))
        if job['binding']!=self.review_binding(state,'native_review' in job):raise ValueError('Stale typography evidence: source or timeline changed')
        if 'native_review' in job:
            from .caption_context import POLICY,implementation_key
            descriptor={key:job[key] for key in ('schema','binding','intervals','brief','language','approved_copy','width','height','native_review','region_evidence')}
            if object_sha256(descriptor)!=job_id:raise ValueError('Native Type evidence metadata changed')
            if job['native_review']!={'policy':POLICY,'implementation':implementation_key()}:
                raise ValueError('Native Type evidence implementation changed; prepare it again')
        return job

    def prepare(self,state,intervals,brief,language='en',approved_copy=None,*,native_text=False,protected_regions=()):
        # Serialize in-process preparation; immutable complete jobs are published atomically.
        with _PREPARE_LOCK:
            return self._prepare(state,intervals,brief,language,approved_copy,native_text,protected_regions)

    def _prepare(self,state,intervals,brief,language,approved_copy,native_text,protected_regions):
        if state.get('color_grading',{}).get('enabled'):
            raise ValueError('Typography evidence currently supports canonical Sequence Color; global legacy post-composition grading requires a separate reviewed integration')
        if language not in ('en','hi','hinglish'):raise ValueError('Explicit supported language required')
        timeline=legacy_state_to_timeline(state)
        if not intervals or len(intervals)>8:raise ValueError('Prepare 1..8 proposed text windows')
        intervals=sorted(intervals)
        if any(a<0 or b<=a or b>timeline.duration_us for a,b in intervals):raise ValueError('Invalid text window')
        if sum(b-a for a,b in intervals)>20_000_000:raise ValueError('Review at most 20 seconds per job')
        if any(a[1]>b[0] for a,b in zip(intervals,intervals[1:])):raise ValueError('Overlapping review windows')
        indices=[i for i in range(output_frame_count(timeline.duration_us,timeline.fps_num,timeline.fps_den)) if any(a<=output_frame_time_us(i,timeline.fps_num,timeline.fps_den)<b for a,b in intervals)]
        if not indices or len(indices)>1200:raise ValueError('Review job requires 1..1200 output frames')
        binding=self.review_binding(state,native_text);w,h=output_dimensions(timeline,state)
        scale=min(1,640/max(w,h));w,h=round(w*scale),round(h*scale)
        descriptor={'schema':'typography-job-v1','binding':binding,'intervals':intervals,'brief':brief,'language':language,'approved_copy':approved_copy or [],'width':w,'height':h}
        if protected_regions and not native_text:raise ValueError('Protected native context requires native_text evidence')
        if native_text:
            if self.resolve is not resolve_canonical_media:raise ValueError('Native text evidence requires the canonical project media resolver')
            from .caption_context import POLICY,implementation_key,occupied_regions
            full_width,full_height=output_dimensions(timeline,state)
            descriptor['native_review']={'policy':POLICY,'implementation':implementation_key()}
            descriptor['region_evidence']=occupied_regions(state,timeline,indices,intervals,full_width,full_height,protected_regions)
        jid=object_sha256(descriptor);directory=self.path(jid)
        if (directory/'job.json').exists():return self.current(state,jid)
        work=tempfile.TemporaryDirectory(prefix='.type_',dir=self.root);staging=Path(work.name)
        start=time.perf_counter()
        resources=None
        if native_text:
            reader=None
            from editing_core.api import CompositionPreviewResources
            resources=CompositionPreviewResources()
        elif self.resolve is resolve_canonical_media:
            from performance_pipeline.runtime import shared_runtime
            runtime=shared_runtime();reader=runtime.reader(runtime.snapshot(state),w,h)
        else:
            reader=TimelineFrameReader(timeline,self.resolve,w,h)
        frames=[]
        try:
            for index in indices:
                timestamp=output_frame_time_us(index,timeline.fps_num,timeline.fps_den)
                if not any(a<=timestamp<b for a,b in intervals):continue
                path=staging/f'{index:06d}.png'
                if native_text:
                    from .caption_context import native_frame
                    frame=native_frame(state,timestamp,w,h,resources=resources)
                else:frame=reader.read(timestamp)
                if frame is None or not cv2.imwrite(str(path),frame):raise RuntimeError('Canonical frame extraction failed')
                frames.append({'index':index,'time_us':timestamp,'file':path.name,'sha256':content_sha256(path)})
        finally:
            if reader is not None:reader.release()
            if resources is not None:resources.close()
        if binding!=self.review_binding(state,native_text):raise ValueError('Media changed during preparation')
        job={**descriptor,'job_id':jid,'frames':frames,'seconds':time.perf_counter()-start,
             'semantic_review':'Attached agent must inspect imagery; no automatic OCR/tracking provider is installed'}
        if resources is not None:job['native_resources']=resources.metrics
        save_manifest(staging/'job.json',job)
        try:
            os.rename(staging,directory)
        except FileExistsError:
            # Another worker may have published the same immutable job.
            return self.current(state,jid)
        finally:work.cleanup()
        return job

    def sample_frames(self,job,start,end):
        rows=[row for row in job['frames'] if start<=row['time_us']<end]
        indices={rows[i]['index'] for i in sorted({0,len(rows)//2,len(rows)-1})} if rows else set()
        return self.frames(job,start,end,indices=indices)

    def frames(self,job,start,end,*,indices=None):
        for row in job['frames']:
            if start<=row['time_us']<end and (indices is None or row['index'] in indices):
                path=self.path(job['job_id'])/row['file']
                if content_sha256(path)!=row['sha256']:raise ValueError('Review image changed')
                frame=cv2.imread(str(path))
                if frame is None:raise ValueError('Review image unavailable')
                yield row['time_us'],frame
