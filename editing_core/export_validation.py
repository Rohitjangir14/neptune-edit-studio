"""Decode required source endpoints before expensive grading/encoding."""
import os
from .source_clock import presentation_index,frame_at
from .pts_decoder import PTSDecoder

def validate_source_endpoints(timeline,resolve,cancel=None):
    windows={}
    for track in timeline.tracks:
        if track.kind!='video' or track.muted:continue
        for clip in track.items:
            if clip.enabled and clip.media_id:
                windows.setdefault(clip.media_id,set()).update((clip.source_in_us,max(clip.source_in_us,clip.source_out_us-1)))
    for layer in timeline.composition.layers:
        if layer.enabled and layer.layer_type.value=='VIDEO_LAYER' and layer.source_media_id:
            start=int(layer.content.get('source_start_us',0))
            windows.setdefault(layer.source_media_id,set()).update((start,start+layer.timeline_end_us-layer.timeline_start_us-1))
    checked=0
    for media_id,times in windows.items():
        path=resolve(timeline.media[media_id].resolver_uri)
        if os.path.splitext(path)[1].lower() in {'.png','.jpg','.jpeg','.webp','.bmp','.tif','.tiff'}:continue
        decoder=None
        try:
            stamps=presentation_index(path);decoder=PTSDecoder(path,stamps)
            for clock in sorted(times):
                if cancel and cancel():raise RuntimeError('Export cancelled during source preflight')
                decoder.read(frame_at(stamps,clock));checked+=1
        except Exception as exc:
            raise RuntimeError(f'Source decode preflight failed for {path}: {exc}. No graded frames were rendered. Try a verified lossless container remux; original media was not changed.') from exc
        finally:
            if decoder is not None:decoder.close()
    return checked
