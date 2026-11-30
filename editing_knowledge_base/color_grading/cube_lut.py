"""Strict IRIDAS .cube 3D reader and deterministic trilinear RGB interpolation.

Samples are red-fastest, then green, then blue. Out-of-domain inputs clamp
to the domain; output values remain unclipped so callers can assess gamut.
"""
from dataclasses import dataclass
from pathlib import Path
import hashlib
import shlex
import numpy as np


@dataclass(frozen=True)
class CubeLUT:
    title: str
    size: int
    domain_min: np.ndarray
    domain_max: np.ndarray
    table: np.ndarray
    sha256: str

    @classmethod
    def from_bytes(cls, data: bytes):
        if len(data) > 64 * 1024 * 1024:
            raise ValueError('LUT exceeds 64 MiB')
        try:
            lines = data.decode('utf-8-sig').splitlines()
            headers, rows = {}, []
            for line in lines:
                tokens = shlex.split(line, comments=True)
                if not tokens:
                    continue
                key = tokens[0]
                if key in ('TITLE', 'LUT_3D_SIZE', 'DOMAIN_MIN', 'DOMAIN_MAX'):
                    if key in headers or rows:
                        raise ValueError('Duplicate or misplaced LUT header: ' + key)
                    headers[key] = tokens[1:]
                else:
                    if len(tokens) != 3 or 'LUT_3D_SIZE' not in headers:
                        raise ValueError('Expected a 3D RGB sample')
                    rows.append([float(x) for x in tokens])
            if len(headers.get('LUT_3D_SIZE', [])) != 1:
                raise ValueError('Exactly one LUT_3D_SIZE is required')
            size = int(headers['LUT_3D_SIZE'][0])
            if not 2 <= size <= 65 or len(rows) != size ** 3:
                raise ValueError('Invalid LUT size or sample count (supported: 2..65)')
            if 'TITLE' in headers and len(headers['TITLE']) != 1:
                raise ValueError('TITLE must be one quoted string')
            lo = np.asarray(headers.get('DOMAIN_MIN', [0, 0, 0]), dtype=np.float32)
            hi = np.asarray(headers.get('DOMAIN_MAX', [1, 1, 1]), dtype=np.float32)
            table = np.asarray(rows, dtype=np.float32).reshape(size, size, size, 3)
            if lo.shape != (3,) or hi.shape != (3,) or not np.all(hi > lo):
                raise ValueError('Invalid LUT domain')
            if not all(np.isfinite(x).all() for x in (lo, hi, table)):
                raise ValueError('LUT contains non-finite values')
            for array in (lo, hi, table):
                array.setflags(write=False)
            return cls(headers.get('TITLE', [''])[0], size, lo, hi, table,
                       hashlib.sha256(data).hexdigest())
        except (UnicodeError, ValueError, OverflowError) as exc:
            raise ValueError(f'Invalid .cube LUT: {exc}') from exc

    @classmethod
    def load(cls, path):
        return cls.from_bytes(Path(path).read_bytes())

    def apply(self, rgb, intensity=1.0):
        if not np.isfinite(intensity) or not 0 <= intensity <= 1:
            raise ValueError('LUT intensity must be finite and within 0..1')
        rgb = np.asarray(rgb, dtype=np.float32)
        if rgb.shape[-1:] != (3,) or not np.isfinite(rgb).all():
            raise ValueError('Expected finite RGB values')
        if intensity == 0:
            return rgb.copy()
        coord = np.clip((rgb - self.domain_min) / (self.domain_max - self.domain_min), 0, 1) * (self.size - 1)
        lower = np.floor(coord).astype(np.int32)
        upper = np.minimum(lower + 1, self.size - 1)
        frac = coord - lower
        out = np.zeros_like(rgb)
        for b in (0, 1):
            for g in (0, 1):
                for r in (0, 1):
                    ri = upper[..., 0] if r else lower[..., 0]
                    gi = upper[..., 1] if g else lower[..., 1]
                    bi = upper[..., 2] if b else lower[..., 2]
                    weight = ((frac[..., 0] if r else 1-frac[..., 0]) *
                              (frac[..., 1] if g else 1-frac[..., 1]) *
                              (frac[..., 2] if b else 1-frac[..., 2]))
                    out += self.table[bi, gi, ri] * weight[..., None]
        return rgb + np.float32(intensity) * (out - rgb)
