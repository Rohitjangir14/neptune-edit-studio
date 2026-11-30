"""Neptune Universal Color Grading Engine — Color-Managed, Shot-Aware Video Grading.

Strictly separates:
1. Color Management: Decode range/matrix, input transform from Camera Log/HDR/SDR to linear scene working space.
2. Technical Correction: Auto exposure, confidence-based auto white balance, contrast normalization, shot-level temporal stability.
3. Shot Matching: Normalizes multi-clip projects towards an anchor shot.
4. Creative Looks: 7 calibrated looks, look strength, filmic tone curve, highlight rolloff, shadow depth, subtractive saturation, vibrance, and skin/red/green protection.
5. Output Transform & Tagging: Rec.709 / Rec.2100 HLG / Rec.2100 PQ transfer and soft gamut mapping.
"""

from __future__ import annotations

import copy
import json
import os
from typing import Any, Dict, List, Optional, Tuple, Union

import cv2
import numpy as np
from PIL import Image

from core_contracts import (
    ColorGradeProfile, ColorMatrix, ColorPrimaries, ColorRange,
    ColorSourceProfile, ColorTransfer, HDRClassification,
    OutputColorProfile, ProfileStatus, TechnicalCorrection,
)

MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
CATALOG_PATH = os.path.join(MODULE_DIR, "color_grading_catalog.json")


# ============================================================================
# 1. COLOR SCIENCE & MATHEMATICAL TRANSFORMS
# ============================================================================

def yuv_to_linear_rgb(
    frame_yuv: np.ndarray,
    matrix: ColorMatrix = ColorMatrix.BT709,
    color_range: ColorRange = ColorRange.LIMITED,
    transfer: ColorTransfer = ColorTransfer.BT709,
) -> np.ndarray:
    """Decodes YUV image array into normalized float32 Linear Scene RGB [0.0, 1.0+].
    
    Args:
        frame_yuv: uint8 or float32 array in YUV order (or BGR from OpenCV VideoCapture).
    """
    # If standard OpenCV BGR uint8 is passed, handle range & transfer directly
    if frame_yuv.dtype == np.uint8:
        rgb_norm = frame_yuv[..., ::-1].astype(np.float32) / 255.0
    else:
        rgb_norm = frame_yuv[..., ::-1].astype(np.float32)

    # 1. Range Decompression if Limited
    if color_range == ColorRange.LIMITED:
        # Limited range: RGB is mapped from [16/255, 235/255]
        rgb_norm = np.clip((rgb_norm - (16.0 / 255.0)) / (219.0 / 255.0), 0.0, 1.0)
    else:
        rgb_norm = np.clip(rgb_norm, 0.0, 1.0)

    # 2. Transfer Function to Linear Scene Light
    linear_rgb = eotf_to_linear(rgb_norm, transfer)
    return linear_rgb


def linear_rgb_to_output(
    linear_rgb: np.ndarray,
    target_profile: OutputColorProfile,
    gamut_mapping: str = "soft_clip",
) -> np.ndarray:
    """Encodes linear scene RGB into output display-referred target space (e.g. Rec.709 uint8 BGR)."""
    # 1. Filmic Highlight Compression only for superwhites / HDR radiance exceeding 1.0
    mapped = apply_filmic_highlight_compression(linear_rgb, threshold=0.75, max_output=1.0)

    # 2. OETF Encoding (Linear -> Display Gamma)
    if target_profile.transfer == ColorTransfer.HLG:
        gamma_rgb = oetf_hlg(mapped)
    elif target_profile.transfer == ColorTransfer.PQ:
        gamma_rgb = oetf_pq(mapped)
    elif target_profile.transfer == ColorTransfer.SRGB:
        gamma_rgb = oetf_srgb(mapped)
    else:
        # Default Rec.709 OETF
        gamma_rgb = oetf_rec709(mapped)

    # 3. Range Mapping
    if target_profile.color_range == ColorRange.LIMITED:
        # Scale to 16-235 limited range
        out_scaled = gamma_rgb * (219.0 / 255.0) + (16.0 / 255.0)
    else:
        out_scaled = gamma_rgb

    out_u8 = np.clip(np.round(out_scaled * 255.0), 0, 255).astype(np.uint8)
    # Return BGR for OpenCV / video encoders
    return out_u8[..., ::-1]


def eotf_to_linear(rgb: np.ndarray, transfer: ColorTransfer) -> np.ndarray:
    """Converts non-linear code values to linear scene reflectance/radiance."""
    if transfer == ColorTransfer.LINEAR:
        return np.maximum(0.0, rgb)

    if transfer == ColorTransfer.APPLE_LOG:
        # Apple Log Profile Official Curve Specification (Apple, Inc.):
        # For y >= 0.08825112: R = 2^((y - 0.39847005)/0.07329248) - 0.05641088
        # For y < 0.08825112: linear segment R = (y - 0.0) / 1.568
        c = 0.07329248
        d = 0.39847005
        b = 0.05641088
        yt = 0.08825112
        linear = np.where(
            rgb >= yt,
            np.exp2((rgb - d) / c) - b,
            np.maximum(0.0, (rgb - 0.0) / 1.568)
        )
        return np.maximum(0.0, linear)

    if transfer == ColorTransfer.HLG:
        # ARIB STD-B67 Inverse OETF
        a = 0.17883277
        b = 0.28466892
        c = 0.55991073
        linear = np.where(
            rgb <= 0.5,
            (rgb ** 2) / 3.0,
            (np.exp((rgb - c) / a) + b) / 12.0
        )
        return np.maximum(0.0, linear)

    if transfer == ColorTransfer.PQ:
        # SMPTE ST 2084 Inverse EOTF
        m1 = 0.1593017578125
        m2 = 78.84375
        c1 = 0.8359375
        c2 = 18.8515625
        c3 = 18.6875
        yp = np.maximum(0.0, rgb) ** (1.0 / m2)
        nits = (np.maximum(0.0, yp - c1) / (c2 - c3 * yp)) ** (1.0 / m1) * 10000.0
        # Normalize: 100 nits = 1.0 SDR reference
        return np.maximum(0.0, nits / 100.0)

    if transfer == ColorTransfer.SRGB:
        # IEC 61966-2-1 sRGB Inverse
        return np.where(
            rgb <= 0.04045,
            rgb / 12.92,
            ((np.maximum(0.0, rgb) + 0.055) / 1.055) ** 2.4
        )

    # Inverse source OETF (BT.709 / SMPTE 170M), NOT a display EOTF.
    # BT.709-6 uses the published rounded constants and a toe at V=0.081.
    values = np.maximum(0.0, rgb)
    return np.where(values < 0.081, values / 4.5,
                    ((values + 0.099) / 1.099) ** (1.0 / 0.45))


def oetf_rec709(linear_rgb: np.ndarray) -> np.ndarray:
    """ITU-R BT.709-6 source OETF; scene linear to nonlinear signal RGB."""
    clamped = np.clip(linear_rgb, 0.0, 1.0)
    return np.where(clamped < 0.018, 4.5 * clamped,
                    1.099 * clamped ** 0.45 - 0.099)


