"""Source evidence adapter for the EXISTING compositor; no alternate renderer."""
from pathlib import Path
import cv2,numpy as np
from editing_core.provenance import content_sha256
from editing_core.composition import Transform2D
from editing_core.source_clock import presentation_index,frame_at
from .store import EvidenceReader

def is_occluder(layer):return layer.layer_type.value=='DERIVED_VISUAL_LAYER' and layer.content.get('source_mask_v1',{}).get('mode')=='same_source_occlusion'

def evidence_dependencies(asset,resolve):
    if asset.generation_method!='neptune-temporal-masking-v1':return {}
    reader=EvidenceReader(resolve(asset.matte_reference)).validate()
    return {str(path):digest for path,digest in reader.files()}

class SourceOcclusion:
    def __init__(self,timeline,resolve,width,height):
        self.timeline=timeline;self.resolve=resolve;self.width=width;self.height=height
        self.readers={};self.source_bindings={}
    def _verify_source(self,path,expected):
        path=Path(path);s=path.stat();stamp=(s.st_size,s.st_mtime_ns,s.st_ctime_ns)
        if self.source_bindings.get(str(path))!=(stamp,expected):
            if content_sha256(path)!=expected:raise ValueError('Mask source changed; regenerate evidence')
            self.source_bindings[str(path)]=(stamp,expected)
    def sources(self,timestamp,base):
        from editing_core.rendering import apply_transform
        from editing_core.transitions import transition_interval
        mapping=None if self.timeline.track('video').muted else self.timeline.map_output_to_source(timestamp)
        sources={}
        for layer in self.timeline.composition.layers:
            if not is_occluder(layer) or not layer.enabled or not layer.timeline_start_us<=timestamp<layer.timeline_end_us:continue
            if layer.transform!=Transform2D() or layer.animations or layer.tracking_binding:raise ValueError('Same-source occlusion follows canonical video transform; independent transform requires a different derived use')
            derived=next(d for d in self.timeline.composition.derived_assets if d.derived_asset_id==layer.derived_asset_id)
            binding=layer.content['source_mask_v1'];name=derived.derived_asset_id
            # Trimmed gaps, muted picture and different source shots cannot
            # acquire pixels from the original bound subject.
            rgba=np.zeros((self.height,self.width,4),np.uint8);sources[name]=rgba
            if not mapping or mapping['media_id']!=derived.source_media_id:continue
            if any(l.enabled and l.layer_type.value=='VIDEO_LAYER' and l.timeline_start_us<=timestamp<l.timeline_end_us for l in self.timeline.composition.layers):
                raise ValueError('Source occlusion with a composition video/camera layer requires a shared projection binding; use canonical clip transforms or omit this occlusion')
            for transition in self.timeline.composition.transitions:
                if transition.enabled:
                    start,end,*_=transition_interval(self.timeline,transition)
                    if start<=timestamp<end:raise ValueError('Source occlusion across an active two-source transition requires a reviewed transition-specific binding')
            path=self.resolve(derived.matte_reference)
            if path not in self.readers:self.readers[path]=EvidenceReader(path).validate()
            reader=self.readers[path];e=reader.evidence
            if content_sha256(path)!=reader.manifest_sha:raise ValueError('Mask manifest changed during render')
            if binding['evidence_sha256']!=reader.manifest_sha or binding['evidence_id']!=e.evidence_id:raise ValueError('Composition mask evidence binding changed')
            if e.request.source_media_id!=derived.source_media_id:raise ValueError('Composition source/evidence mismatch')
            source_path=self.resolve(self.timeline.media[derived.source_media_id].resolver_uri)
            self._verify_source(source_path,e.request.source_sha256)
            index=0 if e.still else frame_at(presentation_index(source_path),mapping['source_us'])
            alpha,row=reader.alpha(binding['identity_id'],index)
            if row.quality.decision=='ABSTAIN' and not binding.get('diagnostic_review',False):raise ValueError('Unreliable mask cannot drive a creative edit')
            if row.quality.decision=='ADJUST' and not binding.get('diagnostic_review',False) and not binding.get('reviewed_adjustment',False):raise ValueError('Mask needs visual refinement/review before creative use')
            if not e.still:
                stamp=presentation_index(source_path)[index]
                if row.pts!=stamp:raise ValueError('Mask/source presentation timestamp mismatch')
            clip=self.timeline.item(mapping['clip_id'])[1]
            # Round crop margins in ORIGINAL source pixels, just like picture.
            if alpha.shape!=(e.source_height,e.source_width):alpha=cv2.resize(alpha,(e.source_width,e.source_height),interpolation=cv2.INTER_LINEAR)
            projected=apply_transform(cv2.cvtColor(alpha,cv2.COLOR_GRAY2BGR),clip.transform,self.width,self.height,clip.properties.get('framing_mode','COVER'),mask_plane=True)[...,0]
            rgba=cv2.cvtColor(base,cv2.COLOR_BGR2RGBA);rgba[...,3]=projected;rgba[projected==0,:3]=0
            sources[name]=rgba
        return sources
