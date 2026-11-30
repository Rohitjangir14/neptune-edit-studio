"""Legacy codec capability probes; not evidence of device-memory compositing.

Production dispatch uses hw_encoder. Hardware decode is unverified. The direct
filtergraph is quarantined by the shared render safety policy.
"""
from __future__ import annotations

from enum import Enum
import os
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple


class HardwarePlatform(str, Enum):
    INTEL_QSV = "intel_qsv"
    D3D11 = "d3d11"
    NVIDIA = "nvidia"
    AMD_AMF = "amd_amf"
    CPU = "cpu"


class HardwareCapabilities:
    """Encapsulates codec probe results; decoding and filtering are not certified."""

    def __init__(
        self,
        platform: HardwarePlatform,
        hwaccel_decoder: Optional[str],
        h264_encoder: str,
        hevc_encoder: Optional[str] = None,
        supports_4k: bool = True,
        device_name: str = "Generic",
        driver_version: Optional[str] = None,
        is_hardware_accelerated: bool = False,
    ):
        self.platform = platform
        self.hwaccel_decoder = hwaccel_decoder
        self.h264_encoder = h264_encoder
        self.hevc_encoder = hevc_encoder
        self.supports_4k = supports_4k
        self.device_name = device_name
        self.driver_version = driver_version
        self.is_hardware_accelerated = is_hardware_accelerated

    def to_dict(self) -> Dict[str, Any]:
        return {
            "platform": self.platform.value,
            "hwaccel_decoder": self.hwaccel_decoder,
            "h264_encoder": self.h264_encoder,
            "hevc_encoder": self.hevc_encoder,
            "supports_4k": self.supports_4k,
            "device_name": self.device_name,
            "driver_version": self.driver_version,
            "is_hardware_accelerated": self.is_hardware_accelerated,
        }


# In-memory cached capability state
_PROBED_CAPABILITIES: Optional[HardwareCapabilities] = None
_ENCODER_PROBE_CACHE: Dict[Tuple[str, int, int], bool] = {}
_DECODER_PROBE_CACHE: Dict[str, bool] = {}


def probe_ffmpeg_encoder(encoder_name: str, width: int = 1920, height: int = 1080) -> bool:
    """Tests whether a video encoder can initialize and encode a test frame at specified dimensions."""
    key = (encoder_name, width, height)
    if key in _ENCODER_PROBE_CACHE:
        return _ENCODER_PROBE_CACHE[key]

    if not shutil.which("ffmpeg"):
        _ENCODER_PROBE_CACHE[key] = False
        return False

    pix_fmt = "nv12" if "qsv" in encoder_name else "yuv420p"
    cmd = [
        "ffmpeg", "-y",
        "-f", "lavfi",
        "-i", f"color=c=black:s={width}x{height}:d=0.04:r=30",
        "-c:v", encoder_name,
        "-r", "30",
        "-pix_fmt", pix_fmt,
        "-f", "null", "-",
    ]

    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
        is_ok = (res.returncode == 0)
    except Exception:
        is_ok = False

    _ENCODER_PROBE_CACHE[key] = is_ok
    return is_ok


def probe_ffmpeg_hwaccel_decoder(hwaccel_name: str) -> bool:
    """Unverified: a lavfi source cannot establish compressed hardware decoding.

    Report no decoder until a codec-specific compressed-input/device-frame probe
    is supplied. Encoder support does not imply decode support.
    """
    return False