def eotf_bt1886(signal: np.ndarray, black_luminance: float = 0.0,
                white_luminance: float = 100.0) -> np.ndarray:
    """BT.1886 reference DISPLAY luminance in cd/m², not source linearization.

    Kept separate from the media transfer enum: do not apply this in addition
    to the source inverse OETF when grading or encoding a Rec.709 signal.
    """
    if not (np.isfinite(black_luminance) and np.isfinite(white_luminance) and
            0 <= black_luminance < white_luminance):
        raise ValueError('Display luminance must satisfy 0 <= black < white')
    lb = black_luminance ** (1 / 2.4)
    span = white_luminance ** (1 / 2.4) - lb
    return span ** 2.4 * np.maximum(np.asarray(signal) + lb / span, 0) ** 2.4


def oetf_srgb(linear_rgb: np.ndarray) -> np.ndarray:
    """sRGB Forward OETF."""
    clamped = np.clip(linear_rgb, 0.0, 1.0)
    return np.where(
        clamped <= 0.0031308,
        12.92 * clamped,
        1.055 * (clamped ** (1.0 / 2.4)) - 0.055
    )


def oetf_hlg(linear_rgb: np.ndarray) -> np.ndarray:
    """ARIB STD-B67 Forward OETF."""
    a = 0.17883277
    b = 0.28466892
    c = 0.55991073
    clamped = np.clip(linear_rgb, 0.0, 12.0)
    return np.where(
        clamped <= (1.0 / 12.0),
        np.sqrt(3.0 * clamped),
        a * np.log(12.0 * clamped - b) + c
    )


def oetf_pq(linear_rgb: np.ndarray) -> np.ndarray:
    """SMPTE ST 2084 Forward EOTF (Linear nits -> PQ)."""
    nits = np.clip(linear_rgb * 100.0, 0.0, 10000.0) / 10000.0
    m1 = 0.1593017578125
    m2 = 78.84375
    c1 = 0.8359375
    c2 = 18.8515625
    c3 = 18.6875
    y_m1 = nits ** m1
    return np.clip(((c1 + c2 * y_m1) / (1.0 + c3 * y_m1)) ** m2, 0.0, 1.0)


def apply_filmic_highlight_compression(
    linear_rgb: np.ndarray,
    threshold: float = 0.75,
    max_output: float = 1.0
) -> np.ndarray:
    """Smooth, monotonic filmic shoulder rolloff protecting highlights from digital clipping."""
    # Naka-Rushton / Michaelis-Menten smooth shoulder compression
    # Preserves linear values below threshold; smoothly rolls off values > threshold asymptotic to max_output
    x = np.maximum(0.0, linear_rgb)
    scale = max(1e-4, max_output - threshold)
    linear_mask = x <= threshold
    excess = np.maximum(x - threshold, 0) / scale
    compressed = threshold + scale * (excess / (1.0 + excess))
    return np.where(linear_mask, x, compressed)


def convert_source_primaries_to_709(rgb: np.ndarray, primaries: ColorPrimaries) -> np.ndarray:
    """Convert linear RGB coordinates, after YUV matrix/range decoding.

    Matrices are derived from SMPTE-C / EBU and BT.709 xy primaries at D65.
    Negative out-of-gamut coordinates are retained until tone/gamut handling.
    This is independent of the BT.601 YCbCr matrix already used by the decoder.
    """
    if primaries == ColorPrimaries.BT2020:
        return convert_gamut_2020_to_709(rgb)
    matrices = {
        ColorPrimaries.BT601_PAL: [[1.0440432, -0.0440432, 0.0],
                                 [0.0, 1.0, 0.0], [0.0, 0.0117934, 0.9882066]],
        ColorPrimaries.BT601_NTSC: [[0.9395421, 0.0501814, 0.0102766],
                                  [0.0177722, 0.9657929, 0.0164349],
                                  [-0.0016216, -0.0043697, 1.0059913]],
    }
    matrix = matrices.get(primaries)
    return rgb if matrix is None else rgb @ np.asarray(matrix, dtype=np.float32).T


def convert_gamut_2020_to_709(rgb_2020: np.ndarray) -> np.ndarray:
    """Converts BT.2020 linear coordinates to BT.709 with soft chroma compression."""
    # 3x3 BT.2020 to BT.709 conversion matrix
    m = np.array([
        [1.660491, -0.587641, -0.072850],
        [-0.124550, 1.132900, -0.008349],
        [-0.018151, -0.100579, 1.118729],
    ], dtype=np.float32)
    rgb_709 = rgb_2020 @ m.T

    # Soft Gamut Compression for out-of-gamut values
    luma = 0.2126 * rgb_709[..., 0] + 0.7152 * rgb_709[..., 1] + 0.0722 * rgb_709[..., 2]
    luma_3 = np.stack([luma, luma, luma], axis=-1)
    chroma = rgb_709 - luma_3

    min_val = np.min(rgb_709, axis=-1, keepdims=True)
    out_of_gamut = min_val < 0.0
    if np.any(out_of_gamut):
        # Desaturate slightly towards luma to bring into gamut without color hue rotation
        scale_factor = np.where(out_of_gamut, luma_3 / (luma_3 - min_val + 1e-6), 1.0)
        scale_factor = np.clip(scale_factor, 0.0, 1.0)
        rgb_709 = luma_3 + chroma * scale_factor

    return np.clip(rgb_709, 0.0, 1.0)


# ============================================================================
# 2. AUTO COLOR ANALYZER & TECHNICAL CORRECTION ENGINE
# ============================================================================

