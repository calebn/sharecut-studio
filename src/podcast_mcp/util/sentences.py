"""Where a sentence ends in a transcript."""

from __future__ import annotations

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
    stripped = raw_text.strip().rstrip("\"'\u201d\u2019)]")
    if not stripped:
        return False
    if stripped[-1] in ("?", "!", ";", "\u2026", "\u2014", "\u2013") or stripped.endswith("--"):
        return True
    if stripped[-1] != ".":
        return False
    if stripped.endswith("..."):
        return True
    lower = stripped.lower()
    if lower in _ABBREVIATIONS:
        return False
    return not (len(stripped) == 2 and stripped[0].isalpha())
