"""Local, licensed, validated presets. Disabled assets remain renderable by hash."""
from functools import lru_cache
from pathlib import Path
import hashlib
import json
import os
import re
import shutil
import tempfile
from typing import Dict, List, Optional
import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator
from .cube_lut import CubeLUT

LIBRARY_ROOT = Path(__file__).parent / 'color_presets'


class PresetMetadata(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    preset_id: str = Field(pattern=r'^[a-z][a-z0-9_]{0,63}$')
    display_name: str = Field(min_length=1, max_length=100)
    category: str = Field(min_length=1)
    family: Optional[str] = None
    strength_class: Optional[str] = Field(default=None, pattern='^(SUBTLE|MEDIUM|STRONG|STYLIZED)$')
    moods: List[str] = Field(default_factory=list)
    genres: List[str] = Field(default_factory=list)
    subjects: List[str] = Field(default_factory=list)
    lut_file: str = 'look.cube'
    description: str = Field(min_length=1)
    best_for: List[str]
    avoid_when: List[str]
    preferred_subjects: List[str]
    character: Dict[str, str]
    min_intensity: float = Field(ge=0, le=1)
    default_intensity: float = Field(ge=0, le=1)
    max_intensity: float = Field(ge=0, le=1)
    skin_safe: bool
    highlight_aggression: str = Field(pattern='^(low|moderate|high)$')
    red_aggression: str = Field(pattern='^(low|moderate|high)$')
    version: str = Field(min_length=1)
    enabled: bool = True
    license_source: str = Field(min_length=1)
    license_verified: bool
    reference_asset: bool = False
    library_role: str = Field(default='v1_reference', pattern='^(v1_reference|v2_evaluation|licensed_curated|production_curated)$')
    stylization: str = Field(default='subtle', pattern='^(subtle|moderate|strong)$')
    search_intensities: List[float] = Field(default_factory=list, max_length=8)
    replace_or_supplement_with_licensed: bool = False
    # A creative LUT consumes this explicit, normalized display space.
    input_primaries: str = 'bt709'
    input_transfer: str = 'bt709'
    temperature_character: str = 'neutral'
    contrast_character: str = 'balanced'
    saturation_character: str = 'balanced'
    skin_behavior: str = 'protected'
    highlight_behavior: str = 'controlled'
    shadow_behavior: str = 'textured'
    red_behavior: str = 'controlled'
    green_behavior: str = 'controlled'
    preferred_source_conditions: List[str] = Field(default_factory=list)
    autonomous_min_intensity: float = Field(default=.80, ge=0, le=1)
    autonomous_max_intensity: float = Field(default=1., ge=0, le=1)
    license: Optional[str] = None
    source: Optional[str] = None
    hash: Optional[str] = Field(default=None, pattern=r'^[0-9a-f]{64}$')
    preview_file: Optional[str] = None

    @model_validator(mode='after')
    def validate_preset(self):
        if self.family is None:
            self.family = self.category.upper()
        if self.strength_class is None:
            self.strength_class = {'subtle':'SUBTLE','moderate':'MEDIUM','strong':'STRONG'}[self.stylization]
        if not self.subjects:
            self.subjects = list(self.preferred_subjects)
        if self.license is None:
            self.license = self.license_source
        if self.source is None:
            self.source = self.license_source
        if self.lut_file != 'look.cube':
            raise ValueError('LUT must be named look.cube within its preset folder')
        if not self.min_intensity <= self.default_intensity <= self.max_intensity:
            raise ValueError('Expected min <= default <= max intensity')
        if any(not self.min_intensity <= value <= self.max_intensity for value in self.search_intensities):
            raise ValueError('Search intensities must stay within preset bounds')
        if self.search_intensities != sorted(set(self.search_intensities)):
            raise ValueError('Search intensities must be unique and ascending')
        if not self.license_verified:
            raise ValueError('Manual license verification is required before import')
        if not self.autonomous_min_intensity <= self.autonomous_max_intensity:
            raise ValueError('Expected autonomous min <= max intensity')
        if self.library_role == 'production_curated':
            required = (self.moods, self.genres, self.best_for,
                        self.preferred_source_conditions, self.hash, self.preview_file)
            if any(not value for value in required):
                raise ValueError('Production presets require complete discovery, provenance, hash and preview metadata')
        from core_contracts import ColorPrimaries, ColorTransfer
        ColorPrimaries(self.input_primaries)
        ColorTransfer(self.input_transfer)
        if self.input_primaries == 'unspecified' or self.input_transfer in ('unspecified', 'apple_log'):
            raise ValueError('Creative LUT requires an explicit normalized display space')
        return self


@lru_cache(maxsize=32)
def _load_cached(path, mtime_ns, size):
    return CubeLUT.load(path)


class PresetLibrary:
    def __init__(self, root=LIBRARY_ROOT):
        self.root = Path(root).resolve()

    def _folder(self, preset_id):
        if not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', preset_id):
            raise ValueError('Invalid preset id')
        folder = self.root / preset_id
        if folder.resolve().parent != self.root:
            raise ValueError('Preset escapes library root')
        return folder

    def inspect(self, preset_id):
        folder = self._folder(preset_id)
        meta = PresetMetadata.model_validate_json((folder / 'preset.json').read_text('utf-8'))
        if meta.preset_id != preset_id:
            raise ValueError('Preset id does not match directory')
        path = folder / meta.lut_file
        if path.resolve().parent != folder.resolve():
            raise ValueError('LUT escapes preset folder')
        stat = path.stat()
        lut = _load_cached(str(path), stat.st_mtime_ns, stat.st_size)
        if meta.hash and meta.hash != lut.sha256:
            raise ValueError('Preset metadata hash does not match LUT content')
        if meta.preview_file:
            preview = folder / meta.preview_file
            if preview.resolve().parent != folder.resolve() or not preview.is_file():
                raise ValueError('Preset preview is missing or escapes preset folder')
        return meta, lut

    def production_quality_report(self):
        entries = list(self.discover(False,roles=('production_curated',)))
        distinct = self.distinctness_report(roles=('production_curated',), intensity=1.,
                                            redundant_threshold=.012)
        return {'valid': not distinct['redundant_pairs'], 'preset_count': len(entries),
                'families': sorted({meta.family for meta, _ in entries}),
                'licensed_external': sum(meta.source != 'Neptune Edit Studio' for meta, _ in entries),
                'neptune_authored': sum(meta.source == 'Neptune Edit Studio' for meta, _ in entries),
                'distinctness': distinct}

    def discover(self, enabled_only=True, roles=None):
        result = []
        for path in sorted(self.root.glob('*/preset.json')):
            if path.parent.name.startswith('.'): continue
            if roles is not None:
                meta = PresetMetadata.model_validate_json(path.read_text('utf-8'))
                if meta.library_role not in roles or (enabled_only and not meta.enabled):
                    continue
            meta, lut = self.inspect(path.parent.name)  # invalid installations fail visibly
            if not enabled_only or meta.enabled:
                result.append((meta, lut))
        return result

    def distinctness_report(self, *, roles=('v2_evaluation', 'licensed_curated'), intensity=.65,
                            redundant_threshold=.018):
        """Compare creative deltas on a deterministic RGB chart.

        Distance is RMS RGB difference between two transformed charts. This is a
        useful redundancy screen, not a claim about subjective visual quality.
        """
        axis = np.linspace(0, 1, 11, dtype=np.float32)
        chart = np.stack(np.meshgrid(axis, axis, axis, indexing='ij'), axis=-1)
        entries = [(meta, lut) for meta, lut in self.discover(roles=roles)
                   if meta.library_role in roles]
        rendered = {meta.preset_id: lut.apply(chart, intensity) for meta, lut in entries}
        pairs = []
        for index, (left, _) in enumerate(entries):
            for right, _ in entries[index + 1:]:
                distance = float(np.sqrt(np.mean(np.square(rendered[left.preset_id] -
                                                               rendered[right.preset_id]))))
                pairs.append({'left': left.preset_id, 'right': right.preset_id,
                              'distance': distance, 'redundant': distance < redundant_threshold})
        pairs.sort(key=lambda item: (item['distance'], item['left'], item['right']))
        return {'preset_count': len(entries), 'intensity': intensity,
                'redundant_threshold': redundant_threshold,
                'minimum_distance': pairs[0]['distance'] if pairs else None,
                'redundant_pairs': [item for item in pairs if item['redundant']],
                'pairs': pairs}

    @property
    def version(self):
        digest=hashlib.sha256()
        for metadata in sorted(self.root.glob('*/preset.json')):
            digest.update(metadata.relative_to(self.root).as_posix().encode())
            digest.update(metadata.read_bytes())
            cube=metadata.parent/'look.cube'
            if cube.is_file(): digest.update(cube.read_bytes())
        return digest.hexdigest()

    def set_enabled(self, preset_id, enabled):
        meta, _ = self.inspect(preset_id)
        data = meta.model_dump()
        data['enabled'] = bool(enabled)
        folder = self._folder(preset_id)
        fd, tmp = tempfile.mkstemp(dir=folder, suffix='.json.tmp')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as file:
                json.dump(data, file, indent=2)
            os.replace(tmp, folder / 'preset.json')
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def import_preset(self, cube_bytes, metadata):
        meta = PresetMetadata.model_validate(metadata)
        CubeLUT.from_bytes(cube_bytes)
        target = self._folder(meta.preset_id)
        self.root.mkdir(parents=True, exist_ok=True)
        if target.exists():
            raise ValueError('Preset already exists; import a new version under a new id')
        temporary = Path(tempfile.mkdtemp(prefix='.import-', dir=self.root))
        try:
            (temporary / 'look.cube').write_bytes(cube_bytes)
            (temporary / 'preset.json').write_text(meta.model_dump_json(indent=2), 'utf-8')
            temporary.rename(target)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
        return self.inspect(meta.preset_id)[0]


def resolve_selection(selection, output_profile, library=None):
    intensity = float(selection.get('intensity', 0))
    if not 0 <= intensity <= 1:
        raise ValueError('Invalid curated LUT intensity')
    if selection.get('preset_id') is None:
        if intensity != 0:
            raise ValueError('No LUT requires zero intensity')
        return None
    meta, lut = (library or PresetLibrary()).inspect(selection['preset_id'])
    if selection.get('sha256') != lut.sha256:
        raise ValueError('Selected LUT content changed; reselect explicitly')
    if (meta.input_transfer != output_profile.transfer.value or
            meta.input_primaries != output_profile.primaries.value):
        raise ValueError('Creative LUT does not match normalized output color space')
    return lut
