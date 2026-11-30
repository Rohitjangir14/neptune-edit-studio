"""Compile reviewed sequence finishing into Neptune's existing editable grades.

This is a Director adapter, not a new color processor or shot-matching model.
The caller verifies actual source/image bytes and supplies the probed profile.
Shared direction is adapted with declared per-shot participation. A nonidentity
shot curve overrides the shared curve; tonal/hue adjustments are combined into
one bounded, inspectable LookDevelopment. This is parameter composition, not an
assertion that two serial grading operators have been evaluated or averaged.
"""
from __future__ import annotations

import copy
import math

from core_contracts import ColorSourceProfile
from color_vnext.look_contracts import LookDevelopment, ToneCurve
from editing_core.actions import EditAction, PlanOrigin
from editing_core.models import MediaAsset, TimelineItem
from editing_core.provenance import object_sha256
from sequence_color.contracts import Grade

from .contracts import Actor
from .reel_contracts import ReelColor


POLICY = 'director-sequence-finishing-color-1'


def combine_look(shared_look=None, shot_look=None, shared_amount=1.0):
    """Return one existing look contract; reject unsafe combinations explicitly.

    A zero common amount disables only the shared contribution. It does not
    discard an independently authored shot treatment. Identity shot curves leave
    the common tone intact, which permits a shot-only foliage adjustment.
    No image statistics, frame adaptation, source names or demo IDs are used.
    """
    if not isinstance(shared_amount, (int, float)) or isinstance(shared_amount, bool) or not math.isfinite(shared_amount) or not 0 <= shared_amount <= 1:
        raise ValueError('Shared look participation must be finite and within 0..1')
    shared = LookDevelopment.model_validate(shared_look).model_copy(deep=True) if shared_look is not None else None
    shot = LookDevelopment.model_validate(shot_look).model_copy(deep=True) if shot_look is not None else None
    if shot is None:
        if shared is not None:
            shared.amount *= shared_amount
        return shared
    if shared is None or shared_amount == 0 or shared.amount == 0:
        return shot

    common_weight = shared.amount * shared_amount
    shot_weight = shot.amount
    use_shot_curve = shot_weight > 0 and any(x != y for x, y in shot.curve.knots)
    curve = shot.curve if use_shot_curve else shared.curve
    curve_weight = shot_weight if use_shot_curve else common_weight
    result = shot.model_dump(mode='json')
    result['amount'] = 1.0
    result['curve'] = ToneCurve(knots=[(x, x + (y - x) * curve_weight) for x, y in curve.knots]).model_dump(mode='json')
    for zone in ('shadows', 'midtones', 'highlights'):
        common = getattr(shared, zone)
        local = getattr(shot, zone)
        result[zone] = {axis: getattr(common, axis) * common_weight + getattr(local, axis) * shot_weight for axis in ('a', 'b', 'chroma', 'density')}
    relations = []
    for look, weight in ((shared, common_weight), (shot, shot_weight)):
        if weight == 0:
            continue
        for relation in look.hue_relations:
            value = relation.model_dump(mode='json')
            # target_hue is a fitting instruction, not an executed coordinate.
            # Keep the actual compiled shift; caller already reviewed its center.
            for axis in ('shift', 'chroma', 'lightness'):
                value[axis] *= weight
            relations.append(value)
    result['hue_relations'] = relations
    result['rationale'] = ('Shared direction: ' + shared.rationale + '\nShot adaptation: ' + shot.rationale)[:3000]
    # Model bounds and monotonicity remain authoritative. Never silently clamp a
    # requested look to hide that its combination exceeds the admitted controls.
    return LookDevelopment.model_validate(result)


