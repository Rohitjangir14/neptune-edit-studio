"""Content-addressed catalog declarations. No network acquisition or inferred licenses."""
import json
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from editing_core.provenance import content_sha256
from editing_core.media import resolve_canonical_media


class MusicCandidate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    recording_id: str = Field(min_length=1)
    title: str
    uri: str | None = None
    content_sha256: str | None = None
    rights: Literal['user_supplied', 'reference', 'owned_cleared', 'platform_cleared', 'recommendation_only', 'external_license_required']
    permission: str = ''
    source_url: str = ''
    platform: str = ''
    regions: list[str] = Field(default_factory=list)

    def render_rights(self, usage):
        if self.rights == 'reference' and usage == 'internal_development':
            return {'status':'reference', 'source':self.source_url, 'scope':'Internal reference listening only'}
        if self.rights in ('owned_cleared', 'user_supplied') and self.permission.strip():
            return {'status':'owned' if self.rights == 'owned_cleared' else 'user_supplied',
                    'source':self.source_url, 'scope':self.permission}
        return None


def load_catalog(path='data/music_selection/catalog.json'):
    file = Path(path)
    entries = json.loads(file.read_text(encoding='utf-8-sig')).get('candidates', []) if file.exists() else []
    return [MusicCandidate.model_validate(entry) for entry in entries]


def verified_path(candidate):
    if not candidate.uri or not candidate.content_sha256:
        raise ValueError('Raw media and its registered content hash are required')
    path = resolve_canonical_media(candidate.uri)
    if content_sha256(path) != candidate.content_sha256:
        raise ValueError('Catalog media changed; re-register its identity and permission')
    return path
