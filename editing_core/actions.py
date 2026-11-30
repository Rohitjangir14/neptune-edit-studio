from __future__ import annotations

import enum
import uuid
import time
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, model_validator

from core_contracts import TimeDomain


class ActionType(str, enum.Enum):
    SPLIT_CLIP = "SPLIT_CLIP"
    TRIM_CLIP_START = "TRIM_CLIP_START"
    TRIM_CLIP_END = "TRIM_CLIP_END"
    REMOVE_RANGE = "REMOVE_RANGE"
    MOVE_CLIP = "MOVE_CLIP"
    SET_SEQUENCE_COLOR = "SET_SEQUENCE_COLOR"
    SET_TRANSFORM = "SET_TRANSFORM"
    SET_TRANSITION = "SET_TRANSITION"
    RETIME_CLIP = "RETIME_CLIP"
    REPROFILE_RETIME_GROUP = "REPROFILE_RETIME_GROUP"
    REMOVE_TRANSITION = "REMOVE_TRANSITION"
    UNLOCK_TRANSITION = "UNLOCK_TRANSITION"
    ADD_CAPTION = "ADD_CAPTION"
    ADD_BROLL = "ADD_BROLL"
    UPDATE_CAPTION_STYLE = "UPDATE_CAPTION_STYLE"
    UPDATE_CAPTION_TEXT = "UPDATE_CAPTION_TEXT"
    REVISE_CAPTION_ALIGNMENT = "REVISE_CAPTION_ALIGNMENT"
    SPLIT_CAPTION = "SPLIT_CAPTION"
    MERGE_CAPTIONS = "MERGE_CAPTIONS"
    UPDATE_CAPTION_ACCESSIBILITY = "UPDATE_CAPTION_ACCESSIBILITY"
    ADD_SOUND_EVENT = "ADD_SOUND_EVENT"
    UPDATE_SOUND_EVENT = "UPDATE_SOUND_EVENT"
    UPDATE_OVERLAY = "UPDATE_OVERLAY"
    SET_AUDIO_LEVEL = "SET_AUDIO_LEVEL"
    ADD_AUDIO_ITEM = "ADD_AUDIO_ITEM"
    UPDATE_AUDIO_ITEM = "UPDATE_AUDIO_ITEM"
    SET_AUDIO_MIX = "SET_AUDIO_MIX"
    LOCK_TRACK = "LOCK_TRACK"
    UNLOCK_TRACK = "UNLOCK_TRACK"
    LOCK_ITEM = "LOCK_ITEM"
    UNLOCK_ITEM = "UNLOCK_ITEM"
    REMOVE_ITEM = "REMOVE_ITEM"
    UPDATE_PROJECT_SETTINGS = "UPDATE_PROJECT_SETTINGS"
    SET_OUTPUT_FORMAT = "SET_OUTPUT_FORMAT"
    CLEAR_UNUSED_MEDIA = "CLEAR_UNUSED_MEDIA"
    ADD_COMPOSITION_LAYER = "ADD_COMPOSITION_LAYER"
    UPDATE_COMPOSITION_LAYER = "UPDATE_COMPOSITION_LAYER"
    REMOVE_COMPOSITION_LAYER = "REMOVE_COMPOSITION_LAYER"
    ADD_SOURCE_CLIP = "ADD_SOURCE_CLIP"


class PlanOrigin(str, enum.Enum):
    USER = "user"
    RULE = "rule"
    TEMPLATE = "template"
    MODEL_ASSISTED = "model_assisted"
    REFERENCE_TEMPLATE = "reference_template"
    MIGRATION = "migration"


class ActionInterval(BaseModel):
    start_us: int = Field(ge=0)
    end_us: int = Field(ge=0)
    time_domain: TimeDomain = TimeDomain.OUTPUT_TIMELINE_TIME

    @model_validator(mode="after")
    def valid(self):
        if self.end_us <= self.start_us:
            raise ValueError("action interval must have positive duration")
        return self


class EditAction(BaseModel):
    action_id: str = Field(default_factory=lambda: f"act_{uuid.uuid4().hex[:12]}")
    action_type: ActionType
    target_ids: List[str] = Field(default_factory=list)
    interval: Optional[ActionInterval] = None
    time_us: Optional[int] = Field(default=None, ge=0)
    parameters: Dict[str, Any] = Field(default_factory=dict)
    origin: PlanOrigin = PlanOrigin.USER
    reason: str = ""
    priority: int = Field(default=100, ge=0, le=1000)
    preconditions: List[str] = Field(default_factory=list)
    confidence: Optional[float] = Field(default=None, ge=0, le=1)
    evidence: List[Dict[str, Any]] = Field(default_factory=list)
    created_at: float = Field(default_factory=time.time)
    metadata: Dict[str, Any] = Field(default_factory=dict)
    reversible: Dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def accept_shared_contract_action(cls, data):
        if not isinstance(data, dict):
            return data
        data = dict(data)
        raw_type = str(data.get("action_type", ""))
        mapping = {
            "split_clip": "SPLIT_CLIP", "ripple_delete": "REMOVE_RANGE",
            "set_caption_style": "UPDATE_CAPTION_STYLE", "add_caption": "ADD_CAPTION",
            "add_broll_overlay": "ADD_BROLL", "apply_punch_in": "SET_TRANSFORM",
            "set_audio_levels": "SET_AUDIO_LEVEL",
            "remove_caption": "REMOVE_ITEM", "remove_broll_overlay": "REMOVE_ITEM",
            "add_source_clip": "ADD_SOURCE_CLIP",
        }
        if raw_type == "trim_clip":
            edge = str(data.get("parameters", {}).get("edge", "end")).lower()
            data["action_type"] = "TRIM_CLIP_START" if edge == "start" else "TRIM_CLIP_END"
        elif raw_type in mapping:
            data["action_type"] = mapping[raw_type]
        old_interval = data.pop("time_interval", None)
        if old_interval and "interval" not in data:
            def to_us(value):
                return int(round(int(value.get("numerator", 0)) * 1_000_000 / int(value.get("denominator", 1))))
            data["interval"] = {
                "start_us": to_us(old_interval["start"]), "end_us": to_us(old_interval["end"]),
                "time_domain": old_interval.get("time_domain", data.pop("time_domain", "output_timeline_time")),
            }
        elif "time_domain" in data:
            data.pop("time_domain", None)
        return data


