"""Strict text purpose, shaping, motion and source-aligned lyric contracts."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)


class Box(Strict):
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    width: float = Field(gt=0, le=1)
    height: float = Field(gt=0, le=1)

    @model_validator(mode='after')
    def bounds(self):
        if self.x + self.width > 1.000001 or self.y + self.height > 1.000001:
            raise ValueError('Text box must fit canvas')
        return self


class Word(Strict):
    text: str = Field(min_length=1, max_length=80)
    start_us: int = Field(ge=0)
    end_us: int = Field(gt=0)

    @model_validator(mode='after')
    def interval(self):
        if self.end_us <= self.start_us:
            raise ValueError('Invalid word interval')
        if len(self.text.split()) != 1:
            raise ValueError('A verified word cue must contain exactly one token')
        return self


class LyricProof(Strict):
    audio_item_id: str
    audio_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    playback_speed_num: int = Field(default=1, ge=1, le=1000000)
    playback_speed_den: int = Field(default=1, ge=1, le=1000000)
    song_identity: str = Field(min_length=1)
    exact_version: str = Field(min_length=1)
    verifier: str = Field(min_length=1)
    verification_source: Literal['explicit_user_verified', 'verified_provider']
    identity_confidence: float = Field(ge=.98, le=1)
    words_confidence: float = Field(ge=.98, le=1)
    alignment_confidence: float = Field(ge=.98, le=1)
    alignment_error_ms: float = Field(ge=0, le=40)
    # SOURCE audio timestamps, never guessed from a title or BPM.
    words: list[Word] = Field(min_length=1, max_length=40)

    @model_validator(mode='after')
    def ordered(self):
        if self.exact_version.lower() in ('unknown', 'original?', 'unspecified'):
            raise ValueError('Unknown song version cannot authorize lyrics')
        if any(a.end_us > b.start_us for a, b in zip(self.words, self.words[1:])):
            raise ValueError('Verified words must be ordered and non-overlapping')
        return self


class Motion(Strict):
    kind: Literal['still', 'fade', 'slide', 'word_reveal', 'weight_settle'] = 'still'
    enter_us: int = Field(default=250000, ge=0, le=1200000)
    exit_us: int = Field(default=160000, ge=0, le=800000)
    offset_y: float = Field(default=.012, ge=-.04, le=.04)
    stagger_us: int = Field(default=80000, ge=20000, le=200000)
    reason: str = Field(default='Stillness preserves readability', max_length=1200)


class Phase(Strict):
    """Fractions of the canonical layer interval; no absolute second clock."""
    begin: float = Field(default=0, ge=0, le=1)
    arrive: float = Field(default=.15, ge=0, le=1)
    depart: float = Field(default=.9, ge=0, le=1)
    finish: float = Field(default=1, ge=0, le=1)
    easing: Literal['LINEAR','EASE_IN','EASE_OUT','EASE_IN_OUT'] = 'EASE_IN_OUT'

    @model_validator(mode='after')
    def ordered(self):
        if not self.begin <= self.arrive < self.depart <= self.finish:
            raise ValueError('Motion needs an ordered arrival, readable hold and exit')
        return self


class ParagraphMotion(Strict):
    paragraph: int = Field(ge=0, le=7)
    phase: Phase = Field(default_factory=Phase)
    # em units tie movement to the message, not an export resolution.
    from_x_em: float = Field(default=0, ge=-2, le=2)
    from_y_em: float = Field(default=0, ge=-2, le=2)
    exit_x_em: float = Field(default=0, ge=-2, le=2)
    exit_y_em: float = Field(default=0, ge=-2, le=2)
    from_scale: float = Field(default=1, ge=.85, le=1.15)
    exit_scale: float = Field(default=1, ge=.85, le=1.15)
    reveal: Literal['none','left','up'] = 'none'


class Graphic(Strict):
    """Local supporting geometry inside the same canonical typography layer."""
    kind: Literal['panel','rule']
    box: Box
    color: tuple[int,int,int] = (20,22,24)
    opacity: float = Field(default=1, gt=0, le=1)
    radius: float = Field(default=0, ge=0, le=.04)
    # None is a stable support; animated decorative geometry gets its own phase.
    phase: Phase | None = None

    @model_validator(mode='after')
    def valid(self):
        if any(c<0 or c>255 for c in self.color):raise ValueError('Invalid graphic RGB')
        if self.box.width*self.box.height>.2:raise ValueError('Graphic support must remain bounded')
        return self


class ParagraphStyle(Strict):
    """An authored paragraph's hierarchy; no extra copy or independent clock."""
    paragraph: int = Field(ge=0, le=7)
    font: Literal['inter','playfair','noto_devanagari'] | None = None
    size: float | None = Field(default=None, ge=.025, le=.13)
    weight: float | None = Field(default=None, ge=400, le=900)
    tracking: float | None = Field(default=None, ge=-.03, le=.12)
    color: tuple[int,int,int] | None = None

    @model_validator(mode='after')
    def rgb(self):
        if self.color is not None and any(c<0 or c>255 for c in self.color):
            raise ValueError('Invalid paragraph RGB')
        return self


