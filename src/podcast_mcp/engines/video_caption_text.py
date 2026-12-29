"""The text of captions: where it may break, where it has spaces, how a file holds it (#6037)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from itertools import accumulate, pairwise

# Chinese and Japanese have no spaces between words. Korean letters are as wide, but it has them.
_UNSPACED = (
    "\u2e80-\u2fdf\u3001-\u312f\u3190-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
    "\uff01-\uff60\U00020000-\U0003ffff"
)
# No line starts with closing punctuation, a small kana or a mark that belongs to the letter before.
_NOT_FIRST = (
    "\u3001\u3002\u3005\u3009\u300b\u300d\u300f\u3011\u3015\u3017\u3019\u301f"
    "\u3041\u3043\u3045\u3047\u3049\u3063\u3083\u3085\u3087\u308e\u3099\u309a"
    "\u30a1\u30a3\u30a5\u30a7\u30a9\u30c3\u30e3\u30e5\u30e7\u30ee\u30f5\u30f6\u30fb\u30fc"
    "\uff01\uff05\uff09\uff0c\uff0e\uff1a\uff1b\uff1f\uff3d\uff5d\uff60"
)
# No line ends with an opening bracket.
_NOT_LAST = "\u3008\u300a\u300c\u300e\u3010\u3014\u3016\u3018\u301d\uff08\uff3b\uff5b\uff5f"

#: About as wide as they are high, like the letters of Chinese and Japanese: the dash, the
#: ellipsis and the wide Cyrillic letters too.
_WIDE_CHARS = frozenset(
    "MWmw@%\u2014\u2026\u0428\u0429\u0416\u041c\u042e\u0424\u0448\u0449\u0436\u043c\u044e\u0444"
)

_BREAK_RE = re.compile(f" |(?<=[{_UNSPACED}])(?<![{_NOT_LAST}])(?=[{_UNSPACED}])(?![{_NOT_FIRST}])")
_UNSPACED_RE = re.compile(f"[{_UNSPACED}]")
_RLM = "\u200f"

_ARROW_RUN_RE = re.compile(r"-{2,}>")
CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WORD_JOINER = "\u2060"
_RIGHT_ARROW = "\u2192"


def is_unspaced(text: str) -> bool:
    """Whether *text* holds letters of Chinese or Japanese, which has no spaces between words."""
    return _UNSPACED_RE.search(text) is not None


def clean_text(raw: str) -> str:
    """*raw* on one line, with single spaces."""
    return " ".join(CONTROL_CHARS_RE.sub("", raw).split())


def unbreakable_parts(text: str) -> list[str]:
    """The parts of *text* between which a line can break."""
    return _BREAK_RE.split(text)


def can_break(before: str, after: str) -> bool:
    """Whether a line can end with the word *before* and the next one start with *after*."""
    return after[0] not in _NOT_FIRST and before[-1] not in _NOT_LAST


def wrapped(texts: Sequence[str], room: int, max_lines: int) -> list[tuple[int, int]] | None:
    """Where each line of *texts* starts and ends, in lines of about *room* Latin letters.

    Two lines are about as long as each other. None when it takes more than *max_lines*.
    """
    spaces = [len(space) for space in spaces_before(texts)]
    widths = [columns(text) for text in texts]
    ends = list(accumulate(space + width for space, width in zip(spaces, widths, strict=True)))
    breaks = [at for at in range(1, len(texts)) if can_break(texts[at - 1], texts[at])]
    if ends[-1] <= room or not breaks:
        return [(0, len(texts))]

    def width(start: int, end: int) -> int:
        return ends[end - 1] - ends[start] + widths[start]

    if max_lines == 2:
        halves = [(width(0, at), width(at, len(texts)), at) for at in breaks]
        fitting = [half for half in halves if max(half[:2]) <= room]
        if fitting:
            _, _, at = min(fitting, key=lambda half: (abs(half[0] - half[1]), half[0] < half[1]))
            return [(0, at), (at, len(texts))]

    starts = [0]
    for at, until in pairwise([*breaks, len(texts)]):
        if width(starts[-1], until) > room:
            starts.append(at)
    return None if len(starts) > max_lines else list(pairwise([*starts, len(texts)]))


def spaces_before(texts: Sequence[str]) -> list[str]:
    """What stands before each of *texts* in a line: a space, or nothing."""
    joints = (
        "" if _UNSPACED_RE.match(before[-1:]) and _UNSPACED_RE.match(after) else " "
        for before, after in pairwise(texts)
    )
    return ["", *joints][: len(texts)]


def spaced(texts: Sequence[str]) -> str:
    """One line of *texts*."""
    return "".join(map("".join, zip(spaces_before(texts), texts, strict=True)))


def columns(text: str) -> int:
    """How many Latin letters take about the room of *text*."""
    return sum(2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1 for char in text)


def _char_width(char: str) -> float:
    if unicodedata.category(char) in {"Mn", "Me", "Cf"}:
        return 0.0
    if char in _WIDE_CHARS or unicodedata.east_asian_width(char) in {"W", "F"}:
        return 1.0
    if char in " ijltI.,'":
        return 0.3
    # Letters past the Latin ones, such as Russian and Greek, run a little wider.
    other = char > "\u024f"
    if char.isupper():
        return 0.72 if other else 0.65
    return 0.58 if other else 0.52


def text_width(text: str) -> float:
    """About how wide *text* is in font sizes, rather too wide than too narrow in all our fonts."""
    return sum(map(_char_width, text)) or 1.0


def marked_line(texts: Sequence[str], said: int | None, on: str, off: str) -> str:
    """One line of *texts* with the tags *on* and *off* around the one at *said*.

    libass finds the order of right-to-left letters between two tags only, and lays these
    stretches out from the left. So they are given to it from the left here.
    """
    line = spaced(texts)
    letters = {unicodedata.bidirectional(char) for char in line}
    leftward = not letters.isdisjoint({"R", "AL"})
    # Which stretch comes first in a line that reads both ways is not worth finding out.
    if leftward and "L" in letters:
        return line
    if said is None:
        return _leftward(line) if leftward else line
    before, after = spaced(texts[:said]), spaced(texts[said + 1 :])
    if leftward:
        stretches = [_leftward(after), f"{on}{_leftward(texts[said])}{off}", _leftward(before)]
        return " ".join(filter(None, stretches))
    spaces = [*spaces_before(texts), ""]
    return f"{before}{spaces[said]}{on}{texts[said]}{off}{spaces[said + 1]}{after}"


def _leftward(text: str) -> str:
    """*text* between marks that keep its outer punctuation on the right side of it."""
    return f"{_RLM}{text}{_RLM}" if text else ""


def escape_ass_text(text: str) -> str:
    """Escape untrusted text so it can never inject ASS override tags or line breaks."""
    # Composed, as ``VideoFontFace.for_line`` looks for its letters.
    composed = unicodedata.normalize("NFC", clean_text(text))
    escaped = composed.replace("\\", f"\\{_WORD_JOINER}")
    return escaped.replace("{", "[").replace("}", "]")


def escape_srt_text(text: str) -> str:
    """Normalize untrusted single-line text for SRT cue bodies."""
    return _ARROW_RUN_RE.sub(_RIGHT_ARROW, clean_text(text))


def escape_vtt_text(text: str) -> str:
    """Escape untrusted single-line text for WebVTT cue bodies."""
    return vtt_cue_text(_ARROW_RUN_RE.sub(_RIGHT_ARROW, clean_text(text)))


_VTT_ESCAPES = (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"))


def vtt_cue_text(text: str) -> str:
    """*text* as a WebVTT cue holds it, where ``<...>`` is a tag that a player leaves out."""
    for char, escape in _VTT_ESCAPES:
        text = text.replace(char, escape)
    return text


def from_vtt_cues(text: str) -> str:
    for char, escape in reversed(_VTT_ESCAPES):
        text = text.replace(escape, char)
    return text


__all__ = [
    "CONTROL_CHARS_RE",
    "can_break",
    "clean_text",
    "columns",
    "escape_ass_text",
    "escape_srt_text",
    "escape_vtt_text",
    "from_vtt_cues",
    "marked_line",
    "spaced",
    "spaces_before",
    "text_width",
    "unbreakable_parts",
    "vtt_cue_text",
    "wrapped",
]
