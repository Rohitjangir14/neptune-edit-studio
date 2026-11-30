"""HarfBuzz shaping + FreeType glyph rasterization into the existing compositor.

No browser font fallback, no platform font paths, no second compositing system.
Text motion is layer-local, so canonical ripple/move operations remain authoritative.
"""
from functools import lru_cache
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageFilter
from fontTools.ttLib import TTFont
import freetype
import uharfbuzz as hb
from .contracts import Typography
from collections import OrderedDict
import threading
import json

_RASTER_CACHE=OrderedDict()
_RASTER_LOCK=threading.RLock()
_RASTER_BYTES=0
_RASTER_LIMIT=64*1024*1024

def render(raw,width,height,local_us,duration_us, *, diagnostic_coverage=False):
    """Reuse exact hold/still rasters with a bounded, non-aliasing RGBA cache."""
    global _RASTER_BYTES
    spec=raw if isinstance(raw,Typography) else Typography.model_validate(raw)
    if not (spec.choreography or spec.graphics):
        # Canonical layer transforms animate these immutable source glyphs.
        # Legacy rules and verified lyric cues still depend on the local clock.
        enter=min(spec.motion.enter_us,round(duration_us*.25));leave=min(spec.motion.exit_us,round(duration_us*.15))
        held=spec.motion.kind in ('fade','slide','weight_settle') and enter<=local_us<=duration_us-leave
        if (spec.motion.kind!='still' and not held) or spec.rule or spec.purpose=='lyric':
            return _render(raw,width,height,local_us,duration_us,diagnostic_coverage=diagnostic_coverage)
        phases=('static-still',)
    else:
        from .choreography import phase_at
        progress=min(1,max(0,local_us/max(1,duration_us)))
        phases=tuple(phase_at(p.phase,progress) for p in spec.choreography)
        phases+=tuple(phase_at(g.phase,progress) if g.phase else (1.,0.) for g in spec.graphics)
    key=(spec.model_dump_json(),width,height,phases,diagnostic_coverage)
    with _RASTER_LOCK:
        if key in _RASTER_CACHE:
            _RASTER_CACHE.move_to_end(key)
            return _RASTER_CACHE[key].copy()
    result=_render(raw,width,height,local_us,duration_us,diagnostic_coverage=diagnostic_coverage)
    from performance_pipeline.raster_states import SparseRaster
    stored=SparseRaster(result)
    if stored.nbytes<=_RASTER_LIMIT:
        with _RASTER_LOCK:
            old=_RASTER_CACHE.pop(key,None)
            if old is not None:_RASTER_BYTES-=old.nbytes
            while _RASTER_CACHE and (_RASTER_BYTES+stored.nbytes>_RASTER_LIMIT or len(_RASTER_CACHE)>=512):
                _,removed=_RASTER_CACHE.popitem(last=False);_RASTER_BYTES-=removed.nbytes
            _RASTER_CACHE[key]=stored;_RASTER_BYTES+=stored.nbytes
    return result

FONTS = {'inter':'Inter.ttf','playfair':'PlayfairDisplay.ttf','noto_devanagari':'NotoSansDevanagari.ttf'}
ROOT = Path(__file__).with_name('fonts')


@lru_cache(maxsize=8)
def font_data(name):
    path = ROOT/FONTS[name]
    font = TTFont(path)
    cmap = frozenset(font.getBestCmap())
    axes = [(a.axisTag,a.minValue,a.defaultValue,a.maxValue) for a in font['fvar'].axes] if 'fvar' in font else []
    return str(path),path.read_bytes(),cmap,axes


