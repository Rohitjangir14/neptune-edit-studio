"""Reviewed sequence identity on the existing colour recipe and source evidence.

This records creative intent and explicit exceptions, not aesthetic acceptance.
It does not infer lighting, alter colour math or admit unsupported source formats.
"""
from typing import Literal

from pydantic import Field
from color_vnext.contracts import Strict, Creative
from color_vnext.look_contracts import LookDevelopment
from editing_core.provenance import object_sha256


class ColorIdentity(Strict):
    version: Literal['sequence-color-identity-1'] = 'sequence-color-identity-1'
    name: str = Field(min_length=3, max_length=100)
    palette: str = Field(min_length=20, max_length=1500)
    contrast: str = Field(min_length=20, max_length=1000)
    subject_policy: str = Field(min_length=20, max_length=1500)
    hero_image_id: str = Field(min_length=1, max_length=200)
    reviewed: Literal[True]
    look_sha256: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')


def exceptions_for(shot):
    """Technical balance may differ freely; creative departures need explanation."""
    if shot.color is None:
        return ['preserved_existing_grade']
    departures = []
    if shot.shared_amount != 1:
        departures.append('reduced_shared_participation')
    development = shot.color.development
    if development is not None and development.amount > 0:
        if any(x != y for x, y in development.curve.knots):
            departures.append('shot_curve_replaces_shared_curve')
        if development.hue_relations or any(
            getattr(getattr(development, zone), axis) != 0
            for zone in ('shadows', 'midtones', 'highlights')
            for axis in ('a', 'b', 'chroma', 'density')
        ):
            departures.append('shot_palette_adaptation')
    if shot.color.creative.model_dump(exclude={'reason'}) != Creative().model_dump(exclude={'reason'}):
        departures.append('shot_creative_controls')
    if shot.color.finishing.bloom > 0:
        departures.append('shot_highlight_bloom')
    return departures


def validate_identity(proposal):
    if proposal.progression is not None:
        if proposal.color_identity is None or proposal.shared_look is None:
            raise ValueError('Sequence progression requires a reviewed shared colour identity')
        if any(shot.color is not None and not shot.inherit_shared for shot in proposal.shots):
            raise ValueError('Sequence progression requires explicit shared-look inheritance on participating shots')
    for shot in proposal.shots:
        if shot.inherit_shared and shot.color is not None:
            if proposal.shared_look is None or proposal.shared_look.amount == 0:
                raise ValueError('Shared-look inheritance requires an active shared look')
            if shot.color.development is not None or shot.color.finishing.bloom or shot.color.creative.model_dump(exclude={'reason'}) != Creative().model_dump(exclude={'reason'}):
                raise ValueError('Shared-look inheritance retains technical balance only; review creative departures separately')
    identity = proposal.color_identity
    if identity is None:
        return
    if proposal.shared_look is None or proposal.shared_look.amount == 0:
        raise ValueError('A sequence identity requires an active shared look')
    if len({shot.clip_id for shot in proposal.shots}) != len(proposal.shots):
        raise ValueError('Duplicate shot colour identity decisions')
    digest = object_sha256(proposal.shared_look.model_dump(mode='json'))
    if identity.look_sha256 is not None and identity.look_sha256 != digest:
        raise ValueError('Colour identity recipe changed; review the updated shared look')
    for shot in proposal.shots:
        if exceptions_for(shot) and len(shot.color_exception.strip()) < 20:
            raise ValueError('Every preserved shot or creative departure needs an explicit colour exception of at least20characters')


def bind_identity(proposal, clips, images, media):
    """Bind an already validated proposal to its current sequence and evidence."""
    identity = proposal.color_identity
    if identity is None:
        return None
    validate_identity(proposal)
    enabled = {cid for cid, clip in clips.items() if clip.enabled}
    if enabled - {shot.clip_id for shot in proposal.shots}:
        raise ValueError('A sequence colour identity requires a decision for every enabled shot')
    for shot in proposal.shots:
        if shot.clip_id not in clips or any(
            images.get(iid, {}).get('clip_id') != shot.clip_id for iid in shot.image_ids
        ):
            raise ValueError('Colour identity decisions require exact shot image evidence')
    hero = images.get(identity.hero_image_id)
    if not hero or hero.get('clip_id') not in enabled:
        raise ValueError('Colour identity hero must be current image evidence from an enabled shot')
    if not any(identity.hero_image_id in shot.image_ids for shot in proposal.shots):
        raise ValueError('Colour identity hero must be cited in its shot decision')
    source = media[clips[hero['clip_id']].media_id]
    value = identity.model_dump(mode='json')
    value.update(look_sha256=object_sha256(proposal.shared_look.model_dump(mode='json')),
                 hero_image_sha256=hero['sha256'], hero_source_sha256=source.fingerprint,
                 clip_ids=sorted(enabled),
                 sources={cid: {'source_sha256': media[clips[cid].media_id].fingerprint,
                                'source_interval_us': [clips[cid].source_in_us, clips[cid].source_out_us]}
                          for cid in sorted(enabled)},
                 exceptions=[{'clip_id': shot.clip_id, 'departures': exceptions_for(shot),
                              'reason': shot.color_exception}
                             for shot in proposal.shots if exceptions_for(shot)],
                 acceptance='reviewed_direction_requires_rendered_sequence_acceptance')
    if proposal.progression is not None:
        value['progression_sha256']=object_sha256(proposal.progression.model_dump(mode='json'))
    return {**value, 'identity_sha256': object_sha256(value)}


def validate_binding(binding, shared_look):
    """Worker-side integrity check before attaching the identity to a grade."""
    value = dict(binding)
    digest = value.pop('identity_sha256')
    if digest != object_sha256(value):
        raise ValueError('Colour identity binding changed')
    look = LookDevelopment.model_validate(shared_look)
    if value['look_sha256'] != object_sha256(look.model_dump(mode='json')):
        raise ValueError('Bound colour identity recipe changed')
    return binding
