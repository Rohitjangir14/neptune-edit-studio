"""Explicit canonical timeline schema migration boundary."""

from __future__ import annotations

import copy

CURRENT_TIMELINE_SCHEMA = "1.0.0"


class UnsupportedTimelineSchema(ValueError):
    pass


def migrate_timeline_dict(payload: dict) -> dict:
    """Return a migrated copy or fail loudly for an unknown future schema."""
    value = copy.deepcopy(payload)
    version = str(value.get("schema_version", "1.0.0"))
    if version == CURRENT_TIMELINE_SCHEMA:
        return value
    raise UnsupportedTimelineSchema(
        f"Canonical timeline schema {version} is not supported by this engine (current: {CURRENT_TIMELINE_SCHEMA})."
    )