class Typography(Strict):
    version: Literal['typography-v1'] = 'typography-v1'
    text: str = Field(min_length=1, max_length=240)
    purpose: Literal['hook','story','context','emphasis','offer','cta','fact','spoken_caption','lyric','brand']
    language: Literal['en','hi','hinglish'] = 'en'
    font: Literal['inter','playfair','noto_devanagari'] = 'inter'
    size: float = Field(default=.055, ge=.025, le=.13)
    weight: float = Field(default=650, ge=400, le=900)
    tracking: float = Field(default=0, ge=-.03, le=.12)
    align: Literal['left','center','right'] = 'left'
    box: Box
    color: tuple[int,int,int] = (250,247,240)
    scrim: float = Field(default=0, ge=0, le=.22)
    rule: bool = False
    motion: Motion = Field(default_factory=Motion)
    lyric: LyricProof | None = None
    # Authoritative SOURCE alignment is preserved separately from local display cues.
    word_cues: list[Word] = Field(default_factory=list, max_length=40)
    paragraph_styles: list[ParagraphStyle] = Field(default_factory=list, max_length=8)
    choreography: list[ParagraphMotion] = Field(default_factory=list, max_length=8)
    graphics: list[Graphic] = Field(default_factory=list, max_length=4)
    evidence_id: str = ''

    @model_validator(mode='after')
    def semantics(self):
        if self.choreography or self.graphics:
            if self.motion.kind!='still' or self.rule or self.scrim:
                raise ValueError('Composed motion replaces legacy motion/rule/scrim; never stack clocks')
            if self.purpose=='lyric':raise ValueError('Verified lyric timing cannot use editorial choreography')
            if sum(g.box.width*g.box.height for g in self.graphics if g.kind=='panel')>.25:
                raise ValueError('Combined support panels exceed the bounded typography footprint')
        if self.choreography:
            paragraphs=self.text.split('\n')
            if len(paragraphs)>8 or any(not p.strip() for p in paragraphs):
                raise ValueError('Choreography requires nonempty authored paragraphs')
            if sorted(p.paragraph for p in self.choreography)!=list(range(len(paragraphs))):
                raise ValueError('Choreography must address each authored paragraph exactly once')
        if any(c < 0 or c > 255 for c in self.color):
            raise ValueError('Invalid text RGB')
        if self.language == 'hi' and self.font != 'noto_devanagari':
            raise ValueError('Hindi requires the shipped Devanagari font')
        if any('\u0900' <= c <= '\u097f' for c in self.text) and self.font != 'noto_devanagari':
            raise ValueError('Devanagari glyph coverage is required')
        if self.paragraph_styles:
            paragraphs=self.text.split('\n')
            indices=[p.paragraph for p in self.paragraph_styles]
            if len(set(indices))!=len(indices) or max(indices)>=len(paragraphs):
                raise ValueError('Paragraph styles must reference unique existing paragraphs')
            if len(paragraphs)>8 or any(not p.strip() for p in paragraphs):
                raise ValueError('Hierarchy requires 1..8 nonempty authored paragraphs')
            for override in self.paragraph_styles:
                if any('\u0900'<=c<='\u097f' for c in paragraphs[override.paragraph]) and (override.font or self.font)!='noto_devanagari':
                    raise ValueError('Styled Devanagari paragraph requires glyph coverage')
            if self.purpose=='lyric':
                raise ValueError('Lyric timing takes priority; paragraph hierarchy is editorial only')
        if self.purpose == 'lyric':
            if self.lyric is None or not self.word_cues:
                raise ValueError('No verified words and alignment: no lyric text')
            words = [w.text for w in self.lyric.words]
            if ' '.join(self.text.split()) != ' '.join(words) or words != [w.text for w in self.word_cues]:
                raise ValueError('Lyric copy must exactly match verified words')
            if self.motion.kind not in ('still','fade'):
                raise ValueError('Verified vocal timing takes priority over lyric animation')
        elif self.lyric is not None or self.word_cues:
            raise ValueError('Lyric evidence cannot masquerade as editorial text')
        return self


