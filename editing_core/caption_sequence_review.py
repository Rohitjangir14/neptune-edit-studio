"""Evidence-bound section decisions using existing caption designs and Type review.

No recognition, semantic music inference, new render path or durable writer.
"""
from __future__ import annotations

import copy
from typing import Literal
from pydantic import Field, StrictBool, StrictInt, model_validator
from typography_intelligence.contracts import Strict, Box

KEY = 'caption_sequence_review_v1'
Mode = Literal['clean_professional', 'expressive_creator', 'cinematic_minimal']


class SequenceBrief(Strict):
    purpose: Literal['advertisement', 'creator', 'interview', 'narrative', 'other'] = 'advertisement'
    instructions: str = Field(default='', max_length=1500)
    audience: str = Field(default='General audience', min_length=1, max_length=160)
    platform: str = Field(default='Unspecified player', min_length=1, max_length=160)
    language: Literal['en', 'hi', 'hinglish'] = 'hinglish'
    accessible_rendition: StrictBool = True
    preferred_mode: Mode | None = None


class ProtectedRegion(Strict):
    kind: Literal['face', 'source_text', 'subject', 'payoff']
    box: Box


class SectionDecision(Strict):
    section_id: str = Field(min_length=1, max_length=80)
    treatment: Literal['needs_review', 'captions', 'creative_type', 'captions_and_type', 'no_new_text'] = 'needs_review'
    rationale: str = Field(min_length=10, max_length=800)
    audio_review: Literal['not_reviewed', 'speech_verified', 'no_dialogue_verified'] = 'not_reviewed'
    picture_reviewed: StrictBool = False
    caption_mode: Mode | None = None
    emphasis: dict[str, StrictInt] = Field(default_factory=dict, max_length=200)
    regions: list[ProtectedRegion] = Field(default_factory=list, max_length=12)
    approved_copy: str = Field(default='', max_length=400)
    copy_confirmed: StrictBool = False

    @model_validator(mode='after')
    def reviewed_choice(self):
        if self.treatment != 'needs_review' and (not self.picture_reviewed or self.audio_review == 'not_reviewed'):
            raise ValueError('Review picture and audio before choosing a section treatment')
        if self.treatment in ('creative_type', 'captions_and_type'):
            if not self.copy_confirmed or not self.approved_copy.strip():
                raise ValueError('Creative Type needs explicit customer-approved copy')
        elif self.approved_copy or self.copy_confirmed:
            raise ValueError('Approved copy belongs to a creative Type decision')
        if self.treatment == 'needs_review' and (self.caption_mode or self.emphasis):
            raise ValueError('Unreviewed sections cannot change caption design')
        if self.emphasis and self.caption_mode != 'expressive_creator':
            raise ValueError('Reviewed word emphasis requires Expressive Creator')
        return self


class SequenceRecord(Strict):
    version: Literal['caption-sequence-review-v1'] = 'caption-sequence-review-v1'
    reviewed_revision: StrictInt = Field(ge=1)
    evidence_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    content_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    media_sha256: dict[str, str] = Field(max_length=500)
    brief: SequenceBrief
    decisions: list[SectionDecision] = Field(min_length=1, max_length=201)

    @model_validator(mode='after')
    def unique_sections(self):
        if len({d.section_id for d in self.decisions}) != len(self.decisions):
            raise ValueError('Sequence sections must be distinct')
        if any(len(h) != 64 or any(c not in '0123456789abcdef' for c in h) for h in self.media_sha256.values()):
            raise ValueError('Invalid sequence source hash')
        return self


def content_binding(timeline):
    from .provenance import object_sha256
    raw = timeline.model_dump(mode='json')
    raw.pop('project_revision', None)
    raw['project_settings'].pop(KEY, None)
    return object_sha256(raw)


def validate_setting(timeline, raw, resolve):
    """The normal EditEngine settings action owns publication of this receipt."""
    from .provenance import content_sha256
    record = SequenceRecord.model_validate(raw)
    if record.reviewed_revision != timeline.project_revision or record.content_sha256 != content_binding(timeline):
        raise ValueError('Sequence review does not match the candidate timeline')
    actual = {key: content_sha256(resolve(asset.resolver_uri)) for key, asset in timeline.media.items()}
    if actual != record.media_sha256:
        raise ValueError('Sequence sources changed after review')


