"""Source-anchored automation survives split, trim, ripple and move unchanged."""
from typing import Literal
from pydantic import BaseModel, Field, ConfigDict, model_validator


class AudioRights(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["owned", "licensed", "user_supplied", "reference", "development_only", "unknown"] = "unknown"
    source: str = ""
    license_url: str = ""
    attribution: str = ""
    scope: str = ""


class GainPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    source_us: int = Field(ge=0)
    gain: float = Field(ge=0, le=4)


class AudioControls(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    version: str = "audio-v1"
    role: Literal["voice", "bgm", "ambience", "sfx"]
    gain_db: float = Field(default=0, ge=-96, le=24)
    envelope: list[GainPoint] = Field(default_factory=list, max_length=512)
    highpass_hz: float = Field(default=0, ge=0, le=1000)
    lowpass_hz: float = Field(default=0, ge=0, le=20000)
    pan: float = Field(default=0, ge=-1, le=1)

    @model_validator(mode="after")
    def valid_envelope(self):
        stamps = [point.source_us for point in self.envelope]
        if stamps != sorted(set(stamps)):
            raise ValueError("Envelope points must have unique ascending source timestamps")
        if self.lowpass_hz and self.lowpass_hz <= self.highpass_hz:
            raise ValueError("Lowpass must exceed highpass")
        return self


class AudioMixControls(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    version: str = "audio-v1"
    usage: Literal["production", "internal_development"] = "production"
    target_lufs: float = Field(default=-16, ge=-30, le=-10)
    true_peak_db: float = Field(default=-1.5, ge=-6, le=-1)
    loudness_range: float = Field(default=11, ge=5, le=20)
    normalize: bool = True
    policy: str = "music-audio-intelligence-v1"
