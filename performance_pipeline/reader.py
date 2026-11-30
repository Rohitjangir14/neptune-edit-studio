"""Dependency-specific reuse around the single canonical compositor."""
import copy,time
import cv2,numpy as np
from editing_core.rendering import TimelineFrameReader
from editing_core.composition import CompositionRenderer
from .cache import key
from .frame_codec import encode,decode,encode_overlay,decode_overlay,OVERLAY_MAGIC
from editing_core.timebase import output_frame_count

def picture_descriptor(timeline,media):
    raw=timeline.model_dump(mode='json')
    # Revisions gate publication, not the identity of unchanged picture pixels.
    raw.pop('project_revision',None);raw.pop('project_settings',None)
    # The reader's explicit width/height already key the actual raster. Export
    # temporarily changes these saved defaults for review size; evidence keeps
    # project defaults while requesting that same raster. Their pixels agree.
    raw.get('output_settings',{}).pop('width',None)
    raw.get('output_settings',{}).pop('height',None)
    raw['tracks']=[t for t in raw['tracks'] if t['kind']!='audio']
    used={i.get('media_id') for t in raw['tracks'] for i in t['items'] if i.get('media_id')}
    for layer in raw['composition']['layers']:
        if layer.get('source_media_id'):used.add(layer['source_media_id'])
    # Derived assets may reference independent mattes; identities come from the
    # request snapshot, which includes every registered media and matte path.
    used.update(a.get('source_media_id') for a in raw['composition'].get('derived_assets',[]))
    raw['media']={m:v for m,v in raw['media'].items() if m in used}
    return {'timeline':raw,'media':{m:v for m,v in media.items() if m in used or m.startswith(('matte:','transition-mask:'))}}