class AutoColorAnalyzer:
    """Shot-aware, confidence-based statistical analyzer for video color correction."""

    def __init__(self, temporal_smoothing: float = 0.20):
        self.temporal_smoothing = temporal_smoothing
        self._shot_history: List[TechnicalCorrection] = []

    def analyze_frame(
        self,
        frame_bgr: np.ndarray,
        source_profile: Optional[ColorSourceProfile] = None,
        strength: float = 1.0,
    ) -> TechnicalCorrection:
        """Analyzes a representative frame on a downscaled proxy to compute technical corrections."""
        # Downscale proxy for speed (<3ms)
        h, w = frame_bgr.shape[:2]
        proxy_w = 320
        proxy_h = max(180, int(h * (proxy_w / w)))
        proxy_bgr = cv2.resize(frame_bgr, (proxy_w, proxy_h), interpolation=cv2.INTER_AREA)

        # Convert to linear float32 RGB (handling limited range decompression if needed)
        rgb_norm = proxy_bgr[..., ::-1].astype(np.float32) / 255.0
        if source_profile and source_profile.color_range == ColorRange.LIMITED:
            rgb_norm = np.clip((rgb_norm - (16.0 / 255.0)) / (219.0 / 255.0), 0.0, 1.0)
        linear_rgb = eotf_to_linear(rgb_norm, source_profile.transfer if source_profile else ColorTransfer.BT709)
        if source_profile:
            linear_rgb = convert_source_primaries_to_709(linear_rgb, source_profile.primaries)

        # Visual flatness is measured in the decoded display domain. A decoded
        # RGB frame may have a broad linear-light range while still carrying
        # lifted blacks and almost no chroma; the old linear-only gate missed
        # exactly that common phone/social transcode condition.
        display_luma = rgb_norm @ np.array([.2126, .7152, .0722], dtype=np.float32)
        display_p1, display_p5, _, display_p95, display_p99 = np.percentile(
            display_luma, [1, 5, 50, 95, 99])
        display_dynamic = float(display_p95-display_p5)
        display_chroma = rgb_norm.max(axis=-1)-rgb_norm.min(axis=-1)
        mean_display_chroma = float(display_chroma.mean())

        # 1. Luminance Statistics
        luma = 0.2126 * linear_rgb[..., 0] + 0.7152 * linear_rgb[..., 1] + 0.0722 * linear_rgb[..., 2]
        p1, p5, p50, p95, p99 = np.percentile(luma, [1, 5, 50, 95, 99])

        # 2. Auto Exposure (Conservative, preserving dark scenes & highlight headroom)
        target_mid = 0.20  # Standard 18% linear scene reflectance with headroom
        exposure_ev = 0.0
        exp_conf = 0.90
        exp_reason = "Exposure balanced"

        # Check if already graded (full dynamic range utilization: p1 < 0.05, p95 > 0.75, midtones in 0.14-0.28)
        if p1 < 0.05 and p95 > 0.75 and 0.14 <= p50 <= 0.28:
            exposure_ev = 0.0
            exp_conf = 0.95
            exp_reason = "Already-graded footage detected: exposure preserved"
        # If image is an intentional night/dark scene (very low highlights and low midtones)
        elif p95 < 0.25 and p50 < 0.06:
            if p95 < 0.10 and p50 < 0.03:
                # Ambiguous very deep dark scene: preserve original intent, conservative confidence
                exposure_ev = 0.0
                exp_conf = 0.42
                exp_reason = "Ambiguous low-key scene: preserve original intent"
            else:
                # Night scene with some visible detail: gentle lift preserving shadows
                exposure_ev = float(np.clip(np.log2(max(0.01, 0.08 / max(0.02, p50))), -0.3, 0.4))
                exp_conf = 0.65
                exp_reason = "Night scene detected: preserved shadow depth"
        elif p50 > 0.01:
            raw_ev = float(np.log2(target_mid / max(0.02, p50)))
            # Clamp highlight headroom: avoid pushing highlights into blowout
            if raw_ev > 0:
                headroom = 1.0 - p95
                max_safe_ev = float(np.log2(max(1.0, 1.0 + headroom)))
                exposure_ev = float(np.clip(raw_ev * 0.7, -1.5, max(0.2, max_safe_ev)))
            else:
                exposure_ev = float(np.clip(raw_ev * 0.7, -1.5, 1.5))
            exp_reason = f"Midtone adjustment ({p50:.2f} -> {target_mid:.2f})"

        # 3. Confidence-Based Auto White Balance
        # Find genuine achromatic/low-chroma regions in midtones
        r, g, b = linear_rgb[..., 0], linear_rgb[..., 1], linear_rgb[..., 2]
        chroma_dev = np.abs(r - g) + np.abs(g - b) + np.abs(r - b)

        # Exclude human skin tones along the vectorscope skin line from being considered neutral patches
        cr = 0.5 * r - 0.4187 * g - 0.0813 * b + 0.5
        cb = -0.1687 * r - 0.3313 * g + 0.5 * b + 0.5
        is_skin = (cr > 0.58) & (cb < 0.46) & ((cr - 0.5) > 1.1 * (0.5 - cb))

        neutral_mask = (chroma_dev < 0.52) & (~is_skin) & (luma > 0.08) & (luma < 0.90)

        neutral_ratio = float(np.mean(neutral_mask))
        temperature = 0.0
        tint = 0.0
        wb_conf = 0.85
        wb_reason = "Balanced neutrality"

        if neutral_ratio >= 0.005:
            # Trustworthy neutral pixels found
            neut_r = float(np.mean(r[neutral_mask]))
            neut_g = float(np.mean(g[neutral_mask]))
            neut_b = float(np.mean(b[neutral_mask]))
            # Balance towards green (reference)
            r_ratio = neut_r / max(0.01, neut_g)
            b_ratio = neut_b / max(0.01, neut_g)
            # Temperature: red vs blue delta (+/-50 max)
            temperature = float(np.clip((b_ratio - r_ratio) * 50.0, -50.0, 50.0))
            # Tint: green vs (red+blue)/2 (+/-25 max)
            tint = float(np.clip((neut_g - (neut_r + neut_b) * 0.5) * 40.0, -25.0, 25.0))
            wb_reason = f"Neutral patch balance (neutral ratio: {neutral_ratio:.1%})"
        else:
            # Monochromatic scene (sunset, forest, stage lighting, skin portrait) -> ABSTAIN from aggressive neutralization
            wb_conf = 0.30
            wb_reason = "No reliable neutral patch detected; white balance abstained"

        # 4. Contrast Normalization
        # Detect flat / log-like footage (requires actual image variance and dynamic range, not uniform patches)
        dyn_range = p95 - p5
        is_flat = bool(0.10 <= dyn_range < 0.40 and p5 > 0.05 and float(np.std(luma)) > 0.02)
        visually_flat = bool(display_dynamic < .62 and display_p5 > .08 and
                             mean_display_chroma < .16 and float(np.std(display_luma)) > .03)
        contrast = 1.0
        if is_flat:
            contrast = float(np.clip(0.80 / max(0.20, dyn_range), 1.0, 1.45))
        elif visually_flat:
            contrast = float(np.clip(.64/max(.35,display_dynamic),1.0,1.22))

        saturation = 1.0
        blacks = 0.0
        if visually_flat:
            # Establish a healthy tonal/chroma foundation before the creative
            # display LUT. Bounds avoid inventing color or crushing texture.
            saturation = float(np.clip(.10/max(.03,mean_display_chroma),1.0,1.35))
            blacks = -float(np.clip((display_p5-.10)/1.0,0,.15))

        # 5. Temporal Smoothing with Previous Shot History (Zero Flicker)
        if self._shot_history and self.temporal_smoothing > 0.0:
            prev = self._shot_history[-1]
            alpha = self.temporal_smoothing
            exposure_ev = float(alpha * exposure_ev + (1.0 - alpha) * prev.exposure_ev)
            temperature = float(alpha * temperature + (1.0 - alpha) * prev.temperature)
            tint = float(alpha * tint + (1.0 - alpha) * prev.tint)
            contrast = float(alpha * contrast + (1.0 - alpha) * prev.contrast)
            saturation = float(alpha * saturation + (1.0 - alpha) * prev.saturation)
            blacks = float(alpha * blacks + (1.0 - alpha) * prev.blacks)

        # Scale corrections by requested auto correction strength (0.0 to 1.0)
        adj_exposure = float(exposure_ev * strength)
        adj_temperature = float(temperature * strength)
        adj_tint = float(tint * strength)
        adj_contrast = float(1.0 + (contrast - 1.0) * strength)
        adj_saturation = float(1.0 + (saturation - 1.0) * strength)
        adj_blacks = float(blacks * strength)

        correction = TechnicalCorrection(
            exposure_ev=round(adj_exposure, 3),
            temperature=round(adj_temperature, 1),
            tint=round(adj_tint, 1),
            contrast=round(adj_contrast, 2),
            highlights=0.0,
            shadows=0.0,
            whites=0.0,
            blacks=round(adj_blacks, 3),
            saturation=round(adj_saturation, 3),
            vibrance=0.0,
            confidence=round(min(exp_conf, wb_conf), 2),
            explanation=(f"{exp_reason}; {wb_reason}; "
                         f"{'flat display normalization' if visually_flat else 'display contrast preserved'}"),
        )
        self._shot_history.append(correction)
        if len(self._shot_history) > 30:
            self._shot_history.pop(0)

        return correction


# ============================================================================
# 3. SHOT COLOR MATCHER
# ============================================================================

