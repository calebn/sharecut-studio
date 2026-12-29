"""Where a line of words has spaces: Chinese, Japanese, Thai and a few others have none."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from itertools import pairwise

#: Chinese and Japanese. Korean letters are as wide, but Korean has spaces.
HAN_AND_KANA = (
    "\u2e80-\u2fdf\u3001-\u312f\u3190-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
    "\uff01-\uff60\U00020000-\U0003ffff"
)
#: Thai and Lao, Burmese, and Khmer. A line there breaks only between two words.
_SOUTHEAST_ASIAN = "\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff"
_UNSPACED_RE = re.compile(f"[{HAN_AND_KANA}{_SOUTHEAST_ASIAN}]")

_HAN_LETTER_RE = re.compile(
    "[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003ffff]"
)
_SOUTHEAST_ASIAN_RE = re.compile(f"[{_SOUTHEAST_ASIAN}]")
_HAN_LETTERS_PER_WORD = 1.7
_SOUTHEAST_ASIAN_LETTERS_PER_WORD = 4.5


def is_unspaced(text: str) -> bool:
    """Whether *text* holds letters of a language that has no spaces between words."""
    return _UNSPACED_RE.search(text) is not None


def _no_space(before: str, after: str) -> bool:
    if not (_UNSPACED_RE.match(before[-1:]) and _UNSPACED_RE.match(after)):
        return False
    if letters_only(before[-1:] + after[:1]):
        return True
    # Two marks: Korean and English put a title in \u300a\u300b too, and have a space between two.
    letters = letters_only(before + after)
    return not letters or is_unspaced(letters)


def spaces_before(texts: Sequence[str]) -> list[str]:
    """What stands before each of *texts* in a line: a space, or nothing."""
    joints = ("" if _no_space(before, after) else " " for before, after in pairwise(texts))
    return ["", *joints][: len(texts)]


def spaced(texts: Sequence[str]) -> str:
    """One line of *texts*."""
    if not any(map(is_unspaced, texts)):
        return " ".join(texts)
    return "".join(map("".join, zip(spaces_before(texts), texts, strict=True)))


def letters_only(text: str) -> str:
    """*text* without its spaces and punctuation, to compare what such a language says."""
    return "".join(
        char
        for char in text
        if not char.isspace() and not unicodedata.category(char).startswith("P")
    )


def word_count(text: str) -> int:
    """How many words *text* has, about, where the letters have to tell."""
    letters = len(_HAN_LETTER_RE.findall(text)) / _HAN_LETTERS_PER_WORD
    letters += len(_SOUTHEAST_ASIAN_RE.findall(text)) / _SOUTHEAST_ASIAN_LETTERS_PER_WORD
    return round(letters) + len(_UNSPACED_RE.sub(" ", text).split())