def prepare_review(state, runtime, brief):
    from .caption_annotations import kind
    from .provenance import object_sha256
    brief = SequenceBrief.model_validate(brief)
    snapshot = runtime.snapshot(state)
    timeline = snapshot['timeline']
    primary = timeline.track('video')
    clips = [i for i in primary.items if i.enabled and not primary.muted]
    if len(clips) > 100:
        raise ValueError('Review at most 100 primary clip occurrences at a time')
    if not timeline.duration_us:
        raise ValueError('A nonempty sequence is required')
    try:
        caption_track = timeline.track('caption')
        captions = [i for i in caption_track.items if i.enabled and not caption_track.muted]
    except KeyError:
        captions = []
    points = sorted({0, timeline.duration_us, *[p for i in clips for p in (i.timeline_start_us, i.timeline_end_us)]})
    if len(points) > 202:
        raise ValueError('Review at most 201 sequence sections')
    layers = [l for l in timeline.composition.layers if l.enabled and l.layer_type.value == 'TEXT_LAYER']
    modes = {'advertisement': 'clean_professional', 'interview': 'clean_professional',
             'creator': 'expressive_creator', 'narrative': 'cinematic_minimal', 'other': 'clean_professional'}
    preferred = brief.preferred_mode or timeline.project_settings.get('caption_design_v1', {}).get('mode') or modes[brief.purpose]
    sections = []
    for start, end in zip(points, points[1:]):
        active = [i for i in clips if i.timeline_start_us < end and i.timeline_end_us > start]
        speech = [i for i in captions if kind(i) != 'sound_event' and i.timeline_start_us < end and i.timeline_end_us > start]
        sounds = [i for i in captions if kind(i) == 'sound_event' and i.timeline_start_us < end and i.timeline_end_us > start]
        text = [l for l in layers if l.timeline_start_us < end and l.timeline_end_us > start]
        identity = 'section_' + object_sha256({'start_us': start, 'end_us': end, 'clips': [i.item_id for i in active]})[:24]
        reasons = ['Existing speech captions should remain faithful and readable.'] if speech else [
            'No enabled primary speech caption is present. This does not establish silence or absence of speech.']
        if text:
            reasons.append('Existing creative text is authoritative; review it before adding another overlay.')
        if state.get('heading', {}).get('enabled'):
            reasons.append('A brand heading is enabled; inspect its placement throughout this section.')
        if not active:
            reasons.append('This interval has no enabled primary clip; other timeline content may still be present.')
        if len(active) > 1:
            reasons.append('Multiple primary occurrences overlap; inspect the actual composite and audio mapping.')
        sections.append({'section_id': identity, 'start_us': start, 'end_us': end,
            'clip_ids': [i.item_id for i in active],
            'speech': [{'id': i.item_id, 'text': i.text, 'start_us': i.timeline_start_us, 'end_us': i.timeline_end_us,
                        'words': [w.model_dump(mode='json') for w in i.words], 'locked': bool(caption_track.locked or i.locked)} for i in speech],
            'sounds': [{'id': i.item_id, 'text': i.text} for i in sounds],
            'creative_layers': [{'id': l.layer_id, 'text': l.content.get('typography_v1', {}).get('text', l.content.get('text', '')),
                                 'locked': l.locked} for l in text],
            'suggested_treatment': 'captions' if speech else 'needs_review', 'suggested_mode': preferred,
            'reasons': reasons, 'unknowns': ['Picture semantics and audible dialogue require customer review.',
                'No music emotion, song identity, chorus, object tracking or platform-mask certification is inferred.']})
    signature = object_sha256({'state': state, 'media': snapshot['media'], 'brief': brief.model_dump(mode='json')})
    saved = timeline.project_settings.get(KEY)
    saved_status = 'none'
    if saved:
        record = SequenceRecord.model_validate(saved)
        saved_status = 'current' if record.content_sha256 == content_binding(timeline) and record.media_sha256 == {
            key: snapshot['media'][key] for key in timeline.media} else 'stale'
    if not runtime.valid_media(snapshot):
        raise ValueError('Sequence sources changed while preparing evidence')
    return {'version': 'caption-sequence-evidence-v1', 'project_revision': state['revision'],
        'evidence_sha256': signature, 'brief': brief.model_dump(mode='json'), 'sections': sections,
        'saved_review_status': saved_status, 'saved_review': saved,
        'note': 'Suggestions use timeline and customer intent, not automatic semantic understanding. Existing captions and Type are never removed.'}, snapshot