def validate_layer(layer):
    raw = layer.content.get('typography_v1')
    if raw is None:
        return
    if layer.layer_type.value != 'TEXT_LAYER':
        raise ValueError('Typography content requires canonical TEXT_LAYER')
    text = Typography.model_validate(raw)
    if 'typography_brand_v1' in layer.content:
        from .branding import BrandSnapshot
        BrandSnapshot.model_validate(layer.content['typography_brand_v1'])
    duration = layer.timeline_end_us - layer.timeline_start_us
    if any(w.end_us > duration for w in text.word_cues):
        raise ValueError('Lyric display cues exceed layer interval')


def validate_timeline(timeline):
    """Reject stale lyric alignment after audio moves/trims/speed changes."""
    for layer in timeline.composition.layers:
        raw = layer.content.get('typography_v1')
        if not raw or not layer.enabled:
            continue
        text = Typography.model_validate(raw)
        if not text.lyric:
            continue
        try:
            track, item = timeline.item(text.lyric.audio_item_id)
        except KeyError as exc:
            raise ValueError('Verified lyric audio item is missing') from exc
        if track.kind != 'audio' or not item.enabled or track.muted:
            raise ValueError('Verified lyric audio must remain audible')
        if item.audio and item.audio.gain_db <= -60:
            raise ValueError('Verified lyric audio is muted')
        if item.speed_num*text.lyric.playback_speed_den != item.speed_den*text.lyric.playback_speed_num:
            raise ValueError('Audio playback speed differs from verified version')
        for source, cue in zip(text.lyric.words, text.word_cues):
            if item.audio and item.audio.envelope:
                import numpy as np
                points=item.audio.envelope
                stamps=[source.start_us,source.end_us]+[p.source_us for p in points if source.start_us<p.source_us<source.end_us]
                if min(np.interp(stamps,[p.source_us for p in points],[p.gain for p in points])) <= .001:
                    raise ValueError('Verified lyric word is muted by its envelope')
            if source.start_us < item.source_in_us or source.end_us > item.source_out_us:
                raise ValueError('Lyric source word lies outside used audio')
            for source_time, local in [(source.start_us,cue.start_us),(source.end_us,cue.end_us)]:
                expected = item.timeline_start_us + round((source_time-item.source_in_us)*item.speed_den/item.speed_num)
                if abs(expected - layer.timeline_start_us - local) > 1:
                    raise ValueError('Lyric alignment became stale: reverify the actual audio version and timing')


def validate_media(timeline, resolve):
    from editing_core.provenance import content_sha256
    for layer in timeline.composition.layers:
        raw=layer.content.get('typography_v1')
        if not raw or not layer.enabled or not raw.get('lyric'):
            continue
        proof=LyricProof.model_validate(raw['lyric'])
        _,item=timeline.item(proof.audio_item_id)
        if content_sha256(resolve(timeline.media[item.media_id].resolver_uri))!=proof.audio_sha256:
            raise ValueError('Verified lyric audio bytes changed; reverify words/version/alignment')
