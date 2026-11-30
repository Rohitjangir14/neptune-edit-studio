"""Caption adapter over existing Type shaping/rendering and native postlayers."""
from collections import OrderedDict
import copy
import numpy as np
from PIL import Image, ImageDraw

from typography_intelligence.rendering import render, downsample
from editing_core.composition import alpha_over
from .caption_design import KEY, MODES, CaptionDesign, geometry, accent_color, emphasis_status
from .timebase import output_frame_count, output_frame_time_us
from .adapters import legacy_state_to_timeline
from substile.src.text_core import join_words_for_display


def frame_boundary(us, count, fps_num, fps_den):
    """First canonical output frame whose rounded microsecond clock reaches us."""
    lo, hi = 0, count
    while lo < hi:
        mid = (lo + hi) // 2
        if output_frame_time_us(mid, fps_num, fps_den) < us:
            lo = mid + 1
        else:
            hi = mid
    return lo


def token_for_word(item, index):
    tokens = [w.word for w in item.words]
    if join_words_for_display(tokens) != item.text:
        raise ValueError('Displayed caption text differs from timed word records; review text before emphasis')
    return len(join_words_for_display(tokens[:index + 1]).split()) - 1


def raster(item, raw_design, width, height, active=False, underline=0.0, heading=None,
           display_item=None, prefix_tokens=0, force_devanagari=False):
    design = CaptionDesign.model_validate(raw_design)
    spec, placed, bounds, _ = geometry(display_item if display_item is not None else item, design, width, height,
                                      force_devanagari=force_devanagari)
    text = render(spec.model_dump(mode='json'), width, height, 0,
                  item.timeline_end_us - item.timeline_start_us)
    canvas = Image.new('RGBA', (width, height)); draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle(bounds, radius=max(3, round(design.size * height * .25)),
                           fill=(*design.brand.background, round(255 * MODES[design.mode]['opacity'])))
    word_bounds = None
    if active and design.emphasis_word is not None:
        token = token_for_word(item, design.emphasis_word) + prefix_tokens
        if token >= len(placed):
            raise ValueError('Emphasis cannot be mapped to the shaped text')
        _, mask, x, y = placed[token]
        coverage = Image.new('RGBA', (width * 2, height * 2))
        patch = Image.new('RGBA', mask.size, (0, 0, 0, 0)); patch.putalpha(mask)
        coverage.paste(patch, (x, y))
        selected = downsample(coverage, width, height)[..., 3] > 0
        text[selected, :3] = accent_color(design)
        word_bounds = (x / 2, y / 2, (x + mask.width) / 2, (y + mask.height) / 2)
    if design.mode == 'expressive_creator':
        x0, y0, x1, y1 = bounds
        draw.line((x0 + 4, y1 - 2, min(x1 - 4, x0 + max(12, round((x1 - x0) * .22))), y1 - 2),
                  fill=(*design.brand.accent, 255), width=2)
    if word_bounds and underline > 0:
        x0, y0, x1, y1 = word_bounds
        y = round(y1 + design.size * height * .10)
        draw.line((round(x0), y, round(x0 + (x1 - x0) * underline), y),
                  fill=(*design.brand.accent, 255), width=max(1, round(design.size * height * .05)))
    result = alpha_over(np.array(canvas), text)
    if heading is not None:
        result = alpha_over(result, np.array(heading))
    return result[..., [2, 1, 0, 3]].copy()


class DesignedCue:
    def __init__(self, item, raw_design, width, height, timeline, rasters, heading, *, display=None, prefix_tokens=0, force_devanagari=False):
        self.item = item.model_copy(deep=True)
        self.design = CaptionDesign.model_validate(raw_design)
        self.width, self.height = width, height
        self.timeline, self.rasters, self.heading = timeline, rasters, heading
        self.display = display.model_copy(deep=True) if display is not None else None
        self.prefix_tokens, self.force_devanagari = prefix_tokens, force_devanagari
        self.states = OrderedDict()

    def state(self, frame):
        now = output_frame_time_us(frame, self.timeline.fps_num, self.timeline.fps_den)
        if self.design.motion is not None:
            from .caption_motion import state
            from .caption_motion_rendering import raster as motion_raster
            key=('motion',*state(self.item,self.design.motion,now))
            if key not in self.states:
                self.states[key]=self.rasters.defer(motion_raster,self.item,self.design.model_dump(mode='json'),self.width,self.height,now,self.heading,self.display,self.prefix_tokens,self.force_devanagari)
                if len(self.states)>64:self.states.popitem(last=False)
            self.states.move_to_end(key)
            return self.states[key]
        active, progress = False, 0
        if self.design.mode == 'expressive_creator' and self.design.intensity > 0 and emphasis_status(self.item, self.design) == 'reviewed':
            word = self.item.words[self.design.emphasis_word] if self.design.emphasis_word is not None else None
            if word is not None and word.start_us <= now < word.end_us:
                active = True
                if self.design.intensity > .5:
                    progress = round(1000 * (now - word.start_us) / max(1, word.end_us - word.start_us))
        key = (active, progress)
        if key not in self.states:
            self.states[key] = self.rasters.defer(raster, self.item, self.design.model_dump(mode='json'),
                self.width, self.height, active, progress / 1000, self.heading,
                self.display, self.prefix_tokens, self.force_devanagari)
            if len(self.states) > 64:
                self.states.popitem(last=False)
        self.states.move_to_end(key)
        return self.states[key]


class CaptionIndex:
    def __init__(self, rows):
        from performance_pipeline.raster_states import IntervalIndex
        self.index = IntervalIndex(rows)

    def at(self, frame):
        row = self.index.at(frame)
        if row is None or 'designed_cue' not in row:
            return row
        return {**row, 'bgra_matrix': row['designed_cue'].state(frame)}


def designed_row(project_state, subtitle_id, width, height, rasters, heading, *, timeline=None, item=None):
    timeline = timeline if timeline is not None else legacy_state_to_timeline(project_state)
    item = item if item is not None else timeline.item(subtitle_id)[1]
    raw = item.style[KEY]
    # Validate fit now, not halfway through export. Rendering stays lazy/bounded.
    geometry(item, CaptionDesign.model_validate(raw), width, height)
    count = output_frame_count(timeline.duration_us, timeline.fps_num, timeline.fps_den)
    start = frame_boundary(item.timeline_start_us, count, timeline.fps_num, timeline.fps_den)
    end = frame_boundary(item.timeline_end_us, count, timeline.fps_num, timeline.fps_den) - 1
    return {'start_frame': start, 'end_frame': end,
            'designed_cue': DesignedCue(item, raw, width, height, timeline, rasters, heading)}


def presentation_rows(timeline,width,height,rasters,heading):
    from .caption_presentation import quantized_cues
    count=output_frame_count(timeline.duration_us,timeline.fps_num,timeline.fps_den)
    rows=[]
    rows_on_clock=quantized_cues(timeline,lambda us:frame_boundary(us,count,timeline.fps_num,timeline.fps_den),clock_name='output frame')
    for cue,start,end in rows_on_clock:
        raw=cue.base.style[KEY]
        design=CaptionDesign.model_validate(raw)
        geometry(cue.display,design,width,height,force_devanagari=cue.force_devanagari)
        rows.append({'start_frame':start,'end_frame':end-1,'designed_cue':DesignedCue(
            cue.base,raw,width,height,timeline,rasters,heading,display=cue.display,
            prefix_tokens=cue.prefix_tokens,force_devanagari=cue.force_devanagari)})
    return rows