@lru_cache(maxsize=384)
def shape(text, name, size, weight, tracking):
    path,data,cmap,axes = font_data(name)
    if any(ord(c) not in cmap for c in text if not c.isspace() and c not in '\u200d\u200c'):
        raise ValueError('Requested text contains unavailable font glyphs; no silent fallback')
    face = freetype.Face(path)
    face.set_pixel_sizes(0,size)
    values = [max(lo,min(hi,weight)) if tag=='wght' else default for tag,lo,default,hi in axes]
    if axes:
        face.set_var_design_coords(values)
    font = hb.Font(hb.Face(data))
    hb.ot_font_set_funcs(font)
    font.scale = (size*64,size*64)
    if axes:
        font.set_variations({tag:v for (tag,_,_,_),v in zip(axes,values)})
    buffer = hb.Buffer()
    buffer.add_str(text)
    buffer.guess_segment_properties()
    hb.shape(font,buffer,{'kern':True,'liga':True})
    # Place entire shaped glyph clusters; Hindi combining marks are never revealed
    # as separate codepoints. Tracking is added only between different clusters.
    glyphs=[];pen=0.;last_cluster=None
    for info,pos in zip(buffer.glyph_infos,buffer.glyph_positions):
        if last_cluster is not None and info.cluster != last_cluster:
            pen += tracking*size
        face.load_glyph(info.codepoint,freetype.FT_LOAD_RENDER | freetype.FT_LOAD_TARGET_NORMAL)
        glyph=face.glyph;bitmap=glyph.bitmap
        if bitmap.width and bitmap.rows:
            data_array=np.asarray(bitmap.buffer,dtype=np.uint8).reshape(bitmap.rows,abs(bitmap.pitch))[:,:bitmap.width].copy()
            x=round(pen+pos.x_offset/64+glyph.bitmap_left)
            y=round(-pos.y_offset/64-glyph.bitmap_top)
            glyphs.append((x,y,data_array))
        pen += pos.x_advance/64
        last_cluster=info.cluster
    left=min([0]+[x for x,y,a in glyphs]);top=min([0]+[y for x,y,a in glyphs])
    right=max([round(pen)]+[x+a.shape[1] for x,y,a in glyphs]);bottom=max([0]+[y+a.shape[0] for x,y,a in glyphs])
    mask=Image.new('L',(max(1,right-left),max(1,bottom-top)))
    for x,y,array in glyphs:
        glyph=Image.fromarray(array);existing=mask.crop((x-left,y-top,x-left+glyph.width,y-top+glyph.height))
        # Straight coverage union, not addition/double premultiplication.
        merged=255-(255-np.asarray(existing,dtype=np.uint16))*(255-array.astype(np.uint16))//255
        mask.paste(Image.fromarray(merged.astype(np.uint8)),(x-left,y-top))
    return mask, max(1,round(pen)),top,bottom


def layout(spec, width, height, weight=None):
    size=max(8,round(spec.size*height));weight=round(spec.weight if weight is None else weight)
    tracking=round(spec.tracking,4);box=spec.box
    available=round(box.width*width);line_height=round(size*1.28)
    words=[];lines=[];current=[];used=0
    space=shape(' ',spec.font,size,weight,tracking)[1]
    for paragraph in spec.text.split('\n'):
        for word in paragraph.split():
            mask,advance,top,bottom=shape(word,spec.font,size,weight,tracking)
            if advance>available:
                raise ValueError('Text exceeds its box: shorten copy or choose a larger layout')
            if current and used+space+advance>available:
                lines.append((current,used));current=[];used=0
            if current:used+=space
            current.append((word,mask,used,advance,top,bottom));used+=advance
        lines.append((current,used));current=[];used=0
    if len(lines)*line_height>box.height*height:
        raise ValueError('Text height exceeds layout box')
    base_y=round(box.y*height)+size
    for line_index,(line,used) in enumerate(lines):
        offset=0 if spec.align=='left' else (available-used)//2 if spec.align=='center' else available-used
        for word,mask,x,advance,top,bottom in line:
            words.append((word,mask,round(box.x*width)+offset+x,base_y+line_index*line_height+top))
    return words,size


