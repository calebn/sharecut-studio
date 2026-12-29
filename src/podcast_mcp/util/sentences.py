"""Where a sentence ends in a transcript."""

from __future__ import annotations

#: The marks that end a sentence, of the scripts that have their own too: Chinese, Arabic,
#: Urdu, Hindi, Burmese and Khmer. Thai and Lao have none.
SENTENCE_MARKS = tuple(
    ".!?\u2026\u3002\uff0e\uff01\uff1f\uff61\u061f\u06d4\u0964\u0965\u104b\u17d4"
)
#: The marks that end a part of one.
CLAUSE_MARKS = tuple(",;:\uff0c\u3001\uff1b\uff1a\uff64\u060c\u061b\u104a")
#: What may still follow such a mark.
CLOSERS = "\"'\u201d\u2019)]}\u00bb\u300d\u300f\uff09\u3011\u300b\u3009"

_ABBREVIATIONS = frozenset(
    {
        "mr.",
        "mrs.",
        "ms.",
        "dr.",
        "prof.",
        "sr.",
        "jr.",
        "st.",
        "vs.",
        "etc.",
        "e.g.",
        "i.e.",
        "u.s.",
        "u.k.",
        "a.m.",
        "p.m.",
        "inc.",
        "ltd.",
        "fig.",
        "no.",
    }
)


def ends_sentence(raw_text: str) -> bool:
    """Whether a word as written is the last of its sentence. An abbreviation's period is none."""
    stripped = raw_text.strip().rstrip(CLOSERS)
    if not stripped:
        return False
    if stripped[-1] in (";", "\u2014", "\u2013") or stripped.endswith("--"):
        return True
    if stripped[-1] != ".":
        return stripped[-1] in SENTENCE_MARKS
    if stripped.endswith("..."):
        return True
    lower = stripped.lower()
    if lower in _ABBREVIATIONS:
        return False
    return not (len(stripped) == 2 and stripped[0].isalpha())
