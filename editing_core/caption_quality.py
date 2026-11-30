"""Read-only final-timeline text checks; no recognition, retiming or project writes."""
from __future__ import annotations

import re

from .adapters import legacy_state_to_timeline, timeline_to_legacy_state
from .caption_editing import validate_caption_binding
from .rendering import output_dimensions

PROFILES = {
    'social_review': {'label': 'Social review (local policy)', 'min_us': 900000,
                      'max_us': 7000000, 'cps': 20, 'lines': 2, 'line_chars': None},
    'netflix_en_adult': {'label': 'Netflix English adult reading profile', 'min_us': 833334,
                         'max_us': 7000000, 'cps': 20, 'lines': 2, 'line_chars': 42},
    'netflix_en_children': {'label': 'Netflix English children reading profile', 'min_us': 833334,
                            'max_us': 7000000, 'cps': 17, 'lines': 2, 'line_chars': 42},
}


def rendered_caption_state(state, timeline):
    """Exactly the primary enabled caption projection used by native export."""
    projected = timeline_to_legacy_state(timeline, state)
    for kind, key in (('caption', 'subtitles'), ('overlay', 'overlays')):
        track = timeline.track(kind)
        enabled = {item.item_id for item in track.items if item.enabled and not track.muted}
        projected[key] = [item for item in projected[key] if item['id'] in enabled]
    return projected


def _issue(rows, code, message, *, severity='warning', **details):
    rows.append({'code': code, 'severity': severity, 'message': message, **details})


def _caption_geometry(item, global_style, width, height):
    """Measure the shipped legacy native contract without inventing shaped parity."""
    if 'caption_design_v1' in item.style:
        from .caption_design import CaptionDesign, geometry
        spec, words, bounds, _ = geometry(item, CaptionDesign.model_validate(item.style['caption_design_v1']), width, height)
        from typography_intelligence.rendering import shape
        size = max(8, round(spec.size * height * 2))
        lines = {}
        for text, mask, x, y in words:
            baseline = y - shape(text, spec.font, size, round(spec.weight), round(spec.tracking, 4))[2]
            lines.setdefault(baseline, []).append(text)
        return [' '.join(values) for _, values in sorted(lines.items())], [bounds]
    from PIL import Image, ImageDraw
    from export_engine import resolve_font, wrap_subtitle_text
    style = {**global_style, **item.style}
    font = resolve_font(style.get('font_family') or 'Georgia',
                        bold=style.get('bold', False), italic=style.get('italic', True),
                        size=style.get('font_size') or 95)
    text = item.text.strip()
    if style.get('uppercase'):
        text = text.upper()
    draw = ImageDraw.Draw(Image.new('L', (1, 1)))
    badge = style.get('active_badge') and item.words
    lines = [' '.join(w.word.upper() if style.get('uppercase') else w.word for w in item.words)] if badge else wrap_subtitle_text(draw, text, font, width - 160)
    y = style.get('position_y', 1050)
    size = getattr(font, 'size', 95)
    bounds = []
    for n, line in enumerate(lines):
        advance = draw.textlength(line, font=font)
        x = 80 if style.get('align') == 'left' else width - advance - 80 if style.get('align') == 'right' else (width - advance) // 2
        box = draw.textbbox((x, y + n * int(size * 1.25)), line, font=font)
        # Account conservatively for the active badge's support and glyph extent.
        if badge:
            box = (min(box[0], x - 20), min(box[1], y - size * .15 - 12),
                   max(box[2], x + advance + 20), max(box[3], y + size * .85 + 12))
        bounds.append(tuple(float(v) for v in box))
    return lines, bounds


def type_reading_requirement(spec):
    """Existing structural complete-message hold policy, shared by proposals."""
    return max(900000, len(spec.text.split()) * 240000)


def _type_hold(spec, duration_us, visible_us=None):
    visible_us = duration_us if visible_us is None else visible_us
    if spec.choreography:
        arrive = round(duration_us * max(p.phase.arrive for p in spec.choreography))
        depart = round(duration_us * min(p.phase.depart for p in spec.choreography))
        return max(0, min(visible_us, depart) - arrive)
    if spec.motion.kind == 'still':
        return min(duration_us, visible_us)
    enter = min(spec.motion.enter_us, round(duration_us * .25))
    leave = min(spec.motion.exit_us, round(duration_us * .15))
    if spec.motion.kind == 'word_reveal':
        gaps = max(0, len(spec.text.split()) - 1)
        enter += gaps * min(spec.motion.stagger_us, round(duration_us * .3 / max(1, gaps)))
    return max(0, min(visible_us, duration_us - leave) - enter)


