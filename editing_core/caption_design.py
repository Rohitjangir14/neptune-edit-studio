"""Versioned caption design snapshots; reuse Type shaping and canonical actions.

Project defaults never alter an existing caption implicitly. Each rendered
caption owns its snapshot, so changing a brand cannot bypass item/track locks.
"""
from __future__ import annotations

import copy
import re
from typing import Literal
import numpy as np
from pydantic import Field, StrictInt, model_validator

from typography_intelligence.contracts import Strict, Box, Typography
from typography_intelligence.rendering import layout, shape
from .adapters import legacy_state_to_timeline
from .actions import EditAction, EditPlan
from .caption_editing import validate_caption_binding
from .provenance import object_sha256
from .caption_motion import CaptionMotion

KEY = 'caption_design_v1'


def luminance(rgb):
    values = np.asarray(rgb, dtype=float) / 255
    linear = np.where(values <= .04045, values / 12.92, ((values + .055) / 1.055) ** 2.4)
    return linear @ np.array([.2126, .7152, .0722])
MODES = {
    'clean_professional': {'label': 'Clean Professional', 'size': .043, 'weight': 600, 'opacity': .90, 'tracking': 0.0},
    'expressive_creator': {'label': 'Expressive Creator', 'size': .049, 'weight': 750, 'opacity': .90, 'tracking': 0.0},
    'cinematic_minimal': {'label': 'Cinematic Minimal', 'size': .035, 'weight': 500, 'opacity': .86, 'tracking': .008},
}


class Brand(Strict):
    name: str = Field(default='Neptune', min_length=1, max_length=120)
    caption_font: Literal['inter', 'playfair', 'noto_devanagari'] = 'inter'
    display_font: Literal['inter', 'playfair', 'noto_devanagari'] = 'playfair'
    foreground: tuple[StrictInt, StrictInt, StrictInt] = (245, 245, 245)
    accent: tuple[StrictInt, StrictInt, StrictInt] = (245, 200, 66)
    background: tuple[StrictInt, StrictInt, StrictInt] = (14, 18, 26)

    @model_validator(mode='after')
    def valid_colors(self):
        if not self.name.strip():
            raise ValueError('Choose a non-empty brand name')
        if any(not 0 <= c <= 255 for color in (self.foreground, self.accent, self.background) for c in color):
            raise ValueError('Brand colors must be 8-bit RGB values')
        return self


class CaptionDesign(Strict):
    version: Literal['caption-design-v1'] = 'caption-design-v1'
    mode: Literal['clean_professional', 'expressive_creator', 'cinematic_minimal'] = 'clean_professional'
    brand: Brand = Field(default_factory=Brand)
    intensity: float = Field(default=.35, ge=0, le=1)
    size: float = Field(default=.043, ge=.025, le=.08)
    box: Box = Field(default_factory=lambda: Box(x=.10, y=.66, width=.80, height=.18))
    safe_box: Box = Field(default_factory=lambda: Box(x=.06, y=.12, width=.88, height=.76))
    safe_profile: Literal['customer-review-v1'] = 'customer-review-v1'
    manual_layout: bool = False
    emphasis_word: StrictInt | None = Field(default=None, ge=0, le=199)
    words_sha256: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    motion: CaptionMotion | None = None

    @model_validator(mode='before')
    @classmethod
    def mode_defaults(cls, data):
        if isinstance(data, dict) and 'size' not in data and data.get('mode') in MODES:
            return {**data, 'size': MODES[data['mode']]['size']}
        return data

    @model_validator(mode='after')
    def valid_design(self):
        b, s = self.box, self.safe_box
        if b.x < s.x or b.y < s.y or b.x + b.width > s.x + s.width + 1e-9 or b.y + b.height > s.y + s.height + 1e-9:
            raise ValueError('Caption box must fit the reviewed safe area')
        if (self.emphasis_word is None) != (self.words_sha256 is None):
            raise ValueError('Emphasis requires both a reviewed word and its exact word-record fingerprint')
        if self.mode != 'expressive_creator' and self.emphasis_word is not None:
            raise ValueError('Word emphasis is available only in Expressive Creator')
        if self.motion is not None and self.emphasis_word is not None:
            raise ValueError('Choose either the caption motion template or single-word emphasis')
        if (self.motion is None or self.motion.support=='panel') and min(contrast_floor(self)) < 4.5:
            raise ValueError('Choose foreground/accent/support colors with a contrast floor of at least 4.5:1')
        return self


