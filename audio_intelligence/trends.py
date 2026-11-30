"""Dated, scoped evidence; popularity is never an editorial quality score."""
from datetime import datetime, timezone, timedelta
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class TrendObservation(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    recording_id: str
    platform: str
    region: str
    observed_at: datetime
    expires_at: datetime
    source_url: str
    status: Literal['fresh_emerging', 'current_strong', 'mainstream', 'saturated_overused', 'dated']
    evidence: str = Field(min_length=20)
    basis: Literal['growth', 'sustained_usage', 'broad_adoption', 'saturation', 'decline']

    @model_validator(mode='after')
    def validate_evidence(self):
        if not self.source_url.startswith('https://'):
            raise ValueError('Evidence requires an HTTPS source')
        if self.observed_at.tzinfo is None or self.expires_at.tzinfo is None:
            raise ValueError('Evidence dates must include timezone')
        if not self.observed_at < self.expires_at <= self.observed_at + timedelta(days=14):
            raise ValueError('Song observations expire within 14 days; refresh instead of perpetuating a trend')
        expected = dict(fresh_emerging='growth', current_strong='sustained_usage', mainstream='broad_adoption', saturated_overused='saturation', dated='decline')
        if expected[self.status] != self.basis:
            raise ValueError('Currentness requires corresponding evidence, not popularity alone')
        return self


def currentness(recording_id, observations, platform, region, now=None):
    now = now or datetime.now(timezone.utc)
    usable = [o for o in observations if o.recording_id == recording_id and o.platform == platform
              and o.region == region and o.observed_at <= now < o.expires_at]
    if not usable:
        return {'status': 'unknown', 'reason': 'No fresh song evidence for this platform and region', 'bonus': 0.0}
    latest = max(o.observed_at for o in usable)
    newest = [o for o in usable if o.observed_at == latest]
    if len({o.status for o in newest}) != 1:
        return {'status': 'unknown', 'reason': 'Conflicting current observations', 'bonus': 0.0}
    observation = sorted(newest, key=lambda o:o.source_url)[0]
    bonus = dict(fresh_emerging=.06, current_strong=.04, mainstream=0., saturated_overused=-.05, dated=-.04)
    return {**observation.model_dump(mode='json'), 'bonus': bonus[observation.status]}
