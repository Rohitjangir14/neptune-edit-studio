"""Substile's grouping policy shared without config, model or storage imports.

Selectors retain each caller's original word records and timestamp domain.
This groups existing words; it does not transcribe, align or render captions.
"""

_SENTENCE_END = ".!?"
_PAUSE = ",;:"


def is_punctuation_only(token: str) -> bool:
    """True if a token contains no letter/number characters."""
    return not any(ch.isalnum() for ch in token)


def group_records(words, *, text_of, start_of, end_of, max_words,
                  max_duration, max_chars, max_gap, merge_punctuation=True):
    """Apply the existing punctuation/readability policy to original records.

    Duration and character limits are soft: words are never split or retimed.
    The legacy Substile wrapper retains its punctuation-only merger. Callers
    with strict count/gap boundaries can explicitly leave that merger off.
    """
    groups, current = [], []

    def flush():
        if current:
            groups.append(list(current))
            current.clear()

    for word in words:
        if current and start_of(word) - end_of(current[-1]) > max_gap:
            flush()
        current.append(word)
        text = text_of(word)
        should_break = (
            len(current) >= max_words or
            sum(len(text_of(item)) for item in current) + max(0, len(current)-1) >= max_chars or
            end_of(current[-1]) - start_of(current[0]) >= max_duration or
            any(ch in _SENTENCE_END for ch in text) or
            (len(current) >= 2 and any(ch in _PAUSE for ch in text))
        )
        if should_break:
            flush()
    flush()

    if not merge_punctuation:
        return groups
    merged = []
    for group in groups:
        if group and all(is_punctuation_only(text_of(word)) for word in group) and merged:
            merged[-1].extend(group)
        else:
            merged.append(group)
    return merged