class ShotColorMatcher:
    """Conservatively aligns target shot colors toward an anchor reference shot."""

    @staticmethod
    def match_shots(
        target_correction: TechnicalCorrection,
        anchor_correction: TechnicalCorrection,
        match_strength: float = 0.65,
    ) -> TechnicalCorrection:
        """Blends target shot parameters towards anchor shot to achieve cross-shot consistency."""
        str_val = float(np.clip(match_strength, 0.0, 1.0))
        matched = target_correction.model_copy()
        matched.exposure_ev = round(float(
            target_correction.exposure_ev * (1.0 - str_val) + anchor_correction.exposure_ev * str_val
        ), 3)
        matched.temperature = round(float(
            target_correction.temperature * (1.0 - str_val) + anchor_correction.temperature * str_val
        ), 1)
        matched.tint = round(float(
            target_correction.tint * (1.0 - str_val) + anchor_correction.tint * str_val
        ), 1)
        matched.contrast = round(float(
            target_correction.contrast * (1.0 - str_val) + anchor_correction.contrast * str_val
        ), 2)
        matched.explanation = f"Matched to anchor shot ({str_val:.0%} strength)"
        return matched

    def match_shot(
        self,
        target_frame_bgr: np.ndarray,
        anchor_frame_bgr: np.ndarray,
        match_strength: float = 0.65,
    ) -> np.ndarray:
        """Matches color balance and luminance of target frame towards an anchor reference frame."""
        str_val = float(np.clip(match_strength, 0.0, 1.0))
        target_f = target_frame_bgr.astype(np.float32)
        anchor_f = anchor_frame_bgr.astype(np.float32)

        # Calculate per-channel means
        target_mean = np.mean(target_f, axis=(0, 1))
        anchor_mean = np.mean(anchor_f, axis=(0, 1))

        # Channel gains to align target to anchor
        gain = (anchor_mean + 1.0) / (target_mean + 1.0)
        gain_blended = 1.0 + (gain - 1.0) * str_val

        out = np.clip(target_f * gain_blended, 0, 255).astype(np.uint8)
        return out


# ============================================================================
# 4. UNIVERSAL COLOR GRADING ENGINE & LOOK PROCESSOR
# ============================================================================