def hierarchy_layout(spec,width,height,weight_delta=0):
    """Flow styled paragraphs using the same shaping/layout and one local clock."""
    styles={s.paragraph:s for s in spec.paragraph_styles}
    cursor=spec.box.y
    words=[];colors=[];sizes=[]
    bottom=spec.box.y+spec.box.height
    for index,paragraph in enumerate(spec.text.split('\n')):
        override=styles.get(index)
        values=override.model_dump(exclude_none=True) if override else {}
        values.pop('paragraph',None)
        base=spec.model_dump();base.update(values)
        base.update(text=paragraph,paragraph_styles=[],choreography=[],graphics=[],lyric=None,word_cues=[])
        if cursor>=bottom:raise ValueError('Paragraph hierarchy exceeds its box')
        base['box']={**base['box'],'y':cursor,'height':bottom-cursor}
        part=Typography.model_validate(base)
        placed,size=layout(part,width,height,round((part.weight+weight_delta)/5)*5 if weight_delta else part.weight)
        if not placed:raise ValueError('Paragraph has no visible text')
        words.extend(placed);colors.extend([part.color]*len(placed));sizes.append(size)
        last_pixel=max(y+mask.height for _,mask,x,y in placed)
        if last_pixel>bottom*height+1:raise ValueError('Styled glyphs exceed their box')
        cursor=(last_pixel+round(size*.38))/height
    return words,max(sizes),colors


def _render(raw,width,height,local_us,duration_us, *, diagnostic_coverage=False):
    spec=Typography.model_validate(raw)
    scale=2
    w,h=width*scale,height*scale
    if spec.choreography or spec.graphics:
        from .choreography import image
        return downsample(image(spec,w,h,min(1,max(0,local_us/max(1,duration_us))),diagnostic_coverage),width,height)
    motion=spec.motion
    # Editing can shorten an existing layer. Preserve the canonical interval and
    # bound motion to it rather than rejecting a valid ripple/trim transaction.
    enter_us=min(motion.enter_us,round(duration_us*.25))
    exit_us=min(motion.exit_us,round(duration_us*.15))
    entering=1 if enter_us==0 else min(1,max(0,local_us/enter_us))
    eased=1-(1-entering)**3
    leaving=1 if exit_us==0 else min(1,max(0,(duration_us-local_us)/exit_us))
    weight=spec.weight
    if motion.kind=='weight_settle':weight=round((spec.weight-150*(1-eased))/5)*5
    if spec.paragraph_styles:
        words,size,word_colors=hierarchy_layout(spec,w,h,weight-spec.weight)
    else:
        words,size=layout(spec,w,h,weight)
        word_colors=None
    color_canvas=Image.new('RGB',(w,h),spec.color) if word_colors else None
    alpha=Image.new('L',(w,h));draw=ImageDraw.Draw(alpha)
    offset=round(motion.offset_y*h*(1-eased)) if motion.kind=='slide' else 0
    for index,(word,mask,x,y) in enumerate(words):
        visible=1.
        if diagnostic_coverage:
            visible=1.
        elif spec.purpose=='lyric':
            cue=spec.word_cues[index]
            visible=1. if cue.start_us<=local_us<cue.end_us else 0.
        elif motion.kind=='word_reveal':
            p=min(1,max(0,(local_us-index*min(motion.stagger_us,round(duration_us*.3/max(1,len(words)-1))))/max(1,enter_us)))
            visible=1-(1-p)**3
        elif motion.kind in ('fade','slide','weight_settle'):
            visible=eased
        visible*=leaving if not diagnostic_coverage and motion.kind!='still' and spec.purpose!='lyric' else 1
        if visible:
            alpha.paste(mask.point(lambda a:round(a*visible)),(x,y+offset))
            if color_canvas is not None:
                color_canvas.paste(word_colors[index],(x,y+offset,x+mask.width,y+offset+mask.height))
    if spec.rule and words and spec.purpose!='lyric' and not diagnostic_coverage:
        x=round(spec.box.x*w)
        if spec.align=='center':x+=round(spec.box.width*w/2-size*.75)
        elif spec.align=='right':x+=round(spec.box.width*w-size*1.5)
        y=round(spec.box.y*h)-round(size*.25)
        draw.line((x,y,x+round(size*1.5*eased),y),fill=round(180*leaving),width=max(1,round(h*.0015)))
    rgba=color_canvas.convert('RGBA') if color_canvas is not None else Image.new('RGBA',(w,h),(*spec.color,0));rgba.putalpha(alpha)
    if spec.scrim and not diagnostic_coverage:
        # Bounded local feathered support, never a full-screen black plate.
        bounds=alpha.getbbox()
        if bounds:
            scrim=Image.new('RGBA',(w,h),(0,0,0,0));mask=Image.new('L',(w,h));d=ImageDraw.Draw(mask)
            x0,y0,x1,y1=bounds;pad=round(size*.25)
            d.rounded_rectangle((max(0,x0-pad),max(0,y0-pad),min(w,x1+pad),min(h,y1+pad)),radius=pad,fill=round(255*spec.scrim))
            scrim.putalpha(mask.filter(ImageFilter.GaussianBlur(max(1,size*.2))))
            rgba=Image.alpha_composite(scrim,rgba)
    return downsample(rgba,width,height)


