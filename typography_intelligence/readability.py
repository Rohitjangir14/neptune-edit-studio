"""Moving-image readability checks. Metrics support, never replace, visual review."""
import numpy as np
from types import SimpleNamespace
from .rendering import render

# Video pixels do not establish a physical/CSS large-text exemption. This is
# a conservative diagnostic target, not a WCAG conformance calculation.
CONTRAST_RATIO = 4.5
GLYPH_FRACTION = .85


def contrast_report(ratios, legacy_ratios):
    return {'contrast_policy':'ordinary-text-4.5-v1',
            'required_contrast_ratio':CONTRAST_RATIO,
            'required_glyph_fraction':GLYPH_FRACTION,
            'worst_frame_glyph_fraction_contrast_4_5':round(min(ratios),4),
            'mean_glyph_fraction_contrast_4_5':round(float(np.mean(ratios)),4),
            # Preserve truthful historical diagnostics for existing consumers;
            # the 3:1 fields no longer decide admission.
            'worst_frame_glyph_fraction_contrast_3':round(min(legacy_ratios),4),
            'mean_glyph_fraction_contrast_3':round(float(np.mean(legacy_ratios)),4)}


def overlaps(a,b):
    return a.x<b.x+b.width and b.x<a.x+a.width and a.y<b.y+b.height and b.y<a.y+a.height

def judge(spec,start,end,frames,regions,safe):
    if spec.choreography or spec.graphics:
        return judge_composed(spec,start,end,frames,regions,safe)
    # Conservative swept layout: entrance opacity must not hide an unsafe path.
    dy=spec.motion.offset_y if spec.motion.kind=='slide' else 0.
    top=min(spec.box.y,spec.box.y+dy)
    bottom=max(spec.box.y+spec.box.height,spec.box.y+spec.box.height+dy)
    largest_size=max([spec.size]+[p.size for p in spec.paragraph_styles if p.size is not None])
    if spec.rule:top=min(top,spec.box.y-largest_size*.25-.002)
    box=SimpleNamespace(x=spec.box.x,y=top,width=spec.box.width,height=bottom-top)
    if box.x<safe.x-1e-9 or box.y<safe.y-1e-9 or box.x+box.width>safe.x+safe.width+1e-9 or box.y+box.height>safe.y+safe.height+1e-9:
        return {'pass':False,'reason':'outside configured messaging safe area'}
    if any(r.start_us<end and r.end_us>start and overlaps(box,r.box) for r in regions):
        return {'pass':False,'reason':'face / source text / protected subject region collision'}
    # Check the fully visible treatment against EVERY frame, including fades. A
    # vanishing entrance must not conceal a bad placement in the readability score.
    raw=spec.model_dump(mode='json');raw['motion']['kind']='still';raw['rule']=False;raw['scrim']=0;raw['purpose']='story';raw['lyric']=None;raw['word_cues']=[];masks={}
    ratios=[];legacy_ratios=[];motion=[];prior=None;count=0
    for timestamp,frame in frames:
        h,w=frame.shape[:2]
        if (w,h) not in masks:masks[(w,h)]=render(raw,w,h,end-start-1,end-start)
        settled_rgba=masks[(w,h)]
        settled=settled_rgba[...,3]>200
        # Render full-opacity glyphs at the actual local motion state. This shares
        # shaping/geometry with export, but deliberately does not credit a fade.
        moving_rgba=render(spec.model_dump(mode='json'),w,h,timestamp-start,end-start,
                           diagnostic_coverage=True)
        moving=moving_rgba[...,3]>200
        mask=settled|moving
        ys,xs=np.nonzero(mask)
        if len(xs) and (xs.min()<safe.x*w-1 or xs.max()>=(safe.x+safe.width)*w+1
                        or ys.min()<safe.y*h-1 or ys.max()>=(safe.y+safe.height)*h+1):
            return {'pass':False,'reason':'moving glyphs leave configured messaging safe area'}
        if not mask.any():return {'pass':False,'reason':'no legible glyph coverage'}
        rgb=frame[...,::-1].astype(float)/255
        linear=np.where(rgb<=.04045,rgb/12.92,((rgb+.055)/1.055)**2.4)
        lum=linear@np.array([.2126,.7152,.0722])
        # Evaluate each authored color separately so a bright heading cannot
        # hide low-contrast support of a different color. Nearest-palette grouping
        # avoids treating one resampling-roundoff pixel as a separate text style.
        fractions=[];legacy_fractions=[]
        for rgba,coverage in ((settled_rgba,settled),(moving_rgba,moving)):
            pixels=rgba[coverage,:3]
            background=lum[coverage]
            palette=np.unique(np.array([spec.color]+[p.color for p in spec.paragraph_styles if p.color is not None]),axis=0)
            groups=np.argmin(np.sum((pixels[:,None,:].astype(float)-palette[None,:,:])**2,axis=2),axis=1)
            for group in np.unique(groups):
                selected=groups==group
                color=pixels[selected].astype(float)/255
                color=np.where(color<=.04045,color/12.92,((color+.055)/1.055)**2.4)@np.array([.2126,.7152,.0722])
                contrast=(np.maximum(background[selected],color)+.05)/(np.minimum(background[selected],color)+.05)
                fractions.append(float(np.mean(contrast>=CONTRAST_RATIO)))
                legacy_fractions.append(float(np.mean(contrast>=3)))
        ratios.append(min(fractions,default=0.));legacy_ratios.append(min(legacy_fractions,default=0.))
        if prior is not None:motion.append(float(np.mean(np.abs(lum[mask]-prior[mask]))))
        prior=lum;count+=1
    if not count:return {'pass':False,'reason':'missing full-interval evidence'}
    worst=min(ratios)
    return {'pass':worst>=GLYPH_FRACTION,'reason':'full-interval contrast passed' if worst>=GLYPH_FRACTION else 'moving background loses text contrast (4.5:1 target)',
            'frames_checked':count,'geometry_checked':'settled plus actual moving glyphs; conservative swept box',**contrast_report(ratios,legacy_ratios),'peak_local_luma_change':max(motion,default=0),
            'limitation':'4.5:1 over 85% of covered glyph samples is a diagnostic gate, not certification or proof that every text pixel meets WCAG. Semantic collision regions are provider-reviewed, not tracked.'}


