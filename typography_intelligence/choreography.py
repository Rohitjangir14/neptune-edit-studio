"""Paragraph assembly for the existing typography rasterizer, not a compositor.

Geometry returns straight RGBA to rendering.render and the canonical compositor.
All phases use the canonical layer's local interval and the core easing function.
"""
import numpy as np
from PIL import Image, ImageDraw, ImageChops
from editing_core.composition import easing_value, Interpolation


def phase_at(phase, progress):
    def ramp(a,b):
        if a==b:return float(progress>=b)
        return easing_value((progress-a)/(b-a),Interpolation(phase.easing))
    return ramp(phase.begin,phase.arrive), ramp(phase.depart,phase.finish)


def _alpha_over_sparse(background,foreground):
    """Pillow's same integer alpha arithmetic on the contributing rectangle."""
    bounds=foreground.getchannel('A').getbbox()
    if bounds:
        background.alpha_composite(foreground,dest=bounds[:2],source=bounds)
    return background


def graphic_image(spec,w,h,progress):
    out=Image.new('RGBA',(w,h))
    for graphic in spec.graphics:
        entry,leave=phase_at(graphic.phase,progress) if graphic.phase else (1.,0.)
        b=graphic.box;left,top=round(b.x*w),round(b.y*h)
        right,bottom=round((b.x+b.width)*w),round((b.y+b.height)*h)
        if graphic.kind=='rule':right=left+round((right-left)*entry*(1-leave));alpha=graphic.opacity
        else:alpha=graphic.opacity*entry*(1-leave)
        if right<=left or bottom<=top or alpha<=0:continue
        part=Image.new('RGBA',(w,h));draw=ImageDraw.Draw(part)
        draw.rounded_rectangle((left,top,right-1,bottom-1),radius=min(round(graphic.radius*h),(right-left)//2,(bottom-top)//2),fill=(*graphic.color,round(alpha*255)))
        out=_alpha_over_sparse(out,part)
    return out


def paragraph_geometry(spec,w,h):
    from .rendering import hierarchy_layout
    words,_,colors=hierarchy_layout(spec,w,h)
    groups=[];cursor=0;styles={s.paragraph:s for s in spec.paragraph_styles}
    for i,paragraph in enumerate(spec.text.split('\n')):
        count=len(paragraph.split());subset=words[cursor:cursor+count]
        left=min(x for _,m,x,y in subset);top=min(y for _,m,x,y in subset)
        right=max(x+m.width for _,m,x,y in subset);bottom=max(y+m.height for _,m,x,y in subset)
        mask=Image.new('L',(right-left,bottom-top))
        for _,m,x,y in subset:mask.paste(m,(x-left,y-top))
        style=styles.get(i);size=(style.size if style and style.size is not None else spec.size)*h
        groups.append((mask,left,top,colors[cursor],size))
        cursor+=count
    return groups


def image(spec,w,h,progress,diagnostic=False):
    out=Image.new('RGBA',(w,h)) if diagnostic else graphic_image(spec,w,h,progress)
    motions={p.paragraph:p for p in spec.choreography}
    for i,(mask,x,y,color,size) in enumerate(paragraph_geometry(spec,w,h)):
        motion=motions.get(i);entry,leave=phase_at(motion.phase,progress) if motion else (1.,0.)
        visible=1. if diagnostic else entry*(1-leave)
        if visible<=0:continue
        if motion:
            factor=1+(motion.from_scale-1)*(1-entry)+(motion.exit_scale-1)*leave
            width,height=max(1,round(mask.width*factor)),max(1,round(mask.height*factor))
            dx=size*(motion.from_x_em*(1-entry)+motion.exit_x_em*leave)
            dy=size*(motion.from_y_em*(1-entry)+motion.exit_y_em*leave)
            px=round(x+(mask.width-width)/2+dx);py=round(y+(mask.height-height)/2+dy)
            mask=mask.resize((width,height),Image.Resampling.LANCZOS)
        else:px,py=x,y
        alpha=Image.new('L',(w,h));alpha.paste(mask.point(lambda a:round(a*visible)),(px,py))
        if motion and motion.reveal!='none' and not diagnostic:
            # A paragraph reveal is a local glyph window, never a footage mask.
            clip=Image.new('L',(w,h));d=ImageDraw.Draw(clip)
            if motion.reveal=='left':
                edge=x+round((mask.width)*entry*(1-leave))
                if edge>x:d.rectangle((x,0,edge-1,h),fill=255)
            else:
                # Rising letters emerge through their settled paragraph window.
                d.rectangle((0,y,w,y+round(mask.height)-1),fill=255)
            alpha=ImageChops.multiply(alpha,clip)
        visible_bounds=alpha.getbbox()
        if visible_bounds:
            left,top,right,bottom=visible_bounds
            part=Image.new('RGBA',(right-left,bottom-top),(*color,0))
            part.putalpha(alpha.crop(visible_bounds))
            out.alpha_composite(part,dest=(left,top))
    return out


def bounds(spec,w,h):
    """Conservative unclipped glyph sweeps, including entry and exit states."""
    motions={p.paragraph:p for p in spec.choreography};out=[]
    for i,(mask,x,y,color,size) in enumerate(paragraph_geometry(spec,w,h)):
        motion=motions.get(i);xs=[];ys=[];rights=[];bottoms=[]
        states=[(0,0,1)]
        if motion:states.extend([(motion.from_x_em,motion.from_y_em,motion.from_scale),(motion.exit_x_em,motion.exit_y_em,motion.exit_scale)])
        for dx,dy,factor in states:
            left=x+size*dx+(mask.width-mask.width*factor)/2;top=y+size*dy+(mask.height-mask.height*factor)/2
            xs.append(left/w);ys.append(top/h);rights.append((left+mask.width*factor)/w);bottoms.append((top+mask.height*factor)/h)
        out.append((min(xs),min(ys),max(rights),max(bottoms)))
    out.extend((g.box.x,g.box.y,g.box.x+g.box.width,g.box.y+g.box.height) for g in spec.graphics)
    return out