def inspect_text(state, profile='social_review'):
    """Return advisory findings on the FINAL enabled graph, including authored text.

    No ASR, perceptual contrast, semantic regions or accessibility certification
    is inferred from this structural/geometry check.
    """
    if profile not in PROFILES:
        raise ValueError('Unknown caption reading profile')
    policy = PROFILES[profile]
    timeline = legacy_state_to_timeline(state)
    width, height = output_dimensions(timeline, state)
    rows, issues = [], []
    primary = timeline.track('caption').track_id
    for track in timeline.tracks:
        if track.kind != 'caption' or track.muted:
            continue
        for item in track.items:
            if not item.enabled:
                continue
            notes = []
            duration = min(timeline.duration_us, item.timeline_end_us) - item.timeline_start_us
            if track.track_id != primary:
                _issue(notes, 'caption_track_not_rendered', 'This caption track is retained but the current native postlayer renders only the primary track.', severity='error')
            try:
                proof = validate_caption_binding(timeline, item)
            except ValueError as exc:
                proof = None
                _issue(notes, 'caption_source_invalid', str(exc), severity='error')
            from .caption_annotations import KEY as ANNOTATION, kind, review_status
            if ANNOTATION in item.metadata and review_status(timeline,item)!='reviewed':
                _issue(notes,'caption_audio_review_stale','Speech/sound label review is stale after a text/audio change. Listen and review again.',severity='error')
            if proof is None and kind(item)!='sound_event':
                _issue(notes, 'timing_unverified', 'This caption has no verified source mapping; review it against the audio.')
            if not item.text.strip():
                _issue(notes, 'empty_caption', 'Caption text is empty.', severity='error')
            if duration < policy['min_us']:
                _issue(notes, 'caption_too_short', 'Caption duration is below the selected reading profile.', actual_us=duration, required_us=policy['min_us'])
            if duration > policy['max_us']:
                _issue(notes, 'caption_too_long', 'Caption duration exceeds the selected reading profile.', actual_us=duration, maximum_us=policy['max_us'])
            cps = len(item.text.replace('\n', ' ')) * 1e6 / max(1, duration)
            if cps > policy['cps']:
                _issue(notes, 'reading_speed', 'Caption exceeds the selected character-per-second limit.', cps=round(cps, 2), maximum_cps=policy['cps'])
            if any(w.start_us < item.timeline_start_us or w.end_us > item.timeline_end_us or w.end_us < w.start_us for w in item.words):
                _issue(notes, 'word_outside_caption', 'A timed word lies outside its caption.', severity='error')
            lines, bounds = [], []
            try:
                lines, bounds = _caption_geometry(item, state.get('global_subtitle_style', {}), width, height)
                if len(lines) > policy['lines']:
                    _issue(notes, 'caption_line_count', 'Rendered caption exceeds the selected maximum line count.', actual=len(lines), maximum=policy['lines'])
                if policy['line_chars'] and any(len(line) > policy['line_chars'] for line in lines):
                    _issue(notes, 'caption_line_characters', 'A rendered line exceeds the selected character limit.', maximum=policy['line_chars'])
                if any(x0 < 0 or y0 < 0 or x1 > width or y1 > height for x0, y0, x1, y1 in bounds):
                    _issue(notes, 'caption_clipped', 'Native caption glyphs or support extend beyond the output canvas.', severity='error')
            except (ValueError, OSError, TypeError) as exc:
                _issue(notes, 'caption_layout_failed', str(exc), severity='error')
            if 'caption_design_v1' in item.style:
                from .caption_design import CaptionDesign, emphasis_status
                if emphasis_status(item, CaptionDesign.model_validate(item.style['caption_design_v1'])) in ('stale', 'timing_unverified'):
                    _issue(notes, 'caption_emphasis_needs_review', 'Word records changed or their timing is unverified; emphasis is disabled until reviewed again.')
            elif re.search('[\u0900-\u097f]', item.text):
                _issue(notes, 'legacy_hindi_render_review', 'Ordinary captions still use the legacy native font path; Hindi shaping/coverage must be reviewed. Type shaping is a separate contract.')
            from caption_recognition_evidence import review as recognition_review
            diagnostics = recognition_review(item, source_binding_valid=proof is not None)
            rows.append({'id': item.item_id, 'track_id': track.track_id, 'kind': 'sound_event' if kind(item)=='sound_event' else 'caption',
                         'start_us': item.timeline_start_us, 'end_us': item.timeline_end_us,
                         'text': item.text, 'source_bound': proof is not None,
                         'lines': lines, 'bounds': bounds, 'issues': notes,
                         **({'recognition': diagnostics} if diagnostics is not None else {})})
    from .caption_presentation import enabled_items,needs_presentation,presentation_cues,quantized_cues,cue_item_ids,delivery_findings
    if needs_presentation(enabled_items(timeline)):
        from .caption_design import CaptionDesign,geometry
        by_id={row['id']:row for row in rows}
        try:
            segments=[{'start_us':start*1000,'end_us':end*1000,'item_ids':cue_item_ids(c)} for c,start,end in
                quantized_cues(timeline,lambda us:(us+500)//1000,clock_name='millisecond event',allow_stale=True)]
            for finding in delivery_findings(segments,policy['min_us']):
                for identity in finding['item_ids']:
                    _issue(by_id[identity]['issues'],finding['code'],finding['message'],
                           actual_us=finding['actual_us'],required_us=finding['required_us'])
            for cue in presentation_cues(timeline,allow_stale=True):
                try:
                    geometry(cue.display,CaptionDesign.model_validate(cue.base.style['caption_design_v1']),width,height,
                             force_devanagari=cue.force_devanagari)
                except ValueError as exc:
                    for identity in {cue.base.item_id}|{e.item_id for e in cue.events}:
                        _issue(by_id[identity]['issues'],'caption_presentation_layout',str(exc),severity='error')
        except ValueError as exc:
            _issue(issues,'caption_presentation_invalid',str(exc),severity='error',target_id='caption-presentation',kind='caption')
    from typography_intelligence.contracts import Typography
    from typography_intelligence.rendering import hierarchy_layout, layout
    for layer in timeline.composition.layers:
        if not layer.enabled or 'typography_v1' not in layer.content:
            continue
        notes = []
        spec = Typography.model_validate(layer.content['typography_v1'])
        duration = layer.timeline_end_us - layer.timeline_start_us
        visible = max(0, min(timeline.duration_us, layer.timeline_end_us) - layer.timeline_start_us)
        hold = _type_hold(spec, duration, visible)
        required = type_reading_requirement(spec)
        if spec.purpose != 'lyric' and hold < required:
            _issue(notes, 'type_reading_hold', 'Complete-message reading hold is too short. Start earlier, lengthen the ending or approve shorter copy.', actual_us=hold, required_us=required)
        try:
            placed = hierarchy_layout(spec, width, height)[0] if spec.paragraph_styles else layout(spec, width, height)[0]
            if any(x < 0 or y < 0 or x + mask.width > width or y + mask.height > height for _, mask, x, y in placed):
                _issue(notes, 'type_clipped', 'Shaped text extends beyond the final output canvas.', severity='error')
        except (ValueError, OSError) as exc:
            _issue(notes, 'type_layout_failed', str(exc), severity='error')
        rows.append({'id': layer.layer_id, 'kind': 'lyric' if spec.purpose == 'lyric' else 'creative',
                     'purpose': spec.purpose, 'text': spec.text, 'start_us': layer.timeline_start_us,
                     'end_us': layer.timeline_end_us, 'settled_hold_us': hold, 'issues': notes})
    for row in rows:
        issues.extend(dict(note, target_id=row['id'], kind=row['kind']) for note in row['issues'])
    return {'policy': 'final-text-review-v1', 'revision': state.get('revision', 1),
            'profile': profile, 'profile_label': policy['label'], 'canvas': {'width': width, 'height': height},
            'ok': not issues, 'has_errors': any(i['severity'] == 'error' for i in issues),
            'items': rows, 'issues': issues,
            'limits': ['Structural/layout review only; no full-motion contrast, semantic collision or accessibility certification.',
                       'CPS counts codepoints for this profile; Hindi/Hinglish readability needs separate language qualification.',
                       'Designed captions use the native text path in Studio. Legacy captions still use Canvas; use native text review for their export raster contract.']}
