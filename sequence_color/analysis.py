"""Cached multi-sample source evidence, excluding synthetic CONTAIN background."""
from pathlib import Path
import json,time
import cv2,numpy as np
from editing_core.adapters import legacy_state_to_timeline
from editing_core.provenance import object_sha256,content_sha256,save_manifest
from editing_core.media import resolve_canonical_media
from editing_core.rendering import TimelineFrameReader
from motion_intelligence.action_evidence import logical_shots
from media_probe import probe_video_color_profile
from .processing import normalize,W
POLICY='sequence-color-evidence-v1'
def measure(rgb):
 y=rgb@W;peak=rgb.max(2);sat=(peak-rgb.min(2))/np.maximum(peak,.001)
 usable=(y>.035)&(y<.85);neutral=usable&(sat<.18)
 hsv=cv2.cvtColor(rgb.astype(np.float32),cv2.COLOR_RGB2HSV);colored=(sat>.5)&(peak>.12)
 hues=np.histogram(hsv[...,0][colored],bins=12,range=(0,360))[0].astype(float);hues=hues/max(1,hues.sum())
 neutral_rgb=np.median(rgb[neutral],axis=0) if neutral.sum()>100 else np.ones(3)
 # Skin-color proxy is diagnostic only, not a semantic skin detector.
 return {'p05':float(np.quantile(y,.05)),'p50':float(np.quantile(y,.5)),'p90':float(np.quantile(y,.9)),'p99':float(np.quantile(y,.99)),
  'midtone':float(np.median(y[usable])) if usable.any() else 0,'saturation':float(np.median(sat[usable])) if usable.any() else 0,
  'colored_fraction':float(colored.mean()),'neutral_fraction':float(neutral.mean()),'neutral_rgb':neutral_rgb.tolist(),'hues':hues.tolist(),
  'clipped':float((peak>=.995).mean()),'black_fraction':float((peak<.02).mean())}
def analyze(state,root='data/sequence_color'):
 clock=time.perf_counter();timeline=legacy_state_to_timeline(state);shots=logical_shots(timeline);root=Path(root)
 hashes={m:content_sha256(resolve_canonical_media(timeline.media[m].resolver_uri)) for m in {c.media_id for s in shots for c in s['clips']}}
 reader=TimelineFrameReader(timeline,resolve_canonical_media,192,192);results=[]
 try:
  for shot in shots:
   clips=shot['clips'];media=timeline.media[clips[0].media_id];path=resolve_canonical_media(media.resolver_uri)
   normalizations=[c.properties.get('source_normalization') for c in clips]
   if any(n is not None for n in normalizations) and any(n!=normalizations[0] for n in normalizations[1:]):
    raise ValueError('Sequence analysis requires coherent source normalization across a retime group')
   binding=reader.source_normalizations.get(clips[0].item_id)
   if binding is not None:
    from editing_core.source_normalization import derived_profile
    profile=derived_profile()
   else:profile=probe_video_color_profile(path)
   key_data={'policy':POLICY,'sha':hashes[media.media_id],'profile':profile.model_dump(mode='json'),'intervals':[(c.source_in_us,c.source_out_us,c.speed_num,c.speed_den,c.timeline_end_us-c.timeline_start_us) for c in clips]}
   if binding is not None:
    from editing_core.source_normalization import implementation_identity
    key_data.update(source_normalization=binding.model_dump(mode='json'),normalization_implementation=implementation_identity())
   key=object_sha256(key_data)
   directory=root/key;cache=directory/'evidence.json'
   if cache.exists():evidence=json.loads(cache.read_text());hit=True
   else:
    samples=[];span=clips[-1].timeline_end_us-clips[0].timeline_start_us
    for index,fraction in enumerate((.15,.5,.85)):
     t=clips[0].timeline_start_us+round(span*fraction);mapping=timeline.map_output_to_source(t)
     raw=reader._capture_frame(path,mapping['source_us'],clip_id=mapping['clip_id'] if binding is not None else shot['id']);h,w=raw.shape[:2];raw=cv2.resize(raw,(max(1,round(w*384/max(h,w))),max(1,round(h*384/max(h,w)))),interpolation=cv2.INTER_AREA)
     if binding is not None:
      from editing_core.source_normalization import normalize as normalize_source
      raw=normalize_source(raw,binding)
     rgb=normalize(raw[...,::-1].astype(np.float32)/255,profile);directory.mkdir(parents=True,exist_ok=True);cv2.imwrite(str(directory/f'{index}.png'),raw)
     samples.append({'source_us':mapping['source_us'],'metrics':measure(rgb),'frame':str(directory/f'{index}.png')})
    scalar=['p05','p50','p90','p99','midtone','saturation','colored_fraction','neutral_fraction','clipped','black_fraction']
    metrics={k:float(np.median([s['metrics'][k] for s in samples])) for k in scalar}
    metrics['hues']=np.mean([s['metrics']['hues'] for s in samples],axis=0).tolist();metrics['neutral_rgb']=np.median([s['metrics']['neutral_rgb'] for s in samples],axis=0).tolist()
    metrics['temporal_luma_spread']=float(np.ptp([s['metrics']['midtone'] for s in samples]));metrics['temporal_hue_spread']=float(np.max(np.std([s['metrics']['hues'] for s in samples],axis=0)))
    evidence={'key':key,'source_sha256':hashes[media.media_id],'profile':profile.model_dump(mode='json'),'metrics':metrics,'samples':samples}
    if binding is not None:evidence.update(source_normalization=binding.model_dump(mode='json'),original_profile=binding.profile.model_dump(mode='json'))
    save_manifest(cache,evidence);hit=False
   results.append({**evidence,'shot_id':shot['id'],'clip_ids':[c.item_id for c in clips],'media_id':media.media_id,'start_us':clips[0].timeline_start_us,'end_us':clips[-1].timeline_end_us,'protected':timeline.track('video').locked or any(c.locked or c.properties.get('sequence_color',{}).get('manual') for c in clips),'cache_hit':hit})
 finally:reader.release()
 return {'policy':POLICY,'shots':results,'wall_seconds':time.perf_counter()-clock,'revision':state['revision']}