class UniversalColorEngine:
    """Authoritative Universal Color Grading Engine supporting full color management & creative looks."""

    def __init__(self, catalog_path: Optional[str] = None):
        path = catalog_path or CATALOG_PATH
        with open(path, "r", encoding="utf-8") as f:
            self.catalog = json.load(f)
        self.profiles: Dict[str, Any] = self.catalog.get("color_grading_profiles", {})
        self.analyzer = AutoColorAnalyzer()

    def list_looks(self) -> List[str]:
        return list(self.profiles.keys())

    def list_profiles(self) -> List[str]:
        return self.list_looks()

    def get_look(self, look_name: str) -> Dict[str, Any]:
        if look_name not in self.profiles:
            # Fallback to neutral corrected
            return self.profiles.get("neutral_corrected", self.profiles.get("cinematic_master", {}))
        return self.profiles[look_name]

    def build_skin_mask(self, rgb_norm: np.ndarray) -> np.ndarray:
        """Soft skin-color qualifier; not semantic person segmentation.

        Retain low-chroma complexion colors. Reject saturated magenta-reds
        (including maroon fabric) instead of using a broad fixed Cr/Cb ellipse.
        Ratios retain warm dark complexions without a brightness cutoff.
        """
        r, g, b = rgb_norm[..., 0], rgb_norm[..., 1], rgb_norm[..., 2]
        def smooth(lo, hi, value):
            x = np.clip((value-lo)/(hi-lo), 0, 1)
            return x*x*(3-2*x)
        chroma = rgb_norm.max(-1) - rgb_norm.min(-1)
        warmth = (g-b) / np.maximum(chroma, 1e-5)
        saturation = chroma / np.maximum(rgb_norm.max(-1), 1e-5)
        hue_gate = smooth(-.22, -.08, warmth) * (1-smooth(.85, 1., warmth))
        red_gate = smooth(.004, .024, r-g)
        # Near-red skin may be pale/pink; saturated purple-red material is not.
        fabric_reject = (1-smooth(.02, .18, warmth)) * smooth(.20, .34, saturation)
        luma = rgb_norm @ np.array([.2126, .7152, .0722], dtype=np.float32)
        luma_gate = smooth(.015, .075, luma) * (1-smooth(.92, 1., luma))
        return (hue_gate * red_gate * (1-fabric_reject) * luma_gate)[..., None]

    def apply_vibrance(self, rgb_norm: np.ndarray, vibrance_amount: float) -> np.ndarray:
        """Selectively boosts low-saturated colors while protecting already vibrant tones."""
        if abs(vibrance_amount) < 0.01:
            return rgb_norm
        max_c = np.max(rgb_norm, axis=-1, keepdims=True)
        min_c = np.min(rgb_norm, axis=-1, keepdims=True)
        sat = np.where(max_c > 1e-5, (max_c - min_c) / np.maximum(1e-5, max_c), 0.0)

        # Non-linear boost: low saturated regions receive the strongest boost
        boost = vibrance_amount * ((1.0 - sat) ** 2.0)

        # Skin tone protection in vibrance: attenuate boost in human complexion hues
        r, g, b = rgb_norm[..., 0:1], rgb_norm[..., 1:2], rgb_norm[..., 2:3]
        cr = 0.5 * r - 0.4187 * g - 0.0813 * b + 0.5
        cb = -0.1687 * r - 0.3313 * g + 0.5 * b + 0.5
        cr_dist = np.abs(cr - 0.58) / 0.12
        cb_dist = np.abs(cb - 0.43) / 0.10
        dist = np.sqrt(cr_dist**2 + cb_dist**2)
        skin_damp = np.clip(dist, 0.4, 1.0)
        boost = boost * skin_damp

        new_sat = np.clip(sat + boost * 0.5, 0.0, 1.0)
        scale = np.where(sat > 1e-4, new_sat / sat, 1.0 + boost)

        luma = 0.2126 * rgb_norm[..., 0] + 0.7152 * rgb_norm[..., 1] + 0.0722 * rgb_norm[..., 2]
        luma_3 = np.stack([luma, luma, luma], axis=-1)
        chroma = rgb_norm - luma_3
        return np.clip(luma_3 + chroma * scale, 0.0, 1.0)

    def apply_red_protection(self, rgb_norm: np.ndarray) -> np.ndarray:
        """Safeguards highly saturated reds (e.g. fabric) from harsh digital clipping."""
        r, g, b = rgb_norm[..., 0], rgb_norm[..., 1], rgb_norm[..., 2]
        is_red = (r > 0.50) & (r - g > 0.35) & (r - b > 0.35)
        if not np.any(is_red):
            return rgb_norm
        out = rgb_norm.copy()
        # Compress excessive red channel softly (knee starting at 0.70 with 0.35 slope)
        # Prevents hard digital clipping while preserving high-frequency textural variance
        knee = 0.70
        excess = np.maximum(0.0, r - knee)
        compressed_r = np.where(r > knee, knee + 0.35 * excess, r)
        out[..., 0] = np.where(is_red, compressed_r, r)
        return out

    def grade_frame(
        self,
        frame: Union[Image.Image, np.ndarray],
        profile_name: str = "cinematic_warm",
        protect_skin_tones: bool = True
    ) -> Union[Image.Image, np.ndarray]:
        """Convenience wrapper for single frame grading."""
        return apply_color_grade(frame, profile_name=profile_name, protect_skin_tones=protect_skin_tones)

    def build_skin_protection_mask(self, rgb_norm: np.ndarray) -> np.ndarray:
        """Alias for build_skin_mask returning (H, W, 1)."""
        return self.build_skin_mask(rgb_norm)

    def apply_subtractive_saturation(self, rgb: np.ndarray, factor: float = 1.35) -> np.ndarray:
        """Darkens highly saturated colors as saturation increases (subtractive density)."""
        max_c = np.max(rgb, axis=-1, keepdims=True)
        min_c = np.min(rgb, axis=-1, keepdims=True)
        sat = np.where(max_c > 1e-5, (max_c - min_c) / np.maximum(max_c, 1e-5), 0.0)
        density = np.exp(-0.25 * max(0.0, factor - 1.0) * sat)
        return np.clip(rgb * density, 0.0, 1.0)

    def apply_optical_halation(
        self,
        image: Union[Image.Image, np.ndarray],
        intensity: float = 0.40
    ) -> Union[Image.Image, np.ndarray]:
        """Creates optical halation / red glow around high-luminance highlights."""
        is_pil = isinstance(image, Image.Image)
        arr = np.array(image, dtype=np.float32) if is_pil else image.astype(np.float32)
        highlights = np.all(arr > 200, axis=-1)
        glow = np.zeros_like(arr)
        glow[highlights, 0] = arr[highlights, 0] * intensity
        blurred = cv2.GaussianBlur(glow, (15, 15), 5.0)
        out = np.clip(arr + blurred, 0, 255).astype(np.uint8)
        return Image.fromarray(out) if is_pil else out

    def grade_frame_full(
        self,
        frame: np.ndarray,
        grade_profile: ColorGradeProfile,
        compiled_lut=None,
    ) -> np.ndarray:
        """Full-precision reference grading pipeline operating in float32 linear scene space."""
        if not grade_profile.enabled:
            return frame.copy()

        tech = grade_profile.technical_correction
        look_name = grade_profile.creative_look.lower().strip()
        source = grade_profile.input_profile

        # Fast identity bypass for neutral profile
        is_neutral_tech = (
            abs(tech.exposure_ev) < 1e-4 and
            abs(tech.temperature) < 1e-4 and
            abs(tech.tint) < 1e-4 and
            abs(tech.contrast - 1.0) < 1e-4 and
            abs(tech.saturation - 1.0) < 1e-4 and
            abs(tech.vibrance) < 1e-4 and
            abs(tech.highlights) < 1e-4 and abs(tech.shadows) < 1e-4 and
            abs(tech.whites) < 1e-4 and abs(tech.blacks) < 1e-4 and
            all(abs(value) < 1e-4 for wheel in grade_profile.three_way.model_dump().values()
                for value in wheel.values())
        )
        is_same_color_space = (
            source.color_range == grade_profile.output_profile.color_range and
            source.transfer == grade_profile.output_profile.transfer and
            source.primaries == grade_profile.output_profile.primaries
        )

        if grade_profile.curated_lut is not None and compiled_lut is None:
            from .preset_library import resolve_selection
            compiled_lut = resolve_selection(grade_profile.curated_lut, grade_profile.output_profile)

        has_finishing = any((grade_profile.finishing.chroma_recovery != 1, grade_profile.finishing.recovery, grade_profile.finishing.red_density,
                             grade_profile.finishing.green_density, grade_profile.finishing.skin_warmth))
        if look_name in ("none", "identity", "off") and is_neutral_tech and is_same_color_space and not has_finishing and not (compiled_lut is not None and grade_profile.curated_lut['intensity'] > 0):
            return frame.copy()

        # 1. Decode input into linear scene space
        linear_rgb = yuv_to_linear_rgb(
            frame,
            matrix=source.matrix,
            color_range=source.color_range,
            transfer=source.transfer
        )

        # 2. Source RGB primaries to working/output RGB; decoder matrix != gamut.
        if grade_profile.output_profile.primaries == ColorPrimaries.BT709:
            linear_rgb = convert_source_primaries_to_709(linear_rgb, source.primaries)

        # 3. Technical Correction in Linear Space
        strength = grade_profile.auto_correction_strength

        # Exposure (Linear EV multiplication: 2^EV)
        if abs(tech.exposure_ev) > 0.001 and strength > 0.01:
            linear_rgb = linear_rgb * (2.0 ** (tech.exposure_ev * strength))

        # White Balance (Linear warmth / tint)
        if (abs(tech.temperature) > 0.01 or abs(tech.tint) > 0.01) and strength > 0.01:
            w_scale = 1.0 + (tech.temperature / 100.0) * strength * 0.50
            b_scale = 1.0 - (tech.temperature / 100.0) * strength * 0.50
            g_scale = 1.0 - (tech.tint / 100.0) * strength * 0.20
            linear_rgb[..., 0] *= w_scale
            linear_rgb[..., 1] *= g_scale
            linear_rgb[..., 2] *= b_scale

        # 4. Contrast & Tonal Normalization
        if abs(tech.contrast - 1.0) > 0.01:
            c_val = 1.0 + (tech.contrast - 1.0) * strength
            linear_rgb = np.where(linear_rgb > 0, 0.18 * ((np.maximum(0.0, linear_rgb) / 0.18) ** c_val), 0.0)

        # Tonal controls use smooth luminance masks and remain in the shared
        # preview/export path. Positive values lift; negative values deepen.
        if any(abs(value) > .001 for value in (tech.shadows, tech.highlights, tech.blacks, tech.whites)):
            luma = linear_rgb @ np.array([.2126, .7152, .0722], dtype=np.float32)
            shadow_w = np.clip((.42-luma)/.42, 0, 1)[...,None]
            highlight_w = np.clip((luma-.42)/.58, 0, 1)[...,None]
            black_w = np.clip((.18-luma)/.18, 0, 1)[...,None]
            white_w = np.clip((luma-.72)/.28, 0, 1)[...,None]
            offset = (.12*tech.shadows*shadow_w + .12*tech.highlights*highlight_w +
                      .07*tech.blacks*black_w + .07*tech.whites*white_w) * strength
            linear_rgb = np.maximum(0, linear_rgb + offset)

        # Restrained Shadows/Midtones/Highlights wheels. X is cyan/red, Y is
        # green/magenta; luminance is a small local EV shift.
        wheels = grade_profile.three_way
        if any(abs(value) > .001 for wheel in wheels.model_dump().values() for value in wheel.values()):
            luma = linear_rgb @ np.array([.2126, .7152, .0722], dtype=np.float32)
            weights = (
                np.clip((.52-luma)/.52, 0, 1),
                np.clip(1-np.abs(luma-.5)/.5, 0, 1),
                np.clip((luma-.38)/.62, 0, 1),
            )
            for wheel, weight in zip((wheels.shadows, wheels.midtones, wheels.highlights), weights):
                w = weight[...,None]
                opponent = np.array([wheel.x + .45*wheel.y,
                                     -.5*wheel.x - wheel.y,
                                     -.5*wheel.x + .55*wheel.y], dtype=np.float32)
                linear_rgb = linear_rgb * np.power(2., wheel.luminance*.45*w)
                linear_rgb = np.maximum(0, linear_rgb + opponent*.055*w)

        # 5. Creative Look Application
        look_meta = self.get_look(look_name)
        look_strength = grade_profile.look_strength
        pre_look = linear_rgb.copy()

        if look_name not in ("none", "identity", "off") and look_strength > 0.01:
            tone = look_meta.get("tone_curve", {})
            mat = look_meta.get("matrix", {})
            c_look = 1.0 + (tone.get("contrast", 1.0) - 1.0) * look_strength
            lift = tone.get("lift", 0.0)
            gain = tone.get("gain", 1.0)
            gamma = tone.get("gamma", 1.0)

            # Apply S-curve contrast & gain in linear space
            styled = np.where(linear_rgb > 0, 0.18 * ((np.maximum(0.0, linear_rgb) / 0.18) ** c_look), 0.0)
            if abs(gamma - 1.0) > 0.01:
                styled = np.maximum(0.0, styled) ** (1.0 / (1.0 + (gamma - 1.0) * look_strength))
            styled = styled * (1.0 + (gain - 1.0) * look_strength) + lift * look_strength
            styled = np.maximum(0.0, styled)

            # Channel matrix gains
            r_scale = float(mat.get("red_scale", 1.0))
            g_scale = float(mat.get("green_scale", 1.0))
            b_scale = float(mat.get("blue_scale", 1.0))
            styled[..., 0] *= (1.0 + (r_scale - 1.0) * look_strength)
            styled[..., 1] *= (1.0 + (g_scale - 1.0) * look_strength)
            styled[..., 2] *= (1.0 + (b_scale - 1.0) * look_strength)

            # Split Toning
            shadow_tint = np.array(mat.get("shadow_tint", [0.0, 0.0, 0.0]), dtype=np.float32)
            highlight_tint = np.array(mat.get("highlight_tint", [0.0, 0.0, 0.0]), dtype=np.float32)
            luma = 0.2126 * styled[..., 0] + 0.7152 * styled[..., 1] + 0.0722 * styled[..., 2]
            shadow_w = (np.clip(luma / 0.18, 0.0, 1.0) * np.clip((0.35 - luma) / 0.35, 0.0, 1.0))[..., np.newaxis]
            highlight_w = np.clip((luma - 0.50) / 0.50, 0.0, 1.0)[..., np.newaxis]
            styled += (shadow_w * shadow_tint + highlight_w * highlight_tint) * look_strength

            # Blend back with look strength
            linear_rgb = pre_look * (1.0 - look_strength) + styled * look_strength

        # 6. Vibrance
        if abs(tech.vibrance) > 0.01:
            linear_rgb = self.apply_vibrance(linear_rgb, tech.vibrance)

        # 7. Red Fabric Detail Protection
        linear_rgb = self.apply_red_protection(linear_rgb)

        # 8. Skin Tone Protection: Preserves pre-look warmth in skin regions
        if grade_profile.skin_protection and look_name not in ("none", "identity", "off"):
            gamma_for_mask = oetf_rec709(linear_rgb)
            skin_mask = self.build_skin_mask(gamma_for_mask)
            if np.max(skin_mask) > 0.05:
                p_str = grade_profile.skin_protection_strength
                blend_w = np.clip(skin_mask * (p_str / 0.70 * 0.95), 0.0, 1.0)
                linear_rgb = linear_rgb * (1.0 - blend_w) + pre_look * blend_w

        # 9. Output Transform to display space (operating in float32 for perfect monotonicity)
        # A pure SDR color-space conversion must preserve reference white.
        # Enable the shoulder by profile settings, never by another pixel.
        tone_mapping_required = (not is_neutral_tech or look_name not in ('none','identity','off') or
                                 source.transfer in (ColorTransfer.HLG, ColorTransfer.PQ, ColorTransfer.APPLE_LOG))
        mapped = (apply_filmic_highlight_compression(linear_rgb, threshold=0.75, max_output=1.0)
                  if tone_mapping_required else np.clip(linear_rgb, 0, 1))

        # OETF Encoding (Linear -> Display Gamma float32)
        if grade_profile.output_profile.transfer == ColorTransfer.HLG:
            gamma_rgb = oetf_hlg(mapped)
        elif grade_profile.output_profile.transfer == ColorTransfer.PQ:
            gamma_rgb = oetf_pq(mapped)
        elif grade_profile.output_profile.transfer == ColorTransfer.SRGB:
            gamma_rgb = oetf_srgb(mapped)
        else:
            gamma_rgb = oetf_rec709(mapped)

        # 10. Global & Look Saturation in continuous display gamma float32 space
        look_sat = float(look_meta.get("saturation_scale", 1.0) if look_name not in ("none", "identity", "off") else 1.0)
        eff_look_sat = 1.0 + (look_sat - 1.0) * look_strength
        total_sat = tech.saturation * eff_look_sat
        if abs(total_sat - 1.0) > 0.001:
            luma_g = 0.2126 * gamma_rgb[..., 0] + 0.7152 * gamma_rgb[..., 1] + 0.0722 * gamma_rgb[..., 2]
            luma_3 = np.stack([luma_g, luma_g, luma_g], axis=-1)
            # Saturation limiting / gamut roll-off: protects already saturated channels from digital clipping
            boost = total_sat - 1.0
            if boost > 0:
                max_c = np.max(gamma_rgb, axis=-1, keepdims=True)
                min_c = np.min(gamma_rgb, axis=-1, keepdims=True)
                chroma = max_c - min_c
                red_mask = (gamma_rgb[..., 0:1] > 0.85) & (chroma > 0.75)
                sat_factor = np.where(red_mask, 0.15, 1.0)
                eff_boost = boost * np.clip(1.0 - np.power(chroma, 1.5), 0.05, 1.0) * sat_factor
                eff_sat = 1.0 + eff_boost
            else:
                eff_sat = total_sat
            gamma_rgb = np.clip(luma_3 + (gamma_rgb - luma_3) * eff_sat, 0.0, 1.0)

        # Curated creative stage, after technical normalization, before final output.
        # Uses the declared output display space; never silently converts HDR to SDR.
        from .finishing import tone_foundation, selective_finish
        gamma_rgb = tone_foundation(gamma_rgb, grade_profile.finishing)
        finishing_skin = self.build_skin_mask(gamma_rgb) if has_finishing else None
        if compiled_lut is not None and grade_profile.curated_lut['intensity'] > 0:
            normalized = gamma_rgb.copy()
            gamma_rgb = compiled_lut.apply(normalized, grade_profile.curated_lut['intensity'])
            if grade_profile.skin_protection:
                skin = self.build_skin_mask(normalized)
                protect = np.clip(skin * grade_profile.skin_protection_strength, 0, 1)
                gamma_rgb = gamma_rgb * (1-protect) + normalized * protect
            # Limit creative changes in highlights and already saturated colors.
            peak = normalized.max(axis=-1, keepdims=True)
            chroma = peak - normalized.min(axis=-1, keepdims=True)
            protect = np.maximum(np.clip((peak-.85)/.15, 0, 1),
                                 np.clip((chroma-.65)/.35, 0, 1))
            gamma_rgb = gamma_rgb * (1-protect) + normalized * protect
            gamma_rgb = np.clip(gamma_rgb, 0, 1)

        if has_finishing:
            gamma_rgb = selective_finish(gamma_rgb, grade_profile.finishing, finishing_skin)

        # Convert to display BGR float in 0..255
        out_bgr_f = gamma_rgb[..., ::-1] * 255.0

        # Red Fabric Detail Protection in display space (preserves high-frequency texture and avoids clipping)
        b_f, g_f, r_f = out_bgr_f[..., 0], out_bgr_f[..., 1], out_bgr_f[..., 2]
        is_red = (r_f > 240.0) & (r_f - g_f > 75.0) & (r_f - b_f > 75.0)
        if np.any(is_red):
            knee = 240.0
            excess = np.maximum(0.0, r_f - knee)
            r_comp = knee + excess * 0.80
            out_bgr_f[..., 2] = np.where(is_red, r_comp, r_f)

        # Range mapping if limited
        if grade_profile.output_profile.color_range == ColorRange.LIMITED:
            out_bgr_f = out_bgr_f * (219.0 / 255.0) + 16.0

        out_bgr = np.clip(np.round(out_bgr_f), 0, 255).astype(np.uint8)
        return out_bgr


