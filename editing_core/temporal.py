"""Smooth temporal emphasis compiled into existing rational-speed clip segments.

No second source clock. Source coverage and output duration stay exact.
"""
import math
from fractions import Fraction
from pydantic import BaseModel,ConfigDict,Field

class TemporalEmphasis(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    focus:float=Field(default=.5,ge=.2,le=.8)
    amount:float=Field(default=.25,gt=0,le=.4)
    width:float=Field(default=.22,ge=.15,le=.35)


def retime_segments(item,fps_num,fps_den,action):
    from .models import TimelineItem,Provenance
    profile=TemporalEmphasis.model_validate(action.parameters)
    duration=item.timeline_end_us-item.timeline_start_us
    source_duration=item.source_out_us-item.source_in_us
    count=min(64,max(8,round(duration/1e6*fps_num/fps_den/3)))
    def integral(t):
        f=profile.focus;w=profile.width
        return w*math.sqrt(math.pi)/2*(math.erf((t-f)/w)-math.erf(-f/w))
    total=1-profile.amount*integral(1)
    def curve(t):return (t-profile.amount*integral(t))/total
    output=[round(duration*i/count) for i in range(count+1)]
    source=[round(source_duration*curve(i/count)) for i in range(count+1)]
    pieces=[]
    for i in range(count):
        dt=output[i+1]-output[i];ds=source[i+1]-source[i]
        if min(dt,ds)<=0:raise ValueError('Clip is too short for temporal emphasis')
        ratio=Fraction(ds,dt)
        data=item.model_dump();data.update(item_id=f'{item.item_id}_retime_{action.action_id[-6:]}_{i}',
            timeline_start_us=item.timeline_start_us+output[i],timeline_end_us=item.timeline_start_us+output[i+1],
            source_in_us=item.source_in_us+source[i],source_out_us=item.source_in_us+source[i+1],
            speed_num=ratio.numerator,speed_den=ratio.denominator,
            properties={**item.properties,'retime_group':action.action_id,'retime_profile':profile.model_dump()},
            provenance=Provenance(origin=action.origin.value,reason=action.reason,evidence=action.evidence,confidence=action.confidence).model_dump())
        pieces.append(TimelineItem.model_validate(data))
    return pieces