def build_color_action(clip, asset, color, *, profile, source_sha256, actor,
                       image_ids, reason, shared_look=None, shared_amount=1.0,
                       group_id='', evidence=None, color_identity=None,
                       color_exception=''):
    """Create SET_SEQUENCE_COLOR, or None to preserve the current clip grade.

    Caller owns track locks, revision checks, source-byte validation, exact image
    identity and motion review. This adapter additionally protects clip/manual
    edits and keeps provenance distinct from human creative acceptance.
    """
    clip = TimelineItem.model_validate(clip)
    asset = MediaAsset.model_validate(asset)
    if clip.item_type != 'video' or clip.media_id != asset.media_id:
        raise ValueError('Finishing color requires the exact primary source clip')
    if source_sha256 != asset.fingerprint:
        raise ValueError('Finishing color source fingerprint changed')
    if color is None:
        return None
    if clip.locked:
        raise ValueError('Locked clip protects its current color')
    previous = clip.properties.get('sequence_color')
    if previous and previous.get('manual'):
        raise ValueError('Manual clip color is protected; explicitly review replacement in Studio')
    if previous and (previous.get('vnext') or {}).get('locals'):
        raise ValueError('Existing selective mask color is protected; preserve this shot or review local replacement in Studio')
    author = Actor.model_validate(actor)
    if not isinstance(reason, str) or len(reason.strip()) < 15:
        raise ValueError('Color finishing requires a substantive reviewed reason')
    if not isinstance(image_ids, list) or not image_ids or any(not isinstance(i, str) or not i for i in image_ids):
        raise ValueError('Color finishing requires exact inspected image citations')
    controls = ReelColor.model_validate(color).model_copy(deep=True)
    # ColorSourceProfile's default assumptions cannot hide unknown extra keys.
    if isinstance(profile, dict) and set(profile) - set(ColorSourceProfile.model_fields) - {'range'}:
        raise ValueError('Unknown finishing source profile fields')
    actual_profile = ColorSourceProfile.model_validate(profile)
    controls.technical.interpretation = 'reviewed_sdr_assumption' if controls.assumed_sdr else 'metadata_sdr'
    look = combine_look(shared_look, controls.development, shared_amount)
    supplied = controls.model_dump(mode='json')
    supplied.pop('assumed_sdr')
    supplied['development'] = look.model_dump(mode='json') if look is not None else None
    supplied['provenance'] = {
        'workflow': POLICY, 'actor': author.model_dump(mode='json'),
        'source_sha256': source_sha256, 'image_ids': list(image_ids),
        'source_interval_us': [clip.source_in_us, clip.source_out_us],
        'reason': reason, 'shared_look_participation': shared_amount,
        'shared_look_sha256': object_sha256(LookDevelopment.model_validate(shared_look).model_dump(mode='json')) if shared_look is not None else None,
        'prior_grade_sha256': object_sha256(previous) if previous else None,
        'acceptance': 'rendered_review_required_not_human_qualified',
        'composition': 'shot curve override and bounded tonal/hue parameter composition',
    }
    if color_identity is not None:
        from .color_identity import validate_binding
        from .finish_contracts import FinishShot
        from .color_identity import exceptions_for
        validate_binding(color_identity, shared_look)
        if clip.item_id not in color_identity['clip_ids']:
            raise ValueError('Clip is outside the bound sequence colour identity')
        if color_identity['sources'][clip.item_id] != {
            'source_sha256': source_sha256,
            'source_interval_us': [clip.source_in_us, clip.source_out_us],
        }:
            raise ValueError('Bound colour identity source interval changed')
        decision=FinishShot(clip_id=clip.item_id,image_ids=image_ids,reason=reason,
                            color=color,shared_amount=shared_amount,color_exception=color_exception)
        departures=exceptions_for(decision)
        if departures and len(color_exception.strip())<20:
            raise ValueError('Creative departure requires an explicit colour exception')
        expected=[entry for entry in color_identity['exceptions'] if entry['clip_id']==clip.item_id]
        actual=[{'clip_id':clip.item_id,'departures':departures,'reason':color_exception}] if departures else []
        if expected != actual:
            raise ValueError('Shot colour exception changed after identity review')
        supplied['provenance'].update(color_identity=copy.deepcopy(color_identity),
                                      color_exception=color_exception)
    grade = Grade(source_sha256=source_sha256, profile=actual_profile,
                  group_id=group_id, look='Reviewed coherent sequence direction',
                  evidence={**copy.deepcopy(evidence or {}), 'policy': POLICY},
                  vnext=supplied)
    return EditAction(action_type='SET_SEQUENCE_COLOR', target_ids=[clip.item_id],
                      parameters={'grade': grade.model_dump(mode='json')},
                      origin=PlanOrigin.USER if author.kind == 'human' else PlanOrigin.MODEL_ASSISTED,
                      reason=reason,
                      evidence=[{'actor': author.model_dump(mode='json'), 'image_ids': list(image_ids),
                                 'source_sha256': source_sha256}],
                      metadata={'creative_finishing_policy': POLICY})