def downsample(rgba,width,height):
    """Avoid normalizing transparent pixels; keep Pillow's full resampling grid.

    Cropping the resize itself can change last-bit floating-point coefficients.
    Keep the full horizontal and vertical filter grids in separate passes;
    omit only rows/columns that are identically zero for that independent pass.
    """
    bounds=rgba.getchannel('A').getbbox()
    if bounds is None:return np.zeros((height,width,4),np.uint8)
    if bounds==(0,0,rgba.width,rgba.height):
        return _downsample_full(rgba,width,height)
    import math
    px=math.ceil(3*max(1,width/rgba.width))+2
    py=math.ceil(3*max(1,height/rgba.height))+2
    output_bounds=(max(0,math.floor(bounds[0]*width/rgba.width)-px),
                   max(0,math.floor(bounds[1]*height/rgba.height)-py),
                   min(width,math.ceil(bounds[2]*width/rgba.width)+px),
                   min(height,math.ceil(bounds[3]*height/rgba.height)+py))
    pixels=np.asarray(rgba.crop(bounds),dtype=np.float32)/255
    def resize(values):
        # Each horizontal row is independent: retain full source/destination
        # widths (and therefore Pillow's exact coefficients) on nonzero rows.
        rows=Image.new('F',(rgba.width,bounds[3]-bounds[1]),0.)
        rows.paste(Image.fromarray(values),(bounds[0],0))
        horizontal=rows.resize((width,rows.height),Image.Resampling.LANCZOS)
        left,top,right,bottom=output_bounds
        # Each vertical column is independent. Retain the full source/output
        # heights and paste at the original Y; never resize a shifted crop.
        columns=Image.new('F',(right-left,rgba.height),0.)
        columns.paste(horizontal.crop((left,0,right,horizontal.height)),(0,bounds[1]))
        return np.asarray(columns.resize((right-left,height),Image.Resampling.LANCZOS).crop((0,top,right-left,bottom)))
    coverage=resize(pixels[...,3]);channels=[]
    for c in range(3):
        associated=resize(pixels[...,c]*pixels[...,3])
        channels.append(np.divide(associated,coverage,out=np.zeros_like(associated),where=coverage>1e-6))
    output=np.zeros((height,width,4),np.uint8)
    left,top,right,bottom=output_bounds
    output[top:bottom,left:right]=np.round(np.clip(np.dstack([*channels,coverage]),0,1)*255).astype(np.uint8)
    return output


def _downsample_full(rgba,width,height):
    # Resample associated color in float, unpremultiply before clipping alpha.
    # Pillow's 8-bit RGBA Lanczos can whiten cream glyph edges when coverage overshoots.
    pixels=np.asarray(rgba,dtype=np.float32)/255
    coverage=np.asarray(Image.fromarray(pixels[...,3]).resize((width,height),Image.Resampling.LANCZOS))
    channels=[]
    for c in range(3):
        associated=np.asarray(Image.fromarray(pixels[...,c]*pixels[...,3]).resize((width,height),Image.Resampling.LANCZOS))
        channels.append(np.divide(associated,coverage,out=np.zeros_like(associated),where=coverage>1e-6))
    return np.round(np.clip(np.dstack([*channels,coverage]),0,1)*255).astype(np.uint8)
