"""Editable SDR look development. No LUT assets, implicit beauty or spatial synthesis."""
import math
from typing import Literal
from pydantic import BaseModel,ConfigDict,Field,model_validator
class LookStrict(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
class ToneCurve(LookStrict):
    knots:list[tuple[float,float]]=Field(default_factory=lambda:[(0,0),(.25,.25),(.5,.5),(.75,.75),(1,1)],min_length=3,max_length=9)
    @model_validator(mode='after')
    def monotonic(self):
        if self.knots[0]!=(0,0) or self.knots[-1]!=(1,1):raise ValueError('Tone curve must preserve black and white endpoints')
        for x,y in self.knots:
            if not math.isfinite(x+y) or not 0<=x<=1 or not 0<=y<=1:raise ValueError('Invalid tone knot')
        for (x,y),(xx,yy) in zip(self.knots,self.knots[1:]):
            if xx-x<.03 or yy-y<.005 or not .08<=(yy-y)/(xx-x)<=5:raise ValueError('Tone curve must be ordered, monotonic and bounded')
        return self
class TonalZone(LookStrict):
    a:float=Field(default=0,ge=-.035,le=.035)
    b:float=Field(default=0,ge=-.035,le=.035)
    chroma:float=Field(default=0,ge=-.35,le=.35)
    density:float=Field(default=0,ge=-.035,le=.035)
class HueRelation(LookStrict):
    source_purpose: Literal['manual','foliage','sky','skin','product'] = 'manual'
    target_hue: float | None = Field(default=None,ge=0,lt=360)
    center:float=Field(ge=0,lt=360)
    width:float=Field(default=45,ge=10,le=100)
    shift:float=Field(default=0,ge=-35,le=35)
    chroma:float=Field(default=0,ge=-.5,le=.5)
    lightness:float=Field(default=0,ge=-.045,le=.045)
    chroma_floor:float=Field(default=.02,ge=.01,le=.08)
    rationale:str=Field(min_length=15,max_length=1500)
class LookDevelopment(LookStrict):
    version:str=Field(default='sdr-look-development-1',pattern='^sdr-look-development-1$')
    amount:float=Field(default=1,ge=0,le=1)
    curve:ToneCurve=Field(default_factory=ToneCurve)
    shadows:TonalZone=Field(default_factory=TonalZone)
    midtones:TonalZone=Field(default_factory=TonalZone)
    highlights:TonalZone=Field(default_factory=TonalZone)
    hue_relations:list[HueRelation]=Field(default_factory=list,max_length=12)
    rationale:str=Field(default='',max_length=3000)