def contrast_floor(design):
    """Diagnostic contrast at full caption opacity, over all bounded backgrounds."""
    opacity = MODES[design.mode]['opacity']
    support = np.array(design.brand.background, dtype=float)
    low = float(luminance(support * opacity))
    high = float(luminance(support * opacity + 255 * (1 - opacity)))
    colors = [design.brand.foreground]
    if design.mode == 'expressive_creator':
        colors.extend([design.brand.accent, accent_color(design)])
    result = []
    for color in colors:
        value = float(luminance(np.array(color, dtype=float)))
        result.append(1.0 if low <= value <= high else min((max(value, b) + .05) / (min(value, b) + .05) for b in (low, high)))
    return result


def accent_color(design):
    return tuple(round(a * design.intensity + b * (1 - design.intensity)) for a, b in zip(design.brand.accent, design.brand.foreground))


def word_fingerprint(item):
    return object_sha256([word.model_dump(mode='json') for word in item.words])


def emphasis_status(item, design):
    if design.emphasis_word is None:
        return 'none'
    if design.words_sha256 != word_fingerprint(item) or design.emphasis_word >= len(item.words):
        return 'stale'
    bound = item.metadata.get('caption_source_v1')
    manual = item.metadata.get('caption_alignment_review_v1', {}).get('verifier') == 'explicit_user'
    return 'reviewed' if bound or manual else 'timing_unverified'


def typography(item, design, *, force_devanagari=False):
    devanagari = force_devanagari or bool(re.search('[\u0900-\u097f]', item.text))
    font = 'noto_devanagari' if devanagari else (
        design.brand.display_font if design.mode == 'cinematic_minimal' else design.brand.caption_font)
    return Typography(text=item.text, purpose='spoken_caption', language='hi' if devanagari else 'en',
                      font=font, size=design.size, weight=MODES[design.mode]['weight'], color=design.brand.foreground,
                      tracking=MODES[design.mode]['tracking'], box=design.box, motion={'kind': 'still'})


def geometry(item, design, width, height, *, force_devanagari=False):
    spec = typography(item, design, force_devanagari=force_devanagari)
    words, size = layout(spec, width * 2, height * 2)
    # Recover the exact Type baseline from each shaped word's bearing. Mixed
    # ascenders/Devanagari marks must not be mistaken for additional lines.
    baselines = {y - shape(word, spec.font, size, round(spec.weight), round(spec.tracking, 4))[2]
                 for word, _, _, y in words}
    line_count = len(baselines)
    if line_count > 2:
        raise ValueError('Caption needs more than two shaped lines; split it or adjust the layout')
    if not words:
        raise ValueError('Caption has no visible glyphs')
    x0 = min(x for _, _, x, _ in words) / 2; y0 = min(y for _, _, _, y in words) / 2
    x1 = max(x + mask.width for _, mask, x, _ in words) / 2
    y1 = max(y + mask.height for _, mask, _, y in words) / 2
    pad = max(3, round(size / 2 * .30))
    bounds = (int(x0) - pad, int(y0) - pad, round(x1) + pad, round(y1) + pad)
    safe = design.safe_box
    if bounds[0] < safe.x * width or bounds[1] < safe.y * height or bounds[2] > (safe.x + safe.width) * width or bounds[3] > (safe.y + safe.height) * height:
        raise ValueError('Shaped caption/support extends beyond the reviewed safe area')
    return spec, words, bounds, line_count


def validate_timeline(timeline):
    defaults = timeline.project_settings.get(KEY)
    if defaults is not None:
        CaptionDesign.model_validate(defaults)
    library = timeline.project_settings.get('caption_brands_v1', {})
    if not isinstance(library, dict) or len(library) > 20:
        raise ValueError('Keep at most 20 named project brand identities')
    for name, brand in library.items():
        if not isinstance(name, str) or not name.strip() or len(name) > 120:
            raise ValueError('Invalid caption brand name')
        Brand.model_validate(brand)
    for track in timeline.tracks:
        if track.kind == 'caption':
            for item in track.items:
                if KEY in item.style:
                    design=CaptionDesign.model_validate(item.style[KEY])
                    if design.motion is not None:
                        from .caption_motion import validate_binding
                        validate_binding(timeline,item,design.motion)


