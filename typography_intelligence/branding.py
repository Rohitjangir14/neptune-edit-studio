"""Shared caption/Type brand snapshots; explicit reviewed style edits only."""
from __future__ import annotations

import copy
from typing import Literal
from pydantic import Field, model_validator
from .contracts import Strict, Typography
from editing_core.caption_design import Brand
from editing_core.adapters import legacy_state_to_timeline, timeline_to_legacy_state
from editing_core.actions import EditAction, EditPlan
from editing_core.engine import EditEngine
from editing_core.models import CanonicalTimeline
from editing_core.caption_quality import inspect_text
from editing_core.provenance import object_sha256

KEY = 'typography_brand_v1'


class BrandUse(Strict):
    font_role: Literal['display', 'caption'] = 'display'
    ink: Literal['foreground', 'accent'] = 'foreground'
    paragraphs: Literal['preserve_custom', 'use_brand'] = 'preserve_custom'
    supports: Literal['preserve_custom', 'use_brand'] = 'preserve_custom'


class BrandSnapshot(Strict):
    version: Literal['typography-brand-v1'] = 'typography-brand-v1'
    brand: Brand
    brand_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    use: BrandUse = Field(default_factory=BrandUse)

    @model_validator(mode='after')
    def identity(self):
        if self.brand_sha256 != object_sha256(self.brand.model_dump(mode='json')):
            raise ValueError('Brand snapshot fingerprint does not match its values')
        return self


def _font(text, language, brand, role):
    # Match the shipped Type glyph contract rather than silently lose Hindi.
    if language == 'hi' or any('\u0900' <= char <= '\u097f' for char in text):
        return 'noto_devanagari'
    return brand.display_font if role == 'display' else brand.caption_font


def styled(spec, brand, use):
    raw = spec.model_dump(mode='json')
    raw['font'] = _font(spec.text, spec.language, brand, use.font_role)
    raw['color'] = list(getattr(brand, use.ink))
    if use.paragraphs == 'use_brand':
        paragraphs = spec.text.split('\n')
        for row in raw['paragraph_styles']:
            row['font'] = _font(paragraphs[row['paragraph']], spec.language, brand, use.font_role)
            row['color'] = list(getattr(brand, use.ink))
    if use.supports == 'use_brand':
        for row in raw['graphics']:
            row['color'] = list(brand.background if row['kind'] == 'panel' else brand.accent)
    return Typography.model_validate(raw)


def snapshot_status(layer, brands):
    if KEY not in layer.content:
        return {'style': 'no_snapshot', 'library': 'not_bound'}
    snapshot = BrandSnapshot.model_validate(layer.content[KEY])
    spec = Typography.model_validate(layer.content['typography_v1'])
    current = styled(spec, snapshot.brand, snapshot.use)
    saved = brands.get(snapshot.brand.name)
    return {'style': 'snapshot_matches' if current == spec else 'manual_override',
        'library': 'unavailable' if saved is None else
            'current' if object_sha256(Brand.model_validate(saved).model_dump(mode='json')) == snapshot.brand_sha256 else 'changed',
        'brand_name': snapshot.brand.name, 'brand_sha256': snapshot.brand_sha256,
        'note': 'Saved layer values remain authoritative; library changes never restyle it automatically.'}


def options(state):
    timeline = legacy_state_to_timeline(state)
    brands = timeline.project_settings.get('caption_brands_v1', {})
    return {'revision': state['revision'],
        'brands': [{'brand': Brand.model_validate(raw).model_dump(mode='json'),
                    'sha256': object_sha256(Brand.model_validate(raw).model_dump(mode='json'))}
                   for _, raw in sorted(brands.items())],
        'layers': [{'id': layer.layer_id, 'locked': layer.locked, 'enabled': layer.enabled,
                    'text': layer.content['typography_v1']['text'], 'status': snapshot_status(layer, brands)}
                   for layer in timeline.composition.layers if 'typography_v1' in layer.content]}


def brand_plan(state, brand_name, expected_sha256, target_ids, use):
    timeline = legacy_state_to_timeline(state)
    brands = timeline.project_settings.get('caption_brands_v1', {})
    if brand_name not in brands:
        raise ValueError('Save this brand in caption review before using it for Type')
    brand = Brand.model_validate(brands[brand_name])
    digest = object_sha256(brand.model_dump(mode='json'))
    if digest != expected_sha256:
        raise ValueError('Saved brand changed; refresh and review its current values')
    if not target_ids or len(target_ids) > 20 or len(set(target_ids)) != len(target_ids):
        raise ValueError('Select 1–20 distinct creative Type layers explicitly')
    use = BrandUse.model_validate(use)
    snapshot = BrandSnapshot(brand=brand, brand_sha256=digest, use=use)
    actions, summaries = [], []
    for identity in target_ids:
        try:
            layer = timeline.composition.layer(identity)
        except StopIteration as exc:
            raise ValueError('Selected Type layer no longer exists') from exc
        if layer.locked or not layer.enabled or 'typography_v1' not in layer.content:
            raise ValueError('Choose enabled, unlocked creative Type layers')
        spec = Typography.model_validate(layer.content['typography_v1'])
        updated = styled(spec, brand, use)
        content = copy.deepcopy(layer.content)
        content.update(typography_v1=updated.model_dump(mode='json'), **{KEY: snapshot.model_dump(mode='json')})
        actions.append(EditAction(action_type='UPDATE_COMPOSITION_LAYER', target_ids=[identity], origin='user',
            parameters={'changes': {'content': content}},
            reason='Explicit reviewed use of the shared saved caption/Type brand snapshot'))
        summaries.append({'id': identity, 'text': spec.text, 'old_font': spec.font, 'new_font': updated.font,
            'old_color': list(spec.color), 'new_color': list(updated.color),
            'paragraph_customizations_retained': use.paragraphs == 'preserve_custom' and bool(spec.paragraph_styles),
            'support_customizations_retained': use.supports == 'preserve_custom' and bool(spec.graphics),
            'script_font_required': updated.font != (brand.display_font if use.font_role == 'display' else brand.caption_font)})
    plan = EditPlan(expected_revision=state['revision'], origin='user', actions=actions,
        summary=f'Reviewed shared brand {brand.name} for {len(target_ids)} selected Type layers')
    dry = EditEngine().dry_run(state, plan)
    if not dry['valid']:
        raise ValueError('Canonical editor rejected the brand proposal; no project changed')
    candidate = CanonicalTimeline.model_validate(dry['timeline'])
    review = inspect_text(timeline_to_legacy_state(candidate, state))
    if any(issue['target_id'] in target_ids and issue['severity'] == 'error' for issue in review['issues']):
        raise ValueError('The proposed font does not fit the native text layout; adjust layout explicitly before applying')
    return {'plan': plan.model_dump(mode='json'), 'brand': snapshot.model_dump(mode='json'),
        'changes': summaries, 'text_review': review, 'applied': False,
        'limits': ['Shared font/ink snapshot; copy, word cues, lyric proof, times, layout, sizes, weights and motion are retained.',
            'Paragraph and graphic colors/fonts change only when their explicit options are selected.',
            'Hindi uses bundled Devanagari coverage when the requested Latin brand font cannot represent it.',
            'Native layout review and a sampled preview do not certify moving-picture contrast, readability or accessibility.',
            'This restyles existing selected Type; new editorial copy still needs the existing grounding/design-review workflow.']}, candidate
