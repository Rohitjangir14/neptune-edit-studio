"""Lossless horizontal predictor with a fast portable compressed frame format."""
import struct,zlib
import numpy as np
try:
    from compression import zstd
except ImportError:
    zstd=None

MAGIC=b'NFC1'
OVERLAY_MAGIC=b'NFO1'

def encode_overlay(base,frame,base_key):
    """Exact changed rectangle over a separately cached canonical picture."""
    import cv2
    if base.shape!=frame.shape or base.dtype!=np.uint8 or frame.dtype!=np.uint8:
        raise ValueError('Overlay cache requires matching uint8 pictures')
    unchanged=cv2.inRange(cv2.absdiff(base,frame),(0,0,0),(0,0,0))
    x,y,w,h=cv2.boundingRect(cv2.bitwise_not(unchanged))
    if w*h>frame.shape[0]*frame.shape[1]//2:return encode(frame)
    if len(base_key)!=64 or any(c not in '0123456789abcdef' for c in base_key):
        raise ValueError('Invalid cached picture identity')
    return OVERLAY_MAGIC+base_key.encode('ascii')+struct.pack('<IIII',x,y,w,h)+(encode(frame[y:y+h,x:x+w]) if w*h else b'')

def decode_overlay(data,base,shape):
    if len(data)<84 or data[:4]!=OVERLAY_MAGIC or base.shape!=shape:
        raise ValueError('Invalid overlay cache header')
    x,y,w,h=struct.unpack('<IIII',data[68:84])
    if x+w>shape[1] or y+h>shape[0] or bool(w)!=bool(h):raise ValueError('Invalid cached overlay bounds')
    result=base.copy()
    if w*h:result[y:y+h,x:x+w]=decode(data[84:],(h,w,3))
    elif len(data)!=84:raise ValueError('Invalid empty cached overlay')
    return result

def encode(frame):
    if frame.dtype!=np.uint8 or frame.ndim!=3 or frame.shape[2]!=3:
        raise ValueError('Frame cache requires uint8 BGR')
    delta=frame.copy()
    delta[:,1:]=frame[:,1:]-frame[:,:-1]
    raw=delta.tobytes()
    codec=b'Z' if zstd is not None else b'D'
    packed=zstd.compress(raw,1) if zstd is not None else zlib.compress(raw,1)
    return MAGIC+codec+struct.pack('<III',*frame.shape)+packed

def decode(data,shape):
    if data[:4]!=MAGIC:
        # Read earlier PNG artifacts without changing their pixel values.
        import cv2
        result=cv2.imdecode(np.frombuffer(data,np.uint8),cv2.IMREAD_COLOR)
        if result is None or result.shape!=shape:raise ValueError('Invalid cached frame')
        return result
    if len(data)<17 or struct.unpack('<III',data[5:17])!=shape:
        raise ValueError('Invalid cached frame dimensions')
    expected=int(np.prod(shape));codec=data[4:5]
    if codec==b'Z' and zstd is not None:decompressor=zstd.ZstdDecompressor()
    elif codec==b'D':decompressor=zlib.decompressobj()
    else:raise ValueError('Unavailable cached frame codec')
    raw=decompressor.decompress(data[17:],max_length=expected+1)
    if len(raw)!=expected or not decompressor.eof or decompressor.unused_data:
        raise ValueError('Invalid cached frame payload')
    delta=np.frombuffer(raw,np.uint8).reshape(shape)
    return np.cumsum(delta,axis=1,dtype=np.uint8)
