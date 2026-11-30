"""Production dispatch: shared canonical compositor, optionally GPU-assisted.

The separate legacy and accelerated filtergraphs are quarantined until their
saved-edit semantics and global frame-clock parity have been validated.
"""

import os
import sys
import hw_encoder
from render_safety import ACCELERATED_BLOCKER, GPU_BLOCKER

BACKEND_AUTO = "auto"
BACKEND_ACCELERATED = "accelerated"
BACKEND_GPU = "gpu"
BACKEND_HYBRID = "hybrid"
BACKEND_CPU = "cpu"

VALID_BACKENDS = [BACKEND_AUTO, BACKEND_ACCELERATED, BACKEND_GPU, BACKEND_HYBRID, BACKEND_CPU]

def check_renderer_capabilities(project_state: dict = None) -> dict:
    """
    Inspects project state to verify feature compatibility with rendering backends.
    Returns:
        dict with boolean flags for features present and whether GPU compositor can render them.
    """
    if not project_state or not isinstance(project_state, dict):
        return {
            "has_subtitles": False,
            "has_image_overlays": False,
            "has_video_overlays": False,
            "has_solid_overlays": False,
            "has_canonical_edits": False,
            "has_color_grading": False,
            "has_advanced_composition": False,
            "gpu_compositor_compatible": False,
            "accelerated_compatible": False,
            "incompatible_reasons": [GPU_BLOCKER],
            "accelerated_incompatible_reasons": [ACCELERATED_BLOCKER]
        }

    subs = project_state.get("subtitles", [])
    has_subtitles = bool(subs and len(subs) > 0)

    overlays = project_state.get("overlays", [])
    has_video_overlays = any(ov.get("type") == "video" for ov in overlays if isinstance(ov, dict))
    has_image_overlays = any(ov.get("type") in ("image", None) for ov in overlays if isinstance(ov, dict))
    has_solid_overlays = any(ov.get("type") == "solid_color" for ov in overlays if isinstance(ov, dict))
    cg = project_state.get("color_grading", {})
    has_color_grading = bool(isinstance(cg, dict) and (cg.get("enabled", False) or cg.get("curated", False)))
    has_canonical_edits = bool(project_state.get("canonical_timeline"))
    composition = (project_state.get("canonical_timeline") or {}).get("composition", {})
    has_advanced_composition = bool(composition.get("layers") or composition.get("tracks") or composition.get("derived_assets"))

    incompatible_reasons = [GPU_BLOCKER]
    if has_subtitles:
        incompatible_reasons.append("Project contains subtitle caption tracks (unsupported by GPU compositor).")
    if has_image_overlays:
        incompatible_reasons.append("Project contains B-roll image overlays (unsupported by GPU compositor).")
    if has_video_overlays:
        incompatible_reasons.append("Project contains B-roll video clips (unsupported by GPU compositor).")
    if has_solid_overlays:
        incompatible_reasons.append("Project contains solid color card overlays.")
    if has_canonical_edits:
        incompatible_reasons.append("Project contains canonical timeline edits (GPU compositor does not implement source-time remapping).")
    if has_color_grading:
        incompatible_reasons.append("Project contains Universal Color Engine grading (requires CPU/Hybrid precision pipeline).")
    if has_advanced_composition:
        incompatible_reasons.append("Project contains advanced composition layers/keyframes/masks (GPU compositor unsupported; CPU composition required).")

    gpu_compatible = (len(incompatible_reasons) == 0)

    # Accelerated timeline renderer supports canonical cuts, smart reframe, ambient blur, transforms, voice and BGM
    accel_incompat = [ACCELERATED_BLOCKER]
    if has_subtitles:
        accel_incompat.append("Project contains subtitle caption tracks (requires CPU overlay rendering).")
    if has_image_overlays or has_video_overlays:
        accel_incompat.append("Project contains B-roll visual overlays (requires multi-layer CPU compositing).")
    if has_solid_overlays:
        accel_incompat.append("Project contains solid color card overlays.")
    if has_color_grading:
        accel_incompat.append("Project contains Universal Color Engine grading (requires CPU precision pipeline).")
    if has_advanced_composition:
        accel_incompat.append("Project contains advanced composition layers/masks (requires CPU composition).")

    accelerated_compatible = (len(accel_incompat) == 0)

    return {
        "has_subtitles": has_subtitles,
        "has_image_overlays": has_image_overlays,
        "has_video_overlays": has_video_overlays,
        "has_solid_overlays": has_solid_overlays,
        "has_canonical_edits": has_canonical_edits,
        "has_color_grading": has_color_grading,
        "has_advanced_composition": has_advanced_composition,
        "gpu_compositor_compatible": gpu_compatible,
        "accelerated_compatible": accelerated_compatible,
        "incompatible_reasons": incompatible_reasons,
        "accelerated_incompatible_reasons": accel_incompat
    }

def resolve_render_backend(requested: str = BACKEND_AUTO, project_state: dict = None) -> tuple[str, str]:
    """
    Evaluates system capabilities and project state to select the optimal rendering backend.
    Never silently drops features.
    Returns:
        tuple (resolved_backend_name, plain_english_reason)
    """
    req = (requested or BACKEND_AUTO).lower().strip()
    if req not in VALID_BACKENDS:
        raise ValueError(f"Unknown render backend: {requested}")
    if req == BACKEND_CPU:
        return BACKEND_CPU, "CPU explicitly selected: shared compositor and libx264 encoding."
    hw_report = hw_encoder.get_status_report(exhaustive=False)
    caps = check_renderer_capabilities(project_state)
    reasons = caps["accelerated_incompatible_reasons"] if req == BACKEND_ACCELERATED else caps["incompatible_reasons"]
    prefix = "Accelerated fallback: " if req == BACKEND_ACCELERATED else "Production baseline: "
    if hw_report.get("is_hardware_accelerated", False):
        encoder = hw_report.get("active_encoder", "unknown")
        return BACKEND_HYBRID, prefix + f"shared canonical composition with hardware encoding ({encoder}); Runtime can admit exact GPU alpha composition. " + " ".join(reasons)
    return BACKEND_CPU, prefix + "shared CPU composition and libx264; no verified hardware encoder. " + " ".join(reasons)


def get_backend_diagnostics() -> dict:
    """Returns a full diagnostic status of available backends and hardware."""
    hw_report = hw_encoder.get_status_report()
    resolved_auto, reason = resolve_render_backend(BACKEND_AUTO)

    return {
        "auto_backend": resolved_auto,
        "auto_reason": reason,
        "available_backends": [
            {
                "id": BACKEND_AUTO,
                "name": f"Auto ({resolved_auto.upper()})",
                "is_default": True
            },
            {
                "id": BACKEND_GPU,
                "name": "GPU compositor (quarantined pending parity)",
                "supported": False
            },
            {
                "id": BACKEND_HYBRID,
                "name": "Hybrid (Canonical CPU + Admitted GPU Compute/Encode)",
                "supported": hw_report.get("is_hardware_accelerated", False)
            },
            {
                "id": BACKEND_CPU,
                "name": "CPU Software (libx264)",
                "supported": True
            }
        ],
        "hardware": hw_report,
        "hybrid_composition": {
            "implementation": "canonical_cpu_layers_with_optional_exact_opencl_alpha",
            "admission": "per_device_exact_parity_and_host_inclusive_speed",
            "default_pixel_policy": "CPU_fallback_without_dropping_layers",
            "execution_telemetry": "Runtime export report: composition",
        }
    }

if __name__ == "__main__":
    import json
    diag = get_backend_diagnostics()
    print(json.dumps(diag, indent=2))
