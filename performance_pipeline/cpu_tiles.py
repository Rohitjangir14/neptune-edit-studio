"""Bounded row execution for explicitly point-local reference operations."""
import atexit,os
from concurrent.futures import ThreadPoolExecutor
import numpy as np

_POOL=ThreadPoolExecutor(max_workers=min(4,max(1,(os.cpu_count() or 2)//2)),thread_name_prefix='neptune-point')
atexit.register(_POOL.shutdown)

def point_rows(frame,operation):
    if frame.shape[0]<128 or frame.shape[0]*frame.shape[1]<65536:return operation(frame)
    result=np.empty_like(frame)
    def row(y):result[y:y+64]=operation(frame[y:y+64])
    list(_POOL.map(row,range(0,frame.shape[0],64)))
    return result
