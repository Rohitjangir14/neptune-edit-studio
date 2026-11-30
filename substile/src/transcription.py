"""Data models for transcription output and caption grouping."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

log = logging.getLogger("substile.transcription")


@dataclass
class WordTimestamp:
    """A single transcribed word with timing."""

    text: str
    start: float
    end: float

    def __post_init__(self) -> None:
        # Normalize whitespace; keep punctuation.
        self.text = self.text.strip()
        if self.end < self.start:
            self.end = self.start


def apply_word_corrections(
    words: list[WordTimestamp],
    corrections: dict[str, str] | None = None,
) -> list[WordTimestamp]:
    """Apply post-transcription word corrections.

    Replaces misrecognized words with the correct text. Matching is
    case-insensitive on the raw word text (including punctuation).
    Timestamps are never changed — only the text.
    """
    if not corrections:
        return words

    # Build case-insensitive lookup
    lookup = {k.lower(): v for k, v in corrections.items()}

    fixed = 0
    for w in words:
        key = w.text.lower()
        if key in lookup:
            log.info("Word correction: %r -> %r", w.text, lookup[key])
            w.text = lookup[key]
            fixed += 1

    if fixed:
        log.info("Applied %d word corrections", fixed)
    return words


@dataclass
class CaptionGroup:
    """A group of consecutive words shown together as one caption."""

    words: list[WordTimestamp] = field(default_factory=list)

    @property
    def start(self) -> float:
        return self.words[0].start if self.words else 0.0

    @property
    def end(self) -> float:
        return self.words[-1].end if self.words else 0.0

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass
class CaptionStyle:
    """All visual parameters for rendering captions."""

    font_path: str | None
    font_size: int
    text_color: str
    highlight_color: str
    active_text_color: str
    stroke_width: int
    stroke_color: str
    shadow: bool
    shadow_offset: int
    position_percent: float  # 0..100 vertical
    horizontal_alignment: str  # Left / Center / Right
    highlight_padding: int
    rounded: bool
    bold: bool
    capitalization: str
    animation: str  # None / Pop / Scale
    caption_background: str  # None / Semi-transparent box
    words_per_caption: int = 3
    italic: bool = False
    underline: bool = False
    font_weight: int = 300  # Variable font weight (100-900)


# --- Export helpers --------------------------------------------------------

def _srt_timestamp(t: float) -> str:
    ms = int(round((t - int(t)) * 1000))
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = int(t % 60)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def words_to_srt(words: list[WordTimestamp]) -> str:
    """Build a simple SRT (one cue per word) from word timestamps."""
    lines: list[str] = []
    for i, w in enumerate(words, 1):
        lines.append(str(i))
        lines.append(f"{_srt_timestamp(w.start)} --> {_srt_timestamp(w.end)}")
        lines.append(w.text)
        lines.append("")
    return "\n".join(lines)


def words_to_json(words: list[WordTimestamp]) -> str:
    import json

    return json.dumps(
        [{"word": w.text, "start": round(w.start, 3), "end": round(w.end, 3)} for w in words],
        ensure_ascii=False,
        indent=2,
    )