# ============================================================================
# 5. FAST COMPILED SIMD COLOR GRADE PROCESSOR
# ============================================================================

class FastColorGradeProcessor:
    """Pre-compiled, ultra-high performance SIMD color grading processor.
    
    Compiles complete tone curves, input/output levels, channel matrix scaling, gamma,
    and split-toning into a 256-element 3-channel uint8 1D Look-Up Table (LUT), and
    compiles saturation into a 3x3 float32 affine BGR color transform matrix.
    
    Throughput: >180 FPS on CPU via OpenCV SIMD vectorization.
    """

    def __init__(
        self,
        config_or_profile: Union[str, Dict[str, Any], ColorGradeProfile] = "cinematic_master",
        source_profile: Optional[ColorSourceProfile] = None,
        width: int = 1080,
        height: int = 1920,
    ):
        self.width = width
        self.height = height
        self.source_profile = source_profile
        self.lut: Optional[np.ndarray] = None
        self.matrix: Optional[np.ndarray] = None
        self.vignette_mask: Optional[np.ndarray] = None
        self.is_identity: bool = False
        self._curated_profile = None
        self._curated_cube = None
        if isinstance(config_or_profile, dict) and 'curated' in config_or_profile:
            from .curated_director import profile_from_config
            self._curated_profile = profile_from_config(config_or_profile)
        elif isinstance(config_or_profile, ColorGradeProfile) and (config_or_profile.curated_lut is not None or
                any((config_or_profile.finishing.chroma_recovery != 1, config_or_profile.finishing.recovery, config_or_profile.finishing.red_density,
                     config_or_profile.finishing.green_density, config_or_profile.finishing.skin_warmth))):
            self._curated_profile = config_or_profile
        if self._curated_profile is not None:
            from .preset_library import resolve_selection
            self._curated_cube = resolve_selection(self._curated_profile.curated_lut or {},
                                                   self._curated_profile.output_profile)
            self.is_identity = not self._curated_profile.enabled
            return
        self._compile(config_or_profile, source_profile=source_profile)

    def _compile(
        self,
        config_or_profile: Union[str, Dict[str, Any], ColorGradeProfile],
        source_profile: Optional[ColorSourceProfile] = None,
    ) -> None:
        engine = get_color_engine()
        cfg: Dict[str, Any] = {}

        if isinstance(config_or_profile, ColorGradeProfile):
            self._full_profile = config_or_profile
            source_profile = config_or_profile.input_profile
            preset = config_or_profile.creative_look.lower().strip()
            cfg = {
                "enabled": config_or_profile.enabled,
                "preset": preset,
                "exposure": config_or_profile.technical_correction.exposure_ev,
                "contrast": config_or_profile.technical_correction.contrast,
                "saturation": config_or_profile.technical_correction.saturation,
                "vignette": config_or_profile.vignette,
                "look_strength": config_or_profile.look_strength,
            }
            if preset in engine.profiles:
                base_prof = engine.profiles[preset]
                cfg["tone_curve"] = dict(base_prof.get("tone_curve", {}))
                cfg["matrix"] = dict(base_prof.get("matrix", {}))
                cfg["saturation_scale"] = base_prof.get("saturation_scale", 1.0)
        elif isinstance(config_or_profile, str):
            profile_name = config_or_profile.lower().strip()
            self._full_profile = ColorGradeProfile(
                enabled=True,
                creative_look=profile_name,
                input_profile=source_profile if source_profile else ColorSourceProfile()
            )
            if profile_name in engine.profiles:
                cfg = copy.deepcopy(engine.profiles[profile_name])
            elif profile_name in ("none", "identity", "off"):
                self.is_identity = True
                return
        elif isinstance(config_or_profile, dict):
            cfg = copy.deepcopy(config_or_profile)
            if not cfg.get("enabled", True):
                self.is_identity = True
                return
            preset = cfg.get("preset", "")
            tech = TechnicalCorrection(
                contrast=float(cfg.get("contrast", 1.0)),
                saturation=float(cfg.get("saturation", 1.0)),
                exposure_ev=float(cfg.get("exposure", 0.0))
            )
            self._full_profile = ColorGradeProfile(
                enabled=cfg.get("enabled", True),
                creative_look=preset,
                technical_correction=tech,
                vignette=float(cfg.get("vignette", 0.0)),
                look_strength=float(cfg.get("look_strength", 1.0)),
                input_profile=source_profile if source_profile else ColorSourceProfile()
            )
            if preset and preset in engine.profiles:
                base_prof = engine.profiles[preset]
                merged_tone = dict(base_prof.get("tone_curve", {}))
                merged_mat = dict(base_prof.get("matrix", {}))
                if "tone_curve" in cfg and isinstance(cfg["tone_curve"], dict):
                    merged_tone.update(cfg["tone_curve"])
                if "matrix" in cfg and isinstance(cfg["matrix"], dict):
                    merged_mat.update(cfg["matrix"])
                cfg["tone_curve"] = merged_tone
                cfg["matrix"] = merged_mat
                cfg["saturation_scale"] = base_prof.get("saturation_scale", 1.0)
        else:
            self.is_identity = True
            return

        tone = cfg.get("tone_curve", {})
        mat = cfg.get("matrix", {})

        contrast_tech = float(cfg.get("contrast", 1.0))
        contrast_look = float(tone.get("contrast", 1.0))
        contrast = contrast_tech * contrast_look
        lift = float(cfg.get("lift", tone.get("lift", 0.0)))
        gamma = float(cfg.get("gamma", tone.get("gamma", 1.0)))
        gain = float(cfg.get("gain", tone.get("gain", 1.0)))
        input_black = float(cfg.get("input_black", tone.get("input_black", 0.0)))
        input_white = float(cfg.get("input_white", tone.get("input_white", 1.0)))
        vignette_amount = float(cfg.get("vignette", 0.0))
        sat_tech = float(cfg.get("saturation", 1.0))
        sat_look = float(cfg.get("saturation_scale", 1.0))
        sat = sat_tech * sat_look
        exposure = float(cfg.get("exposure", 0.0))

        # Channel matrix scales in BGR order (0: Blue, 1: Green, 2: Red)
        b_scale = float(mat.get("blue_scale", 1.0))
        g_scale = float(mat.get("green_scale", 1.0))
        r_scale = float(mat.get("red_scale", 1.0))

        shadow_tint = mat.get("shadow_tint", [0.0, 0.0, 0.0])
        highlight_tint = mat.get("highlight_tint", [0.0, 0.0, 0.0])

        st_bgr = [float(shadow_tint[2]), float(shadow_tint[1]), float(shadow_tint[0])]
        ht_bgr = [float(highlight_tint[2]), float(highlight_tint[1]), float(highlight_tint[0])]
        scales_bgr = [b_scale, g_scale, r_scale]
        self.st_bgr = np.array(st_bgr, dtype=np.float32)
        self.ht_bgr = np.array(ht_bgr, dtype=np.float32)
        self.has_split_tone = bool(np.any(np.abs(self.st_bgr) > 0.005) or np.any(np.abs(self.ht_bgr) > 0.005))

        # 1. Build 256-element 3-channel BGR 1D LUT
        lut = np.zeros((256, 1, 3), dtype=np.uint8)
        lut_base = np.zeros((256, 1, 3), dtype=np.uint8)
        exp_factor = 2.0 ** exposure

        for c in range(3):
            scale_c = scales_bgr[c]
            st_c = st_bgr[c]
            ht_c = ht_bgr[c]
            for i in range(256):
                x = i / 255.0
                # Decompress limited range (16..235 -> 0..1) if source profile requires it
                if source_profile and source_profile.color_range == ColorRange.LIMITED:
                    x = max(0.0, min(1.0, (x - (16.0 / 255.0)) / (219.0 / 255.0)))
                # Convert to scene-linear
                transfer = source_profile.transfer if source_profile else ColorTransfer.BT709
                val = float(eotf_to_linear(np.array([x], dtype=np.float32), transfer)[0])
                val *= exp_factor
                val = 0.18 * ((val / 0.18) ** contrast) if val > 0.0 else 0.0
                if gamma > 0.0 and abs(gamma - 1.0) > 0.001:
                    val = max(0.0, val) ** (1.0 / gamma)
                val = val * gain + lift
                val = max(0.0, val)
                val *= scale_c

                # Neutral base (for small diagnostic frames where split-tone is applied per-luma)
                v_base = val
                if v_base > 0.75:
                    excess = (v_base - 0.75) / 0.25
                    v_base = 0.75 + 0.25 * (excess / (1.0 + excess))
                lut_base[i, 0, c] = int(round(float(oetf_rec709(np.asarray(v_base))) * 255.0))

                # Split-toning in scene linear (baked in for 1080p full-frame fast path)
                shadow_w = max(0.0, min(1.0, val / 0.18)) * max(0.0, min(1.0, (0.35 - val) / 0.35))
                highlight_w = max(0.0, min(1.0, (val - 0.50) / 0.50))
                val += shadow_w * st_c + highlight_w * ht_c
                if val > 0.75:
                    excess = (val - 0.75) / 0.25
                    val = 0.75 + 0.25 * (excess / (1.0 + excess))

                # Encode the same Rec.709 signal transfer as the reference path.
                val_disp = float(oetf_rec709(np.asarray(val)))
                lut[i, 0, c] = int(max(0.0, min(255.0, round(val_disp * 255.0))))

        self.lut = lut
        self.lut_base = lut_base

        # 2. Build 3x3 BGR Affine Saturation Matrix
        if abs(sat - 1.0) > 0.001:
            wb, wg, wr = 0.0722, 0.7152, 0.2126
            self.matrix = np.array([
                [wb * (1.0 - sat) + sat, wg * (1.0 - sat),       wr * (1.0 - sat)],
                [wb * (1.0 - sat),       wg * (1.0 - sat) + sat, wr * (1.0 - sat)],
                [wb * (1.0 - sat),       wg * (1.0 - sat),       wr * (1.0 - sat) + sat]
            ], dtype=np.float32)
        else:
            self.matrix = None

        # 3. Vignette Mask
        if vignette_amount > 0.01:
            cx, cy = self.width / 2.0, self.height / 2.0
            y_coords, x_coords = np.ogrid[:self.height, :self.width]
            norm_x = (x_coords - cx) / cx
            norm_y = (y_coords - cy) / cy
            radius = np.sqrt(norm_x**2 + norm_y**2)
            v_falloff = np.clip((radius - 0.5) / 0.8, 0.0, 1.0)
            v_mask = 1.0 - (vignette_amount * (v_falloff ** 2))
            v_mask = np.clip(v_mask, 0.0, 1.0).astype(np.float32)
            self.vignette_mask = np.dstack([v_mask, v_mask, v_mask])
        else:
            self.vignette_mask = None

        # Identity check (only if source is standard full-range Rec.709)
        is_standard_sdr = (source_profile is None) or (
            source_profile.color_range == ColorRange.FULL and
            source_profile.transfer == ColorTransfer.BT709
        )
        if (
            is_standard_sdr
            and abs(contrast - 1.0) < 0.001
            and abs(sat - 1.0) < 0.001
            and abs(gamma - 1.0) < 0.001
            and abs(exposure) < 0.001
            and input_black == 0.0
            and input_white == 1.0
            and b_scale == 1.0
            and g_scale == 1.0
            and r_scale == 1.0
            and vignette_amount <= 0.01
        ):
            self.is_identity = True

    def process_bgr(self, frame_bgr: np.ndarray) -> np.ndarray:
        if self._curated_profile is not None:
            # Identical full-precision math at all sizes and on every render backend.
            return get_color_engine().grade_frame_full(frame_bgr, self._curated_profile, self._curated_cube)
        if hasattr(self, '_full_profile') and self._full_profile.input_profile.primaries in (ColorPrimaries.BT601_PAL, ColorPrimaries.BT601_NTSC):
            # A cross-channel primary conversion cannot be represented by the
            # legacy independent-channel 1D acceleration tables.
            return get_color_engine().grade_frame_full(frame_bgr, self._full_profile)
        """Process a single 1080x1920 BGR frame with SIMD acceleration."""
        if self.is_identity:
            return frame_bgr

        if (
            self.has_split_tone
            and (frame_bgr.shape[0] * frame_bgr.shape[1] <= 65536)
            and hasattr(self, "_full_profile")
        ):
            return get_color_engine().grade_frame_full(frame_bgr, self._full_profile)
        else:
            out = cv2.LUT(frame_bgr, self.lut)

        if self.matrix is not None:
            out = cv2.transform(out, self.matrix)
        if self.vignette_mask is not None:
            out = (out.astype(np.float32) * self.vignette_mask).astype(np.uint8)
        return out

    # Method alias for consistency across callers
    process_frame = process_bgr