def design_plan(state, raw_design, *, emphasis=None, preserve_manual_layout=True, save_brand=True, save_defaults=True, caption_ids=None):
    design = CaptionDesign.model_validate(raw_design)
    if design.emphasis_word is not None:
        raise ValueError('Project defaults cannot refer to a particular caption word')
    if design.motion is not None and design.motion.words_sha256 is not None:
        raise ValueError('Motion defaults cannot refer to a particular caption word fingerprint')
    timeline = legacy_state_to_timeline(state)
    track = timeline.track('caption')
    if caption_ids is not None and (not caption_ids or len(set(caption_ids)) != len(caption_ids) or set(caption_ids) - {i.item_id for i in track.items}):
        raise ValueError('Select distinct actual primary caption identities')
    from .caption_annotations import kind
    enabled = sorted([item for item in track.items if item.enabled and not track.muted and kind(item)!='sound_event'], key=lambda item: item.timeline_start_us)
    if any(a.timeline_end_us > b.timeline_start_us for a, b in zip(enabled, enabled[1:])):
        raise ValueError('Resolve overlapping caption phrases before applying a shared design')
    emphasis = emphasis or {}
    if set(emphasis) - {i.item_id for i in track.items}:
        raise ValueError('Emphasis references a different caption track or missing item')
    actions, skipped = [], []
    from .rendering import output_dimensions
    width, height = output_dimensions(timeline, state)
    for item in track.items:
        if caption_ids is not None and item.item_id not in caption_ids:
            continue
        if track.locked or item.locked or track.muted or not item.enabled:
            skipped.append(item.item_id); continue
        per_item = design.model_dump(mode='json')
        old = item.style.get(KEY)
        if old and preserve_manual_layout and old.get('manual_layout'):
            per_item.update(box=copy.deepcopy(old['box']), size=old['size'], manual_layout=True)
        selected = emphasis.get(item.item_id)
        if selected is not None:
            if type(selected) is not int or selected < 0 or selected >= len(item.words):
                raise ValueError('Choose an actual timed word for emphasis')
            if not any(c.isalnum() for c in item.words[selected].word):
                raise ValueError('Choose a meaningful word rather than punctuation for emphasis')
            from substile.src.text_core import join_words_for_display
            if join_words_for_display([word.word for word in item.words]) != item.text:
                raise ValueError('Review the caption text/word correspondence before synchronized emphasis')
            per_item.update(emphasis_word=selected, words_sha256=word_fingerprint(item))
        if design.motion is not None:
            from .caption_motion import TIMED,validate_binding
            if design.motion.kind in TIMED:per_item['motion']['words_sha256']=word_fingerprint(item)
        current = CaptionDesign.model_validate(per_item)
        validate_caption_binding(timeline, item)
        if current.motion is not None:validate_binding(timeline,item,current.motion)
        if emphasis_status(item, current) == 'timing_unverified':
            raise ValueError('Verify legacy word times in the alignment editor before adding synchronized emphasis')
        geometry(item, current, width, height)
        actions.append(EditAction(action_type='UPDATE_CAPTION_STYLE', target_ids=[item.item_id],
            parameters={'style': {KEY: current.model_dump(mode='json')}}, origin='user', reason='Reviewed caption mode/brand snapshot'))
    count = len(actions)
    settings = {KEY: design.model_dump(mode='json')} if save_defaults else {}
    if save_brand:
        brands = copy.deepcopy(timeline.project_settings.get('caption_brands_v1', {}))
        brands[design.brand.name] = design.brand.model_dump(mode='json'); settings['caption_brands_v1'] = brands
    if settings:
        actions.append(EditAction(action_type='UPDATE_PROJECT_SETTINGS', parameters=settings, origin='user', reason='Save future-caption defaults and reusable project brand'))
    return EditPlan(expected_revision=state['revision'], origin='user', actions=actions, summary=f'Apply {MODES[design.mode]["label"]} to {count} unlocked captions'), skipped
