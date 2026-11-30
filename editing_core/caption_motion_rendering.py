"""New optional animations over existing shaped masks and CPU transform math."""
import numpy as np
from PIL import Image,ImageDraw,ImageFilter
from .composition import CompositionRenderer,Transform2D
from .caption_motion import state
from typography_intelligence.rendering import downsample
from typography_intelligence.choreography import _alpha_over_sparse

def parts(item,raw,width,height,now,*,display=None,prefix_tokens=0,force_devanagari=False,diagnostic=False):
    from .caption_design import CaptionDesign,geometry,accent_color
    design=CaptionDesign.model_validate(raw);motion=design.motion
    if motion is None:raise ValueError('A caption motion snapshot is required')
    spec,placed,bounds,_=geometry(display if display is not None else item,design,width,height,force_devanagari=force_devanagari)
    active,visible,factor,opacity,slide=state(item,motion,now);w,h=width*2,height*2
    ink=Image.new('RGBA',(w,h));support=Image.new('RGBA',(w,h));draw=ImageDraw.Draw(support)
    if motion.support=='panel':draw.rounded_rectangle(tuple(round(v*2) for v in bounds),radius=max(3,round(design.size*h*.25)),fill=(*design.brand.background,245))
    count=len(item.text.split());accent=accent_color(design);compositor=None
    for i,(_,mask,x,y) in enumerate(placed):
        token=i-prefix_tokens;spoken=0<=token<count;is_active=spoken and token==active
        shown=not spoken or token<visible
        if motion.kind=='word_spotlight' and spoken:shown=is_active
        if not shown and not diagnostic:continue
        color=design.brand.foreground
        if is_active and motion.kind=='active_colour':color=accent
        if is_active and motion.kind=='active_box' and not motion.reduced_motion:
            pad=max(2,round(spec.size*h*.12));draw.rounded_rectangle((x-pad,y-pad,x+mask.width+pad,y+mask.height+pad),radius=max(2,pad),fill=(*accent,255))
            from .caption_design import luminance
            level=float(luminance(np.array(accent)));color=(0,0,0) if (level+.05)/.05>=1.05/(level+.05) else (255,255,255)
        word=Image.new('RGBA',mask.size,(*color,0));word.putalpha(mask)
        moving=is_active and motion.kind in ('active_pop','cumulative_pop') and factor!=1 and not motion.reduced_motion
        backing=None
        if motion.support=='outline' and not (is_active and motion.kind=='active_box' and not motion.reduced_motion):
            radius=max(2,round(spec.size*h*.08));stroke=Image.new('L',(mask.width+2*radius,mask.height+2*radius));stroke.paste(mask,(radius,radius));stroke=stroke.filter(ImageFilter.MaxFilter(radius*2+1))
            patch=Image.new('RGBA',stroke.size,(*design.brand.background,0));patch.putalpha(stroke.point(lambda value:round(value*245/255)));backing=Image.new('RGBA',(w,h));backing.alpha_composite(patch,dest=(x-radius,y-radius))
        if moving:
            full=Image.new('RGBA',(w,h));full.alpha_composite(word,dest=(x,y));cx=(x+mask.width/2)/w;cy=(y+mask.height/2)/h
            if compositor is None:compositor=CompositionRenderer(w,h)
            transformed=compositor._transform(np.array(full),Transform2D(anchor_x=cx,anchor_y=cy,position_x=2*(cx-.5),position_y=2*(cy-.5),scale_x=factor,scale_y=factor))
            ink=_alpha_over_sparse(ink,Image.fromarray(transformed))
            if backing is not None:backing=Image.fromarray(compositor._transform(np.array(backing),Transform2D(anchor_x=cx,anchor_y=cy,position_x=2*(cx-.5),position_y=2*(cy-.5),scale_x=factor,scale_y=factor)))
        else:ink.alpha_composite(word,dest=(x,y))
        if backing is not None:support=_alpha_over_sparse(support,backing)
    if slide:
        shifted=Image.new('RGBA',(w,h));shifted.alpha_composite(ink,dest=(0,round(slide*design.size*h*.4)));ink=shifted
        if motion.support=='outline':
            shifted=Image.new('RGBA',(w,h));shifted.alpha_composite(support,dest=(0,round(slide*design.size*h*.4)));support=shifted
    if not diagnostic and opacity<1:ink.putalpha(ink.getchannel('A').point(lambda value:round(value*opacity)))
    return downsample(ink,width,height),downsample(support,width,height)

def raster(item,raw,width,height,now,heading=None,display=None,prefix_tokens=0,force_devanagari=False):
    from .composition import alpha_over
    ink,support=parts(item,raw,width,height,now,display=display,prefix_tokens=prefix_tokens,force_devanagari=force_devanagari)
    result=alpha_over(support,ink)
    if heading is not None:result=alpha_over(result,np.array(heading))
    return result[..., [2,1,0,3]].copy()
