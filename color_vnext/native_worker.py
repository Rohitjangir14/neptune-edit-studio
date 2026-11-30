"""Native color child. No project writer, network provider, or output compositor."""
from __future__ import annotations
import faulthandler,json,sys
from pathlib import Path

def main():
    faulthandler.enable()
    root=Path(sys.argv[1]).resolve()
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    import numpy as np
    from multiprocessing.shared_memory import SharedMemory
    from sequence_color.contracts import Grade
    from color_vnext.executor import _InProcessExecutor
    executor=_InProcessExecutor(enabled=sys.argv[2]=='1')
    try:
        for line in sys.stdin:
            request_id=None
            shared=None;frame=None;masks=[];result=None;output=None
            try:
                if len(line)>262144:raise ValueError('Native request exceeds limit')
                payload=json.loads(line);request_id=payload['request_id']
                count=payload['mask_count']
                if not isinstance(count,int) or not 0<=count<=4:raise ValueError('Invalid native mask count')
                spec=payload['shared'];shape=tuple(spec['shape'])
                if len(shape)!=3 or shape[2]!=3 or any(not isinstance(n,int) or n<=0 for n in shape) or shape[0]*shape[1]>20_000_000:raise ValueError('Invalid shared frame shape')
                try:shared=SharedMemory(name=spec['name'],track=False)
                except TypeError:shared=SharedMemory(name=spec['name'])
                size=int(np.prod(shape));descriptors=spec['masks']
                if len(descriptors)!=count or shared.size>512*1024**2:raise ValueError('Invalid shared payload budget')
                frame=np.ndarray(shape,np.uint8,buffer=shared.buf,offset=0)
                offset=size*2
                for desc in descriptors:
                    dtype=np.dtype(desc['dtype'])
                    if dtype not in (np.dtype('float32'),np.dtype('float64')) or desc['offset']!=offset:raise ValueError('Invalid shared alpha layout')
                    masks.append(np.ndarray(shape[:2],dtype,buffer=shared.buf,offset=offset));offset+=shape[0]*shape[1]*dtype.itemsize
                if offset>shared.size:raise ValueError('Shared payload exceeds allocation')
                if frame.dtype!=np.uint8 or frame.ndim!=3 or frame.shape[2]!=3 or frame.shape[0]*frame.shape[1]>20_000_000:raise ValueError('Invalid native frame')
                result=executor.process(frame,Grade.model_validate(payload['grade']),masks)
                output=np.ndarray(shape,np.uint8,buffer=shared.buf,offset=size);output[:]=result
                receipt={'request_id':request_id,'ok':True,'status':executor.status()}
            except Exception as exc:
                receipt={'request_id':request_id,'ok':False,'error_type':type(exc).__name__,'error':f'{type(exc).__name__}: {exc}'}
            finally:
                frame=None;masks=[];result=None;output=None
                if shared is not None:shared.close()
            print(json.dumps(receipt,allow_nan=False,separators=(',',':')),flush=True)
    finally:executor.close()

if __name__=='__main__':main()
