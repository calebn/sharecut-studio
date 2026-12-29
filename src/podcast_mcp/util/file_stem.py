"""File names of letters and digits of any language."""

from __future__ import annotations

import unicodedata

MAX_CLIP_STEM_CHARS = 80
MAX_CLIP_STEM_BYTES = 160
"""Leaves room for what a video export adds; ``clipFileStem`` in the web app counts the same."""


def _is_part_of_a_letter(mark: str) -> bool:
    """Whether *mark* is a vowel sign or an accent, and not what makes an emoji of a digit."""
    return unicodedata.category(mark) in ("Mn", "Mc") and not (
        "\ufe00" <= mark <= "\ufe0f" or mark >= "\U000e0100"
    )


def safe_stem(name: str, replacement: str) -> str:
    """*name* with each run of characters that no file name should hold as one *replacement*.

    A mark belongs to the letter before it: the vowels of Hindi, Tamil and Thai are marks.
    """
    kept: list[str] = []
    in_run = False
    for char in unicodedata.normalize("NFC", name):
        after_letter = bool(kept) and not in_run and kept[-1] not in "_.-"
        if char.isalnum() or char in "_.-":
            kept.append(char)
            in_run = False
        elif after_letter and _is_part_of_a_letter(char):
            kept.append(char)
        elif not in_run:
            kept.append(replacement)
            in_run = True
    return "".join(kept)


def clip_stem(name: str) -> str:
    """The file name of a clip called *name*, or empty when it has none.

    ``clipFileStem`` in the web app makes the same.
    """
    parts = safe_stem(name.replace(".", " "), " ").split()
    stem = "-".join(parts).lstrip("-_")[:MAX_CLIP_STEM_CHARS]
    return stem.encode("utf-8")[:MAX_CLIP_STEM_BYTES].decode("utf-8", "ignore").rstrip("-")


def on_disk(stem: str) -> str:
    """What a Mac or Windows disk takes for one name: "Hook" and "hook", "Stra\u00dfe" and "Strasse".

    Not ``casefold``, which JavaScript doesn't have: ``fileKey`` in the web app does the same.
    """
    return unicodedata.normalize("NFD", stem).lower().upper()


def is_clip_stem(name: str) -> bool:
    """Whether a social clip's file can be called *name*: letters, digits, ``_`` and ``-``."""
    return (
        name[:1].isalnum()
        and "." not in name
        and len(name) <= MAX_CLIP_STEM_CHARS
        and safe_stem(name, ".") == name
        and len(name.encode("utf-8")) <= MAX_CLIP_STEM_BYTES
    )
