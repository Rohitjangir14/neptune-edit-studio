from __future__ import annotations

from .actions import ActionType
from .composition import advanced_composition_capabilities


def capability_registry() -> dict:
    core = {
        action.value: {
            "action_schema": True,
            "action_engine": True,
            "validation": True,
            "preview": True,
            "cpu_export": True,
            "gpu_compositor": False,
            "export": True,
            "notes": "Deterministic canonical timeline action",
        } for action in ActionType
    }
    core[ActionType.SET_TRANSFORM.value]["notes"] = "Static transform per canonical clip segment; interpolation metadata is preserved"
    core[ActionType.MOVE_CLIP.value]["notes"] = "Primary video and legacy audio reject overlap; typed audio layers support editable overlaps"
    for action in (ActionType.REVISE_CAPTION_ALIGNMENT, ActionType.SPLIT_CAPTION, ActionType.MERGE_CAPTIONS):
        core[action.value]['notes'] = 'Explicit user caption edit; preserves source occurrence/bytes or legacy unbound status. No automatic alignment.'
    for action in (ActionType.UPDATE_CAPTION_ACCESSIBILITY,ActionType.ADD_SOUND_EVENT,ActionType.UPDATE_SOUND_EVENT):
        core[action.value]['notes']='Explicit human-reviewed speaker/language/sound annotation, mix/source evidence and shared presentation. No automatic diarization or sound detection.'
    try:
        import hw_encoder
        report = hw_encoder.get_status_report()
        hardware = {"available": bool(report.get("is_hardware_accelerated")),
                    "active_encoder": report.get("active_encoder", "libx264"),
                    "independent_of_compositing": True}
    except Exception as exc:
        hardware = {"available": False, "active_encoder": "libx264",
                    "independent_of_compositing": True, "detail": str(exc)}
    return {
        "timeline_schema": "1.0.0", "time_unit": "microseconds",
        "actions": core,
        "renderers": {
            "browser_preview": {"canonical_cuts": True, "transforms": True, "gaps": True},
            "cpu_hybrid_export": {"canonical_cuts": True, "transforms": True, "audio_cuts": True},
            "gpu_compositor": {"canonical_cuts": False, "fallback": "hybrid_or_cpu"},
        },
        "hardware_encoding": hardware,
        "advanced_composition": advanced_composition_capabilities(),
    }
