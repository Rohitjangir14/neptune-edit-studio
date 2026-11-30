"""Import-pure existing Substile text helpers for compatible caption callers.

These format supplied text only. They never infer words or change timestamps.
"""
from __future__ import annotations

import unicodedata


# Punctuation that should attach to the preceding word (no leading space).
_ATTACH_LEFT = set(",.;:!?)]}\"'’”’")
_ATTACH_RIGHT = set("([{\"'‘“")


def clean_word(raw: str) -> str:
    """Strip surrounding whitespace but preserve internal/attached punctuation."""
    return raw.strip()


def join_words_for_display(words: list[str]) -> str:
    """Join words with spaces, but attach punctuation naturally.

    'Hello' ',' 'world' '!' -> 'Hello, world!'
    """
    out: list[str] = []
    for w in words:
        w = clean_word(w)
        if not w:
            continue
        if out and (w[0] in _ATTACH_LEFT or w in {"'s", "'t", "'re", "'ve", "'ll", "'d"}):
            out[-1] = out[-1] + w
        else:
            out.append(w)
    return " ".join(out)


def normalize_unicode(text: str) -> str:
    """NFC-normalize for consistent rendering of accented/combined chars."""
    return unicodedata.normalize("NFC", text)
