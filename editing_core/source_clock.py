"""Presentation timestamps for source lookup; decoding/composition stays unchanged."""
from bisect import bisect_right
from fractions import Fraction
from functools import lru_cache
import os
import av


@lru_cache(maxsize=64)
def _index(path, size, mtime_ns):
    with av.open(path) as container:
        if not container.streams.video:
            raise ValueError("No video stream")
        stream = container.streams.video[0]
        stamps = []
        for packet in container.demux(stream):
            if packet.size:
                if packet.pts is None:
                    raise ValueError("Source has missing presentation timestamps; normalize before import")
                stamps.append(Fraction(packet.pts) * packet.time_base)
        stamps.sort()
        if not stamps or len(set(stamps)) != len(stamps) or (stream.frames and len(stamps) != stream.frames):
            raise ValueError("Source frame/packet timestamp mapping is ambiguous; normalize before import")
        origin = stamps[0]
        return tuple(stamp - origin for stamp in stamps)


def presentation_index(path):
    stat = os.stat(path)
    return _index(os.path.abspath(path), stat.st_size, stat.st_mtime_ns)


def frame_at(stamps, source_us):
    # Half a microsecond accounts only for persisted integer-time quantization.
    return max(0, min(len(stamps)-1, bisect_right(stamps, Fraction(2*source_us+1, 2000000))-1))