def plan_review(state, runtime, brief, decisions, evidence_sha256):
    from .actions import EditAction, EditPlan
    from .adapters import legacy_state_to_timeline, timeline_to_legacy_state
    from .caption_design import CaptionDesign, design_plan
    from .caption_quality import inspect_text
    from .engine import EditEngine
    from .models import CanonicalTimeline
    from .provenance import object_sha256
    evidence, snapshot = prepare_review(state, runtime, brief)
    if evidence['evidence_sha256'] != evidence_sha256:
        raise ValueError('Sequence evidence changed; prepare and review it again')
    parsed = [SectionDecision.model_validate(d) for d in decisions]
    by_id = {d.section_id: d for d in parsed}
    if len(by_id) != len(parsed) or set(by_id) != {s['section_id'] for s in evidence['sections']}:
        raise ValueError('Review every actual section exactly once')
    timeline = snapshot['timeline']
    assignments, handoffs, warnings = {}, [], []
    for section in evidence['sections']:
        choice = by_id[section['section_id']]
        spoken = section['speech']
        if choice.audio_review == 'no_dialogue_verified' and spoken:
            raise ValueError('Existing speech captions conflict with a no-dialogue assertion; resolve the transcript explicitly')
        if choice.treatment in ('captions', 'captions_and_type') and not spoken:
            raise ValueError('Generate or align actual speech before choosing captions for this section')
        if choice.treatment == 'creative_type' and spoken:
            raise ValueError('Choose captions and Type when speech captions are present')
        if set(choice.emphasis) - {i['id'] for i in spoken}:
            raise ValueError('Emphasis must reference actual speech in this section')
        if choice.treatment == 'needs_review':
            warnings.append({'section_id': choice.section_id, 'message': 'Section still needs picture/audio/editorial review.'})
        if choice.caption_mode and choice.treatment not in ('captions', 'captions_and_type'):
            raise ValueError('Caption mode changes require a reviewed caption treatment')
        for row in spoken:
            proposed = (choice.caption_mode, choice.emphasis.get(row['id']))
            if row['id'] in assignments and assignments[row['id']][0] != proposed:
                raise ValueError('A caption crosses sections; choose the same mode/emphasis for its whole phrase')
            assignments.setdefault(row['id'], (proposed, []))[1].extend(choice.regions)
        if choice.treatment in ('creative_type', 'captions_and_type'):
            handoffs.append({'section_id': choice.section_id, 'intervals': [[section['start_us'], section['end_us']]],
                'brief': f"{evidence['brief']['purpose']}; audience: {evidence['brief']['audience']}; platform: {evidence['brief']['platform']}. "
                         f"{evidence['brief']['instructions']}\nEditorial decision: {choice.rationale}\n"
                         'Preserve existing speech and creative text. Evaluate a no-text alternative; do not invent factual claims.',
                'language': evidence['brief']['language'], 'approved_copy': [choice.approved_copy],
                'regions': [r.model_dump(mode='json') for r in choice.regions],
                'status': 'pending_existing_type_review'})
    actions, skipped = [], []
    for identity, ((mode, emphasis), regions) in assignments.items():
        if mode is None:
            continue
        _, item = timeline.item(identity)
        raw_design = copy.deepcopy(item.style.get('caption_design_v1') or timeline.project_settings.get('caption_design_v1', {}))
        raw_design.update(mode=mode, emphasis_word=None, words_sha256=None)
        raw_design.pop('size', None)
        design = CaptionDesign.model_validate(raw_design)
        partial, omitted = design_plan(state, design.model_dump(mode='json'), caption_ids=[identity],
            emphasis={} if emphasis is None else {identity: emphasis}, save_brand=False, save_defaults=False)
        if not omitted:
            for action in partial.actions:
                actual = action.parameters['style']['caption_design_v1']['box']
                for region in regions:
                    b = region.box
                    if actual['x'] < b.x+b.width and actual['x']+actual['width'] > b.x and actual['y'] < b.y+b.height and actual['y']+actual['height'] > b.y:
                        raise ValueError('Caption support overlaps a reviewed protected region; adjust placement in caption design first')
        skipped.extend(omitted)
        actions.extend(partial.actions)
    for action in actions:
        action.action_id = 'seq_style_' + object_sha256({'targets': action.target_ids, 'parameters': action.parameters})[:24]
        action.created_at = 0
        action.reason = 'Customer-reviewed sequence caption treatment'
    engine = EditEngine()
    preliminary = EditPlan(plan_id='sequence-design-draft', expected_revision=state['revision'], actions=actions)
    dry = engine.dry_run(state, preliminary)
    if not dry['valid']:
        raise ValueError(str(dry['rejected_actions']))
    candidate = CanonicalTimeline.model_validate(dry['timeline'])
    record = SequenceRecord(reviewed_revision=state['revision'], evidence_sha256=evidence_sha256,
        content_sha256=content_binding(candidate), media_sha256={k: snapshot['media'][k] for k in timeline.media},
        brief=evidence['brief'], decisions=[by_id[s['section_id']] for s in evidence['sections']])
    actions.append(EditAction(action_id='seq_receipt_'+evidence_sha256[:24], action_type='UPDATE_PROJECT_SETTINGS',
        parameters={KEY: record.model_dump(mode='json')}, created_at=0, reason='Save customer-reviewed sequence decisions'))
    plan = EditPlan(plan_id='sequence_'+object_sha256({'evidence': evidence_sha256, 'decisions': record.model_dump(mode='json')})[:24],
        expected_revision=state['revision'], actions=actions, summary='Save reviewed sequence caption and typography decisions')
    final = engine.dry_run(state, plan)
    if not final['valid']:
        raise ValueError(str(final['rejected_actions']))
    candidate_state = timeline_to_legacy_state(CanonicalTimeline.model_validate(final['timeline']), state)
    if not runtime.valid_media(snapshot):
        raise ValueError('Sequence sources changed during planning')
    return {'plan': plan.model_dump(mode='json'), 'reviewed_plan_sha256': object_sha256(plan.model_dump(mode='json')),
        'applied': False, 'skipped_ids': sorted(set(skipped)), 'warnings': warnings, 'type_handoffs': handoffs,
        'text_review': inspect_text(candidate_state), 'note': 'Creative text remains pending its existing Type evidence/design gates. No speech words, clocks or existing Type are removed.'}, candidate_state