def judge_composed(spec,start,end,frames,regions,safe):
    from .choreography import bounds,graphic_image
    from .rendering import downsample
    raw=spec.model_dump(mode='json');settled={**raw,'choreography':[]}
    ratios=[];legacy_ratios=[];changes=[];prior=None;cache={}
    palette=np.unique(np.array([spec.color]+[p.color for p in spec.paragraph_styles if p.color is not None]),axis=0)
    def luminance(rgb):
        rgb=rgb.astype(float)/255
        return np.where(rgb<=.04045,rgb/12.92,((rgb+.055)/1.055)**2.4)@np.array([.2126,.7152,.0722])
    for stamp,frame in frames:
        h,w=frame.shape[:2];progress=(stamp-start)/max(1,end-start)
        if (w,h) not in cache:
            for x,y,right,bottom in bounds(spec,w*2,h*2):
                if x<safe.x-1e-9 or y<safe.y-1e-9 or right>safe.x+safe.width+1e-9 or bottom>safe.y+safe.height+1e-9:
                    return {'pass':False,'reason':'composed glyph / graphic sweep leaves messaging safe area'}
                box=SimpleNamespace(x=x,y=y,width=right-x,height=bottom-y)
                if any(r.start_us<end and r.end_us>start and overlaps(box,r.box) for r in regions):
                    return {'pass':False,'reason':'composed glyph / graphic collides with protected subject'}
            cache[(w,h)]=render(settled,w,h,0,end-start,diagnostic_coverage=True)
        support=downsample(graphic_image(spec,w*2,h*2,progress),w,h)
        alpha=support[...,3:4].astype(float)/255
        # Actual animated support opacity, not a pretend fully opaque card.
        background=luminance(support[...,:3]*alpha+frame[...,::-1]*(1-alpha))
        fractions=[];legacy_fractions=[]
        moving=render(raw,w,h,stamp-start,end-start,diagnostic_coverage=True)
        for rgba in (cache[(w,h)],moving):
            covered=rgba[...,3]>200;pixels=rgba[covered,:3]
            if not len(pixels):return {'pass':False,'reason':'no legible glyph coverage'}
            groups=np.argmin(np.sum((pixels[:,None,:].astype(float)-palette[None,:,:])**2,axis=2),axis=1)
            text=luminance(pixels);back=background[covered]
            contrast=(np.maximum(text,back)+.05)/(np.minimum(text,back)+.05)
            for group in np.unique(groups):
                fractions.append(float(np.mean(contrast[groups==group]>=CONTRAST_RATIO)))
                legacy_fractions.append(float(np.mean(contrast[groups==group]>=3)))
        ratios.append(min(fractions));legacy_ratios.append(min(legacy_fractions))
        luma=luminance(frame[...,::-1])
        if prior is not None:changes.append(float(np.mean(np.abs(luma-prior))))
        prior=luma
    if not ratios:return {'pass':False,'reason':'missing full-interval evidence'}
    return {'pass':min(ratios)>=GLYPH_FRACTION,'reason':'full-interval composed contrast passed' if min(ratios)>=GLYPH_FRACTION else 'moving background/support loses text contrast (4.5:1 target)',
            'frames_checked':len(ratios),**contrast_report(ratios,legacy_ratios),'peak_frame_luma_change':max(changes,default=0),
            'geometry_checked':'unclipped entry/hold/exit sweeps and all graphic bounds; settled plus moving full-opacity glyphs',
            'limitation':'Actual graphic opacity is included; 4.5:1 over 85% is a diagnostic gate, not certification or proof that every text pixel meets WCAG. Semantic regions are reviewed, not tracked.'}