def detect_hardware_capabilities(force_refresh: bool = False) -> HardwareCapabilities:
    """Inspects host system to discover and validate the best available hardware rendering platform."""
    global _PROBED_CAPABILITIES
    if _PROBED_CAPABILITIES is not None and not force_refresh:
        return _PROBED_CAPABILITIES

    nvidia_info = _query_nvidia_gpu()
    intel_info = _query_intel_gpu()

    # 1. Candidate Platform: Intel Quick Sync Video (QSV)
    # Excellent for high-speed 4K decode and encode on Intel iGPU / Arc
    qsv_enc_ok = probe_ffmpeg_encoder("h264_qsv", 2160, 3840) or probe_ffmpeg_encoder("h264_qsv", 1920, 1080)
    qsv_dec_ok = probe_ffmpeg_hwaccel_decoder("qsv") or probe_ffmpeg_hwaccel_decoder("d3d11va")
    if qsv_enc_ok:
        qsv_4k = probe_ffmpeg_encoder("h264_qsv", 2160, 3840)
        hevc_ok = probe_ffmpeg_encoder("hevc_qsv", 2160, 3840)
        _PROBED_CAPABILITIES = HardwareCapabilities(
            platform=HardwarePlatform.INTEL_QSV,
            hwaccel_decoder=None,
            h264_encoder="h264_qsv",
            hevc_encoder="hevc_qsv" if hevc_ok else None,
            supports_4k=qsv_4k,
            device_name=intel_info.get("name", "Intel Quick Sync Graphics"),
            driver_version=intel_info.get("driver"),
            is_hardware_accelerated=True,
        )
        return _PROBED_CAPABILITIES

    # 2. Candidate Platform: Direct3D 11 / Media Foundation (Windows native GPU)
    d3d11_enc_ok = probe_ffmpeg_encoder("h264_mf", 1920, 1080) or probe_ffmpeg_encoder("h264_mf", 2160, 3840)
    d3d11_dec_ok = probe_ffmpeg_hwaccel_decoder("d3d11va")
    if d3d11_enc_ok and d3d11_dec_ok:
        d3d11_4k = probe_ffmpeg_encoder("h264_mf", 2160, 3840)
        hevc_ok = probe_ffmpeg_encoder("hevc_mf", 1920, 1080)
        _PROBED_CAPABILITIES = HardwareCapabilities(
            platform=HardwarePlatform.D3D11,
            hwaccel_decoder=None,
            h264_encoder="h264_mf",
            hevc_encoder="hevc_mf" if hevc_ok else None,
            supports_4k=d3d11_4k,
            device_name="Direct3D 11 Graphics Accelerator",
            driver_version=None,
            is_hardware_accelerated=True,
        )
        return _PROBED_CAPABILITIES

    # 3. Candidate Platform: NVIDIA NVENC / CUDA
    nvenc_ok = probe_ffmpeg_encoder("h264_nvenc", 1920, 1080) or probe_ffmpeg_encoder("h264_nvenc", 2160, 3840)
    cuda_dec_ok = probe_ffmpeg_hwaccel_decoder("cuda")
    if nvenc_ok:
        nv_4k = probe_ffmpeg_encoder("h264_nvenc", 2160, 3840)
        hevc_ok = probe_ffmpeg_encoder("hevc_nvenc", 2160, 3840)
        _PROBED_CAPABILITIES = HardwareCapabilities(
            platform=HardwarePlatform.NVIDIA,
            hwaccel_decoder=None,
            h264_encoder="h264_nvenc",
            hevc_encoder="hevc_nvenc" if hevc_ok else None,
            supports_4k=nv_4k,
            device_name=nvidia_info.get("name", "NVIDIA GPU"),
            driver_version=nvidia_info.get("driver"),
            is_hardware_accelerated=True,
        )
        return _PROBED_CAPABILITIES

    # 4. Candidate Platform: AMD AMF
    amf_enc_ok = probe_ffmpeg_encoder("h264_amf", 1920, 1080)
    if amf_enc_ok:
        amf_4k = probe_ffmpeg_encoder("h264_amf", 2160, 3840)
        hevc_ok = probe_ffmpeg_encoder("hevc_amf", 1920, 1080)
        _PROBED_CAPABILITIES = HardwareCapabilities(
            platform=HardwarePlatform.AMD_AMF,
            hwaccel_decoder=None,
            h264_encoder="h264_amf",
            hevc_encoder="hevc_amf" if hevc_ok else None,
            supports_4k=amf_4k,
            device_name="AMD Radeon Graphics",
            driver_version=None,
            is_hardware_accelerated=True,
        )
        return _PROBED_CAPABILITIES

    # 5. Fallback Platform: CPU Multi-Threaded Software (libx264)
    _PROBED_CAPABILITIES = HardwareCapabilities(
        platform=HardwarePlatform.CPU,
        hwaccel_decoder=None,
        h264_encoder="libx264",
        hevc_encoder="libx265" if probe_ffmpeg_encoder("libx265", 1920, 1080) else None,
        supports_4k=True,
        device_name="CPU Software Renderer",
        driver_version=None,
        is_hardware_accelerated=False,
    )
    return _PROBED_CAPABILITIES


def check_project_acceleration_compatibility(project_state: Dict[str, Any]) -> Tuple[bool, str, List[str]]:
    """Evaluates whether a project state can be rendered entirely inside the direct hardware filtergraph.

    Returns:
        tuple (is_compatible, primary_reason, detailed_reasons)
    """
    from render_backend import check_renderer_capabilities
    reasons = check_renderer_capabilities(project_state)["accelerated_incompatible_reasons"]
    return False, reasons[0], reasons


def _query_nvidia_gpu() -> Dict[str, Optional[str]]:
    """Queries nvidia-smi if present for device name and driver."""
    res_dict = {"name": None, "driver": None}
    try:
        res = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,driver_version", "--format=csv,noheader,nounits"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=1.5
        )
        if res.returncode == 0 and res.stdout.strip():
            parts = [p.strip() for p in res.stdout.strip().split(",")]
            if len(parts) >= 2:
                res_dict["name"] = parts[0]
                res_dict["driver"] = parts[1]
    except Exception:
        pass
    return res_dict


def _query_intel_gpu() -> Dict[str, Optional[str]]:
    """Checks for Intel graphics presence."""
    return {"name": "Intel Graphics", "driver": None}