class EditPlan(BaseModel):
    plan_id: str = Field(default_factory=lambda: f"plan_{uuid.uuid4().hex[:12]}")
    contract_version: str = "1.0.0"
    project_id: str = "default_project"
    expected_revision: int = Field(ge=1)
    actions: List[EditAction]
    origin: PlanOrigin = PlanOrigin.USER
    required_capabilities: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    relevant_media_ids: List[str] = Field(default_factory=list)
    summary: str = ""
    evidence: List[Dict[str, Any]] = Field(default_factory=list)
    requires_user_approval: bool = True
    validation_status: str = "proposed"

    @model_validator(mode="before")
    @classmethod
    def accept_proposed_actions(cls, data):
        if isinstance(data, dict) and "actions" not in data and "proposed_actions" in data:
            data = dict(data)
            data["actions"] = data.pop("proposed_actions")
        return data

    @model_validator(mode="after")
    def unique_action_ids(self):
        ids = [action.action_id for action in self.actions]
        if len(ids) != len(set(ids)):
            raise ValueError("action_id values must be unique within a plan")
        return self


class CandidateEditAction(BaseModel):
    """Proposal-only candidate edit action generated by intelligence layers (e.g. pacing rules).
    
    Candidates preserve intelligence metadata and evidence. They must pass through the
    ProtectionPipeline before becoming part of an authoritative EditPlan.
    """
    candidate_id: str = Field(default_factory=lambda: f"cand_{uuid.uuid4().hex[:12]}")
    source_rule: str = Field(..., description="Stable rule identifier that proposed this candidate")
    action_type: ActionType
    interval: Optional[ActionInterval] = None
    time_us: Optional[int] = Field(default=None, ge=0)
    target_ids: List[str] = Field(default_factory=list)
    parameters: Dict[str, Any] = Field(default_factory=dict)
    expected_revision: Optional[int] = None
    origin: PlanOrigin = PlanOrigin.RULE
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    estimated_editorial_benefit: float = Field(default=0.5, ge=0.0, le=1.0)
    evidence: List[Dict[str, Any]] = Field(default_factory=list)
    explanation: str = ""
    required_capabilities: List[str] = Field(default_factory=list)
    provenance: Dict[str, Any] = Field(default_factory=dict)
    metadata: Dict[str, Any] = Field(default_factory=dict)

    @property
    def action_id(self) -> str:
        return self.candidate_id

    @property
    def reason(self) -> str:
        return self.explanation

    def to_edit_action(self) -> EditAction:
        """Converts candidate to a canonical EditAction for ProtectionPipeline validation."""
        meta = dict(self.metadata)
        meta.update({
            "source_rule": self.source_rule,
            "estimated_editorial_benefit": self.estimated_editorial_benefit,
            "required_capabilities": self.required_capabilities,
            "provenance": self.provenance,
            "expected_revision": self.expected_revision,
        })
        return EditAction(
            action_id=self.candidate_id,
            action_type=self.action_type,
            target_ids=self.target_ids,
            interval=self.interval,
            time_us=self.time_us,
            parameters=self.parameters,
            origin=self.origin,
            reason=self.explanation,
            priority=int(self.estimated_editorial_benefit * 1000),
            confidence=self.confidence,
            evidence=self.evidence,
            metadata=meta,
        )

    @classmethod
    def from_edit_action(cls, action: EditAction, *, source_rule: str,
                         estimated_editorial_benefit: float = 0.5,
                         explanation: str = "",
                         required_capabilities: Optional[List[str]] = None,
                         provenance: Optional[Dict[str, Any]] = None,
                         expected_revision: Optional[int] = None) -> CandidateEditAction:
        return cls(
            candidate_id=action.action_id,
            source_rule=source_rule,
            action_type=action.action_type,
            interval=action.interval,
            time_us=action.time_us,
            target_ids=action.target_ids,
            parameters=action.parameters,
            expected_revision=expected_revision,
            origin=action.origin,
            confidence=action.confidence if action.confidence is not None else 1.0,
            estimated_editorial_benefit=estimated_editorial_benefit,
            evidence=action.evidence,
            explanation=explanation or action.reason,
            required_capabilities=required_capabilities or [],
            provenance=provenance or {},
            metadata=action.metadata,
        )
