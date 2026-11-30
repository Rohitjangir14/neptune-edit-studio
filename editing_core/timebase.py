"""Exact time conversion helpers.

The persisted timeline uses integer microseconds.  Fraction is used for every
conversion so fractional frame rates do not accumulate binary float drift.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction
from typing import Union

MICROSECONDS = 1_000_000
Number = Union[int, float, str, Decimal]


def seconds_to_us(value: Number) -> int:
    seconds = Decimal(str(value))
    if not seconds.is_finite() or seconds < 0:
        raise ValueError("time must be finite and non-negative")
    return int((seconds * MICROSECONDS).to_integral_value(rounding=ROUND_HALF_UP))


def us_to_seconds(value: int) -> float:
    if value < 0:
        raise ValueError("time must be non-negative")
    return float(Decimal(value) / MICROSECONDS)


def fps_fraction(value: Number | Fraction) -> Fraction:
    if isinstance(value, Fraction):
        fps = value
    else:
        decimal = Decimal(str(value))
        # Preserve common NTSC rates from their conventional decimal spelling.
        ntsc = {Decimal("23.976"): Fraction(24000, 1001),
                Decimal("29.97"): Fraction(30000, 1001),
                Decimal("59.94"): Fraction(60000, 1001)}
        fps = ntsc.get(decimal, Fraction(decimal))
    if fps <= 0:
        raise ValueError("fps must be positive")
    return fps


def frames_to_us(frame: int, fps: Number | Fraction) -> int:
    if frame < 0:
        raise ValueError("frame must be non-negative")
    exact = Fraction(frame * MICROSECONDS, 1) / fps_fraction(fps)
    return (exact.numerator * 2 + exact.denominator) // (2 * exact.denominator)


def us_to_frames(value: int, fps: Number | Fraction) -> int:
    if value < 0:
        raise ValueError("time must be non-negative")
    exact = Fraction(value, MICROSECONDS) * fps_fraction(fps)
    return (exact.numerator * 2 + exact.denominator) // (2 * exact.denominator)


def seconds_json(value_us: int) -> float:
    """Stable six-decimal legacy JSON projection."""
    return round(us_to_seconds(value_us), 6)


FRAME_POLICY = "global-cfr-half-up-v1"


def output_frame_count(duration_us: int, fps_num: int, fps_den: int = 1) -> int:
    """Nearest whole frame, exact half-up; positive timelines contain frame zero."""
    return max(1, us_to_frames(duration_us, Fraction(fps_num, fps_den))) if duration_us > 0 else 0


def output_frame_time_us(index: int, fps_num: int, fps_den: int = 1) -> int:
    return frames_to_us(index, Fraction(fps_num, fps_den))


def source_frame_index(source_us: int, fps: Number | Fraction) -> int:
    """Frame covering source time; tolerate only half a microsecond of quantization."""
    exact = Fraction(2 * source_us + 1, 2 * MICROSECONDS) * fps_fraction(fps)
    return exact.numerator // exact.denominator
