"""Managed media path resolution for canonical timeline I/O."""

from __future__ import annotations

import os


def _inside(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([os.path.abspath(path), os.path.abspath(root)]) == os.path.abspath(root)
    except ValueError:
        return False


def canonical_media_roots() -> list[str]:
    roots = ["uploads", "input_videos", "input", "assets", "background music", "output_videos", "data/dev_sfx_library", "data/masking_evidence"]
    configured = os.environ.get("NEPTUNE_MEDIA_ROOTS", "")
    roots.extend(item for item in configured.split(os.pathsep) if item)
    return [os.path.abspath(root) for root in roots]


def resolve_canonical_media(uri: str) -> str:
    normalized = str(uri or "").replace("\\", "/")
    if not normalized or os.path.isabs(normalized) or ".." in normalized.split("/"):
        raise ValueError(f"Canonical media reference is not a managed relative path: {uri}")
    roots = canonical_media_roots()
    direct = os.path.abspath(normalized)
    candidates = [direct]
    if "/" not in normalized:
        candidates.extend(os.path.join(root, normalized) for root in roots)
    for candidate in candidates:
        if any(_inside(candidate, root) for root in roots) and os.path.exists(candidate):
            return candidate
    raise FileNotFoundError(f"Canonical media is outside managed roots or missing: {uri}")