class CachedReader:
    def __init__(self,timeline,resolve,width,height,cache,media,implementation,gpu=None,cancel=None,validate=None,*,composition_executor=None):
        self.timeline=timeline;self.resolve=resolve;self.width=width;self.height=height;self.cache=cache;self.cancel=cancel
        self.seconds=0.;self.computed=0;self.base_computed=0
        self.timings={'cache_read_seconds':0.,'cache_write_seconds':0.,'composition_seconds':0.}
        self.validate=validate;self.written=set()
        # A picture-cache hit must still validate the audio source/graph that
        # authored an active colour progression. Ordinary audio-independent
        # picture reuse remains unchanged for static grades and story-only work.
        from color_vnext.progression import LookProgression,validate_music
        checked=set()
        for track in timeline.tracks:
            if track.kind!='video':continue
            for clip in track.items:
                raw=clip.properties.get('sequence_color',{})
                spec=LookProgression.model_validate(raw['progression']) if raw.get('progression') is not None else None
                if raw.get('enabled',True) and raw.get('strength',1)>0 and spec is not None:
                    identity=spec.model_dump_json()
                    if identity not in checked:validate_music(timeline,spec,resolve);checked.add(identity)
        self.pending={};self.pending_bytes=0
        # Admission is per frame; Cache's actual-byte LRU enforces the quota.
        # Long timelines must not disable persistence for every single frame.
        self.persist=width*height*3<=cache.limit
        from temporal_masking.composition import is_occluder,SourceOcclusion
        self.split=all(l.layer_type.value in ('TEXT_LAYER','GRAPHIC_LAYER') or is_occluder(l) for l in timeline.composition.layers)
        self.source_occlusion=SourceOcclusion(timeline,resolve,width,height) if self.split and any(is_occluder(l) for l in timeline.composition.layers) else None
        base=timeline.model_copy(deep=True)
        if self.split:base.composition.layers=[]
        execution='opencl-or-reference-v1' if gpu and gpu.enabled else 'reference-cpu'
        if composition_executor is not None and composition_executor.enabled:execution+=':canonical-opencl-composition-v1'
        self.base_key=key([implementation,execution,width,height,picture_descriptor(base,media)])
        self.full_key=key([implementation,execution,width,height,picture_descriptor(timeline,media)])
        self.reader=TimelineFrameReader(base,resolve,width,height,decode_backend='pts',color_executor=gpu,composition_executor=composition_executor,cancel=cancel)
        # Validate lyric receipts even when the base picture has no text layers.
        if any(l.content.get('typography_v1',{}).get('lyric') for l in timeline.composition.layers):
            from typography_intelligence.contracts import validate_media
            validate_media(timeline,resolve)
        self.compositor=CompositionRenderer(width,height,executor=composition_executor,cancel=cancel) if self.split and timeline.composition.layers else None
    def _check(self):
        if self.cancel and self.cancel():raise RuntimeError('Obsolete/cancelled dependent render')
    def _get(self,k,kind):
        start=time.perf_counter()
        try:return self._get_impl(k,kind)
        finally:self.timings['cache_read_seconds']+=time.perf_counter()-start
    def _get_impl(self,k,kind):
        data=self.pending.get((k,kind))
        if data is None:data=self.cache.get(k,kind)
        if data is None:return None
        if data[:4]==OVERLAY_MAGIC:
            if len(data)<84:raise ValueError('Invalid overlay cache header')
            base_key=data[4:68].decode('ascii')
            base=self.pending.get((base_key,'picture'))
            if base is None:base=self.cache.get(base_key,'picture')
            if base is None:return None  # Independent quota eviction is a miss.
            if base[:4]==OVERLAY_MAGIC:raise ValueError('Cached pictures cannot depend on overlays')
            return decode_overlay(data,decode(base,(self.height,self.width,3)),(self.height,self.width,3))
        return decode(data,(self.height,self.width,3))
    def _put(self,k,kind,frame,*,base=None,base_key=None):
        start=time.perf_counter()
        try:return self._put_impl(k,kind,frame,base=base,base_key=base_key)
        finally:self.timings['cache_write_seconds']+=time.perf_counter()-start
    def _put_impl(self,k,kind,frame,*,base=None,base_key=None):
        if not self.persist:return
        data=encode_overlay(base,frame,base_key) if base is not None else encode(frame)
        identity=(k,kind)
        self.pending_bytes-=len(self.pending.get(identity,b''))
        self.pending[identity]=data;self.pending_bytes+=len(data)
        self.written.add(k)
        if len(self.pending)>=16 or self.pending_bytes>=min(8*1024**2,self.cache.limit):self._flush()
    def _flush(self):
        if self.pending:
            self.cache.put_many([(k,kind,data) for (k,kind),data in self.pending.items()])
            self.pending.clear();self.pending_bytes=0
    def read(self,timestamp):
        self._check();start=time.perf_counter()
        # Only active text affects this frame, so an edit in one interval keeps
        # all other final frames reusable, even if the global revision changed.
        active=[l.model_dump(mode='json') for l in self.timeline.composition.layers if l.enabled and l.timeline_start_us<=timestamp<l.timeline_end_us]
        fk=key([self.base_key,active,timestamp]) if self.split else key([self.full_key,timestamp])
        frame=self._get(fk,'frame')
        if frame is None:
            base_for_cache=None
            bk=key([self.base_key,timestamp]);frame=self._get(bk,'picture') if self.split and active else None
            if frame is None:
                frame=self.reader.read(timestamp);self.base_computed+=1
                if self.split and active:self._put(bk,'picture',frame)
            if self.compositor and active:
                base_for_cache=frame
                composition_start=time.perf_counter()
                sources=self.source_occlusion.sources(timestamp,frame) if self.source_occlusion else {}
                frame=cv2.cvtColor(self.compositor.render(self.timeline.composition,timestamp,sources,background=cv2.cvtColor(frame,cv2.COLOR_BGR2RGBA)),cv2.COLOR_RGBA2BGR)
                self.timings['composition_seconds']+=time.perf_counter()-composition_start
            self._check();self._put(fk,'frame',frame,base=base_for_cache,base_key=bk if base_for_cache is not None else None);self.computed+=1
        self.seconds+=time.perf_counter()-start
        return frame
    def release(self):
        try:
            self.reader.release()
            if self.validate and not self.validate():
                raise RuntimeError('Source changed during frame processing; cached work discarded')
            start=time.perf_counter()
            try:self._flush()
            finally:self.timings['cache_write_seconds']+=time.perf_counter()-start
        except BaseException:
            self.pending.clear();self.pending_bytes=0
            self.cache.discard(self.written);raise
