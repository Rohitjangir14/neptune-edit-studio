"""Lazy bounded caption rasters and exact first-match interval lookup."""
from collections import OrderedDict
from bisect import bisect_right
import heapq
import numpy as np

class SparseRaster:
    """Keep every nonzero channel, including hidden RGB, with exact restoration."""
    def __init__(self,frame):
        self.shape=frame.shape;self.dtype=frame.dtype
        occupied=np.any(frame!=0,axis=2)
        ys=np.flatnonzero(occupied.any(axis=1));xs=np.flatnonzero(occupied.any(axis=0))
        self.bounds=(int(xs.min()),int(ys.min()),int(xs.max())+1,int(ys.max())+1) if len(xs) else (0,0,0,0)
        x0,y0,x1,y1=self.bounds;self.pixels=frame[y0:y1,x0:x1].copy();self.nbytes=self.pixels.nbytes
    def copy(self):
        result=np.zeros(self.shape,self.dtype);x0,y0,x1,y1=self.bounds;result[y0:y1,x0:x1]=self.pixels;return result

class RasterStates:
    def __init__(self,limit=32*1024**2):self.limit=limit;self.bytes=0;self.cache=OrderedDict();self.serial=0
    def defer(self,fn,*args):
        self.serial+=1;return (self.serial,fn,args)
    def resolve(self,state):
        identity,fn,args=state
        if identity in self.cache:self.cache.move_to_end(identity);return self.cache[identity]
        image=fn(*args)
        if image.nbytes<=self.limit:
            while self.cache and self.bytes+image.nbytes>self.limit:
                _,old=self.cache.popitem(last=False);self.bytes-=old.nbytes
            self.cache[identity]=image;self.bytes+=image.nbytes
        return image

class IntervalIndex:
    def __init__(self,rows):
        events={};self.clocks=[];self.active=[];heap=[]
        for index,row in enumerate(rows):
            start,end=row['start_frame'],row['end_frame']
            if end<start:continue
            events.setdefault(start,[]).append((index,end,row));events.setdefault(end+1,[])
        for clock in sorted(events):
            for entry in events[clock]:heapq.heappush(heap,entry)
            while heap and heap[0][1]<clock:heapq.heappop(heap)
            self.clocks.append(clock);self.active.append(heap[0][2] if heap else None)
    def at(self,clock):
        index=bisect_right(self.clocks,clock)-1
        return self.active[index] if index>=0 else None
