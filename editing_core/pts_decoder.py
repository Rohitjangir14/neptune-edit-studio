"""Exact indexed PTS lookup using keyframe seeks, with bounded decoder memory.

No average-FPS seek approximation. Output orientation follows OpenCV's display
rotation policy. The legacy reader remains an explicit fallback/reference.
"""
from fractions import Fraction
import av
import os
import cv2


def _source_matrix(frame,stream,override=None):
    if override is not None:return override
    if frame.format.is_rgb:return None
    # Frame metadata wins, including files whose colour matrix changes at a
    # frame boundary. Stream metadata is only a fallback for unspecified frames.
    tag=frame.colorspace
    if tag in (None,2):tag=stream.codec_context.colorspace
    if tag in (None,2):return 'ITU601'  # Established untagged legacy fallback.
    matrices={1:'ITU709',4:'FCC',5:'ITU601',6:'ITU601',7:'SMPTE240M',9:'BT2020'}
    if tag not in matrices:
        raise ValueError(f'Unsupported source colour matrix {tag}; use a correctly colour-managed source conversion')
    return matrices[tag]


class PTSDecoder:
    def __init__(self,path,stamps,*,source_colorspace=None):
        if source_colorspace not in (None,'BT2020'):
            raise ValueError('Unsupported explicit source decoder colorspace')
        self.source_colorspace=source_colorspace
        self.container=av.open(path)
        self.stream=self.container.streams.video[0]
        self.stream.thread_type='AUTO'
        self.stream.codec_context.thread_count=min(8,os.cpu_count() or 2)
        self.stamps=stamps
        # Packet index is normalized to the first PTS, not stream start_time.
        with av.open(path) as c:
            self.origin=min(Fraction(p.pts)*p.time_base for p in c.demux(video=0) if p.size and p.pts is not None)
        self.iterator=None;self.last_index=-1;self.last=None
        self.decoded=0;self.seeks=0

    def read(self,index):
        if index==self.last_index:return self.last.copy()
        target=self.stamps[index]+self.origin
        if self.iterator is None or index<self.last_index or index-self.last_index>12:
            self.container.seek(int(target/self.stream.time_base),stream=self.stream,backward=True,any_frame=False)
            self.iterator=self.container.decode(self.stream);self.seeks+=1
        for attempt in range(2):
            for frame in self.iterator:
                self.decoded+=1
                if frame.pts is None:raise RuntimeError('Decoded frame has no presentation timestamp')
                stamp=Fraction(frame.pts)*frame.time_base
                if stamp<target:continue
                if stamp>target:break
                # Matrix decoding is distinct from transfer/gamut/tone mapping.
                # Preserve the frame's range and the existing grading pipeline.
                colorspace=_source_matrix(frame,self.stream,self.source_colorspace)
                output=frame.reformat(format='bgr24',src_colorspace=colorspace,dst_colorspace=colorspace).to_ndarray()
                rotation=round(float(frame.rotation))%360
                if rotation==90:output=cv2.rotate(output,cv2.ROTATE_90_COUNTERCLOCKWISE)
                elif rotation==180:output=cv2.rotate(output,cv2.ROTATE_180)
                elif rotation==270:output=cv2.rotate(output,cv2.ROTATE_90_CLOCKWISE)
                elif rotation!=0:raise RuntimeError('Unsupported non-orthogonal display rotation')
                self.last_index=index;self.last=output
                return output.copy()
            # Some containers overshoot a keyframe seek. Verify and retry from
            # the beginning; never publish a nearby but incorrect frame.
            if attempt==0:
                self.container.seek(0,backward=True);self.iterator=self.container.decode(self.stream);self.seeks+=1
        raise RuntimeError(f'Cannot decode exact source PTS {target}')

    def close(self):self.container.close()
