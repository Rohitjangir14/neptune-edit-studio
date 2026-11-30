"""Shared bounded layout/ink/support adaptation, never a renderer or writer."""
import copy
from .contracts import Typography,Box
from .readability import judge

def reviewed_layout(spec,start,end,frames,regions,*,adapt=True,sample_frames=None):
    """Bounded placement/support search; exact words, fonts and intervals are retained."""
    from itertools import islice
    safe=Box(x=.06,y=.07,width=.88,height=.80)
    if callable(frames):fresh=frames
    else:
        if iter(frames) is frames:raise ValueError('Native adaptation requires a repeatable frame supplier')
        fresh=lambda:iter(frames)
    report=judge(spec,start,end,fresh(),regions,safe)
    if report['pass'] or not adapt:return spec,report,{'changed':False}
    first=next(iter(fresh()),None)
    if first is None:return spec,report,{'changed':False}
    from typography_intelligence.choreography import bounds
    width,height=first[1].shape[1],first[1].shape[0];del first
    raw=spec.model_dump(mode='json');coarse=list(sample_frames()) if sample_frames is not None else list(islice(fresh(),3))
    def local_clock(value):
        if value.motion.kind in ('fade','slide') and not value.rule and not value.scrim:
            adapted=value.model_dump(mode='json');duration=end-start
            enter=min(value.motion.enter_us,round(duration*.25))/duration;leave=min(value.motion.exit_us,round(duration*.15))/duration
            adapted['motion']={'kind':'still'};adapted['choreography']=[{'paragraph':i,'phase':{'begin':0,'arrive':enter,'depart':1-leave,'finish':1,'easing':'LINEAR'},'from_y_em':value.motion.offset_y/value.size if value.motion.kind=='slide' else 0} for i in range(len(value.text.split('\n')))]
            return Typography.model_validate(adapted)
        return value
    def fit_horizontal_support(value):
        changed=value.model_dump(mode='json');sweeps=bounds(value,width*2,height*2);glyphs=sweeps[:len(value.text.split('\n'))]
        if not glyphs:return value
        for graphic in changed['graphics']:
            if graphic['kind']!='panel':continue
            box=graphic['box'];left=min(box['x'],min(r[0] for r in glyphs)-.010);right=max(box['x']+box['width'],max(r[2] for r in glyphs)+.010)
            top=min(box['y'],min(r[1] for r in glyphs)-.010);bottom=max(box['y']+box['height'],max(r[3] for r in glyphs)+.010)
            if (right-left)*(bottom-top)>.2:return None
            graphic['box']={'x':left,'y':top,'width':right-left,'height':bottom-top}
        rectangles=glyphs+[(g['box']['x'],g['box']['y'],g['box']['x']+g['box']['width'],g['box']['y']+g['box']['height']) for g in changed['graphics']]
        left=min(r[0] for r in rectangles);right=max(r[2] for r in rectangles);delta=max(0,safe.x-left+1/width) if left<safe.x else 0
        if right+delta>safe.x+safe.width:delta=safe.x+safe.width-right-1/width
        if left+delta<safe.x:return None
        changed['box']['x']+=delta
        for graphic in changed['graphics']:graphic['box']['x']+=delta
        try:return Typography.model_validate(changed)
        except ValueError:return None
    candidates=[]
    for y in dict.fromkeys([spec.box.y,.14,.42,max(.1,.83-spec.box.height),.70,.72,.74]):
        changed=copy.deepcopy(raw);dy=y-spec.box.y;changed['box']['y']=y
        # An unused layout-box tail may be clipped to the canvas. Glyph size,
        # wrapping width and spacing stay exact; native layout still rejects
        # text that cannot fit, and the full swept geometry must pass below.
        changed['box']['height']=min(changed['box']['height'],1-y)
        for graphic in changed['graphics']:graphic['box']['y']+=dy
        try:
            value=Typography.model_validate(changed);candidates.append(value);adjusted=fit_horizontal_support(value)
            if adjusted is not None and adjusted!=value:candidates.append(adjusted)
        except ValueError:continue
    for value in candidates:
        choices=[value]
        # Try neutral contrast ink before adding a surface. Authored accent
        # colours/rules are preserved; mixed chromatic text is not recoloured.
        colours=[value.color]+[p.color for p in value.paragraph_styles if p.color is not None]
        if not any(g.kind=='panel' for g in value.graphics) and all(max(c)-min(c)<24 for c in colours):
            light=all(sum(c)/3>180 for c in colours);dark=all(sum(c)/3<90 for c in colours)
            if light or dark:
                alternate=value.model_dump(mode='json');alternate['color']=[24,25,23] if light else [247,246,238]
                for paragraph in alternate['paragraph_styles']:
                    if paragraph['color'] is not None:paragraph['color']=[55,56,52] if light else [232,231,224]
                try:choices.append(local_clock(Typography.model_validate(alternate)))
                except ValueError:pass
        if not any(g.kind=='panel' for g in value.graphics):
            support_value=value
            if value.motion.kind in ('fade','slide') and not value.rule and not value.scrim:
                try:support_value=local_clock(value)
                except ValueError:support_value=None
            elif value.motion.kind!='still' or value.rule or value.scrim:support_value=None
            rectangles=bounds(support_value,width*2,height*2) if support_value is not None else []
            if rectangles:
                x=min(r[0] for r in rectangles)-.012;y=min(r[1] for r in rectangles)-.010;right=max(r[2] for r in rectangles)+.012;bottom=max(r[3] for r in rectangles)+.010
                if x>=safe.x and y>=safe.y and right<=safe.x+safe.width and bottom<=safe.y+safe.height and (right-x)*(bottom-y)<=.2:
                    supported=support_value.model_dump(mode='json');supported['graphics'].append({'kind':'panel','box':{'x':x,'y':y,'width':right-x,'height':bottom-y},'color':[22,23,22],'opacity':1,'radius':.006})
                    # Put the neutral support behind the existing accent rule.
                    supported['graphics']=supported['graphics'][-1:]+supported['graphics'][:-1]
                    try:choices.append(Typography.model_validate(supported))
                    except ValueError:pass
        for choice in choices:
            quick=judge(choice,start,end,coarse,regions,safe)
            if not quick['pass']:continue
            full=judge(choice,start,end,fresh(),regions,safe)
            if full['pass']:return choice,full,{'changed':choice!=spec,'old_box':spec.box.model_dump(),'new_box':choice.box.model_dump(),'support_added':len(choice.graphics)>len(spec.graphics),'support_resized':[(g.box.model_dump()) for g in choice.graphics if g.kind=='panel']!=[(g.box.model_dump()) for g in spec.graphics if g.kind=='panel'],'ink_changed':choice.color!=spec.color or [p.color for p in choice.paragraph_styles]!=[p.color for p in spec.paragraph_styles],'motion_clock_adapted_for_local_support':choice.motion.kind!=spec.motion.kind,'scope':'One stable reviewed layout for the whole interval. Neutral contrast ink may adapt before support; authored accent graphics, exact copy and font size stay preserved. Existing panels may extend over glyph sweeps within the20% surface cap and protected-region gates. No automatic subject tracking.'}
    return spec,report,{'changed':False,'refused':'No bounded safe/readable alternative found'}

