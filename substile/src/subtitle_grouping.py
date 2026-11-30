"""Punctuation-aware caption grouping.

Splits a flat word list into short, readable CaptionGroups, preferring to break
at sentence-ending punctuation and commas, while respecting:
  - max words per caption
  - max caption duration
  - max characters per line
  - max inter-word gap (splits on long pauses so captions don't span silence)
"""
from __future__ import annotations

import logging

from . import config
from .transcription import CaptionGroup, WordTimestamp
from .utils import is_punctuation_only
from .grouping_core import group_records

log = logging.getLogger("substile.grouping")

_SENTENCE_END = ".!?"
_PAUSE = ",;:"

# Maximum gap between consecutive words before we split into separate groups.
# Prevents a single caption group from spanning long pauses/silence.
MAX_INTER_WORD_GAP = 1.5  # seconds


def _ends_sentence(word: WordTimestamp) -> bool:
    return any(ch in _SENTENCE_END for ch in word.text)


def _ends_pause(word: WordTimestamp) -> bool:
    return any(ch in _PAUSE for ch in word.text)


def _group_char_count(group: list[WordTimestamp]) -> int:
    # +1 for each space separator
    return sum(len(w.text) for w in group) + max(0, len(group) - 1)


def group_words(
    words: list[WordTimestamp],
    *,
    max_words: int = config.DEFAULT_WORDS_PER_CAPTION,
    max_duration: float = config.MAX_CAPTION_DURATION,
    max_chars: int = config.MAX_CHARS_PER_LINE,
    max_gap: float = MAX_INTER_WORD_GAP,
) -> list[CaptionGroup]:
    """Group words into CaptionGroups using soft limits + punctuation breaks.

    Also splits on inter-word gaps > max_gap seconds to prevent caption groups
    from spanning long pauses/silence (which makes captions appear "frozen").
    """
    if not words:
        return []

    max_words = max(1, min(config.MAX_WORDS_PER_CAPTION, int(max_words)))

    merged = [CaptionGroup(words=group) for group in group_records(
        words, text_of=lambda word: word.text, start_of=lambda word: word.start,
        end_of=lambda word: word.end, max_words=max_words, max_duration=max_duration,
        max_chars=max_chars, max_gap=max_gap)]

    # Diagnostic logging
    if merged:
        log.info("Generated %d caption groups (first=%.2f, last=%.2f, total_words=%d)",
                 len(merged), merged[0].start, merged[-1].end,
                 sum(len(g.words) for g in merged))
    else:
        log.info("Generated 0 caption groups")
    return merged
