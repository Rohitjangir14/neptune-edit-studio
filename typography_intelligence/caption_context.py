"""Native text evidence and non-optional occupied regions, using existing rasters."""
import copy
from pathlib import Path
import cv2
import numpy as np
from editing_core.provenance import object_sha256, content_sha256
from editing_core.timebase import output_frame_time_us

POLICY = 'native-caption-type-context-v1'


def implementation_key():
    root = Path(__file__).resolve().parents[1]
    names = ['typography_intelligence/caption_context.py', 'typography_intelligence/evidence.py',
        'typography_intelligence/director.py', 'editing_core/api.py', 'editing_core/caption_quality.py',
        'editing_core/caption_design.py', 'editing_core/caption_design_rendering.py',
        'editing_core/caption_motion.py', 'editing_core/caption_motion_rendering.py',
        'editing_core/caption_annotations.py', 'editing_core/caption_presentation.py',
        'export_engine.py', 'performance_pipeline/raster_states.py']
    from .art_direction import implementation_key as type_implementation_key
    return object_sha256({'native':{name: content_sha256(root/name) for name in names},'type':type_implementation_key()})


def occupied_regions(state, timeline, indices, intervals, width, height, reviewed_regions):
    """Protect actual visible alpha, including legacy frame-boundary behavior.

    Caption and heading rasters are measured separately so their intervening
    picture space remains available. No new shaping or blend math is used.
    """
    from .director import Region
    from editing_core.caption_quality import rendered_caption_state
    from export_engine import build_caption_postlayers, create_heading_banner
    projected = rendered_caption_state(state, timeline)
    captions, rasters, _ = build_caption_postlayers(projected, width, height, timeline.fps_num/timeline.fps_den)
    heading = create_heading_banner(width, height, projected.get('heading', {}))
    heading_image = np.asarray(heading) if heading is not None else None
    bounds_cache, regions, ends = {}, [], {}
    def bounds(image):
        coverage = image[..., 3] > 0
        ys = np.flatnonzero(np.any(coverage, axis=1)); xs = np.flatnonzero(np.any(coverage, axis=0))
        return (int(xs[0]), int(ys[0]), int(xs[-1])+1, int(ys[-1])+1) if len(xs) and len(ys) else None
    heading_bounds = bounds(heading_image) if heading_image is not None else None
    def append(origin, box, start, end):
        if box is None or end <= start:
            return
        key = (origin, box)
        if key in ends and regions[ends[key]]['region']['end_us'] == start:
            regions[ends[key]]['region']['end_us'] = end
            return
        x0, y0, x1, y1 = box
        region = Region(start_us=start, end_us=end, kind='source_text',
            box={'x': x0/width, 'y': y0/height, 'width': (x1-x0)/width, 'height': (y1-y0)/height})
        ends[key] = len(regions)
        regions.append({'origin': origin, 'region': region.model_dump(mode='json')})
    for index in indices:
        stamp = output_frame_time_us(index, timeline.fps_num, timeline.fps_den)
        finish = min(timeline.duration_us, output_frame_time_us(index+1, timeline.fps_num, timeline.fps_den))
        window = next((b for a,b in intervals if a <= stamp < b), None)
        if window is None:
            continue
        finish = min(finish, window)
        append('native_heading_alpha', heading_bounds, stamp, finish)
        active = captions.at(index)
        if active is not None:
            reference = active['bgra_matrix']
            identity = reference[0]
            if identity not in bounds_cache:
                bounds_cache[identity] = bounds(rasters.resolve(reference))
            append('native_caption_alpha', bounds_cache[identity], stamp, finish)
    for raw in reviewed_regions:
        region = Region.model_validate(raw)
        if not any(a <= region.start_us < region.end_us <= b for a,b in intervals):
            raise ValueError('Protected region must lie within a reviewed text window')
        regions.append({'origin':'customer_review', 'region':region.model_dump(mode='json')})
    if len(regions) > 2500:
        raise ValueError('Review fewer changing text/protected regions per evidence job')
    return regions


def native_frame(state, timestamp, width, height, *, resources=None):
    """Call the established native preview; never reconstruct its blend pipeline."""
    from editing_core.api import render_composition_preview
    from performance_pipeline.runtime import shared_runtime
    class SnapshotManager:
        def get_state(self):
            return copy.deepcopy(state)
    response = render_composition_preview(SnapshotManager(), timestamp, revision=state['revision'],
        include_captions=True, performance_runtime=shared_runtime,_resources=resources)
    if response.status_code != 200:
        raise ValueError('Native Type evidence failed: '+response.body.decode('utf-8', errors='replace')[:800])
    image = cv2.imdecode(np.frombuffer(response.body, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError('Native Type evidence PNG is unavailable')
    if image.shape[1] != width or image.shape[0] != height:
        image = cv2.resize(image, (width,height), interpolation=cv2.INTER_AREA)
    return image