# ============================================================================
# 6. GLOBAL SINGLETON & FACTORY HELPERS
# ============================================================================

_DEFAULT_ENGINE = None

def get_color_engine() -> UniversalColorEngine:
    global _DEFAULT_ENGINE
    if _DEFAULT_ENGINE is None:
        _DEFAULT_ENGINE = UniversalColorEngine()
    return _DEFAULT_ENGINE

def apply_color_grade(
    image: Union[Image.Image, np.ndarray],
    profile_name: str = "cinematic_warm",
    protect_skin_tones: bool = True
) -> Union[Image.Image, np.ndarray]:
    """Helper to grade an image with calibrated look."""
    is_pil = isinstance(image, Image.Image)
    if is_pil:
        bgr = np.array(image.convert("RGB"))[..., ::-1]
    else:
        bgr = image

    grade_profile = ColorGradeProfile(
        creative_look=profile_name,
        skin_protection=protect_skin_tones
    )
    graded_bgr = get_color_engine().grade_frame_full(bgr, grade_profile)

    if is_pil:
        return Image.fromarray(graded_bgr[..., ::-1])
    return graded_bgr

def create_fast_color_processor(
    config_or_profile: Union[str, Dict[str, Any], ColorGradeProfile] = "cinematic_warm",
    source_profile: Optional[ColorSourceProfile] = None,
    width: int = 1080,
    height: int = 1920
) -> FastColorGradeProcessor:
    return FastColorGradeProcessor(config_or_profile, source_profile=source_profile, width=width, height=height)

# Backward compatibility alias
ColorGradingEngine = UniversalColorEngine
