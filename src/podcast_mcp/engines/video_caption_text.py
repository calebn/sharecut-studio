"""The text of captions: where it may break, where it has spaces, how a file holds it (#6037)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import accumulate, pairwise

from podcast_mcp.util.sentences import CLAUSE_MARKS, CLOSERS, SENTENCE_MARKS
from podcast_mcp.util.word_spacing import HAN_AND_KANA, spaced, spaces_before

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

_BREAK_RE = re.compile(
    f" |(?<=[{HAN_AND_KANA}])(?<![{_NOT_LAST}])(?=[{HAN_AND_KANA}])(?![{_NOT_FIRST}])"
)
_RLM = "\u200f"
# What stands between the two is read from the right, whatever it starts with.
_RLE, _PDF = "\u202b", "\u202c"

_ARROW_RUN_RE = re.compile(r"-{2,}>")
CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WORD_JOINER = "\u2060"
_RIGHT_ARROW = "\u2192"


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


def columns(text: str) -> int:
    """How many Latin letters take about the room of *text*."""
    if text.isascii():
        return len(text)
    return sum(
        2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
        for char in text
        if unicodedata.category(char) not in {"Mn", "Me"}
    )


@dataclass(slots=True)
class CueWrapState:
    """Incremental greedy line-wrap state matching :func:`wrap_cue_lines` in O(1) per word."""

    max_chars: int
    max_lines: int
    lines_count: int = 0
    cur_cols: int = 0
    cur_nonempty: bool = False
    any_overlong: bool = False

    def advance(self, space_cols: int, word_cols: int, nonempty: bool) -> bool:
        """Append one word and return whether the lines so far fit *max_chars* and *max_lines*."""
        if self.cur_nonempty:
            cand_cols = self.cur_cols + space_cols + word_cols
            if cand_cols > self.max_chars:
                if self.cur_cols > self.max_chars:
                    self.any_overlong = True
                self.lines_count += 1
                self.cur_cols = word_cols
                self.cur_nonempty = nonempty
            else:
                self.cur_cols = cand_cols
        else:
            self.cur_cols = word_cols
            self.cur_nonempty = nonempty
        return not (
            self.any_overlong
            or self.lines_count + int(self.cur_nonempty) > self.max_lines
            or (self.cur_nonempty and self.cur_cols > self.max_chars)
        )


def wrap_cue_lines(
    texts: Sequence[str], max_chars_per_line: int, max_lines: int
) -> list[str] | None:
    """Greedy word-wrap; ``None`` if it needs more than *max_lines* or overflows a line.

    Never splits inside a word: a single word longer than *max_chars_per_line*
    still gets its own (overlong) line, which is what makes the result invalid here.
    A Chinese, Japanese or Korean letter counts as two, since it is as wide.
    """
    lines: list[str] = []
    line_cols: list[int] = []
    parts: list[str] = []
    cur_cols = 0
    for space, text in zip(spaces_before(texts), texts, strict=True):
        w_cols = columns(text)
        if parts and cur_cols + len(space) + w_cols > max_chars_per_line:
            lines.append("".join(parts))
            line_cols.append(cur_cols)
            parts = [text] if text else []
            cur_cols = w_cols
        elif parts:
            if space:
                parts.append(space)
                cur_cols += len(space)
            if text:
                parts.append(text)
                cur_cols += w_cols
        elif text:
            parts.append(text)
            cur_cols = w_cols
    if parts:
        lines.append("".join(parts))
        line_cols.append(cur_cols)
    if len(lines) > max_lines or any(col > max_chars_per_line for col in line_cols):
        return None
    return lines


def split_cue_ranges(
    texts: Sequence[str],
    starts: Sequence[float],
    ends: Sequence[float],
    max_chars_per_line: int,
    max_lines: int,
    max_duration_sec: float,
) -> list[tuple[int, int]]:
    """Return ``[(start, end), ...]`` word-slice ranges splitting *texts* into caption cues."""
    total = len(texts)
    if total == 0:
        return []
    word_cols = [columns(t) for t in texts]
    nonempty = [bool(t) for t in texts]
    spaces = [len(s) for s in spaces_before(texts)]
    break_kind = [
        2
        if (s := t.rstrip(CLOSERS)).endswith(SENTENCE_MARKS)
        else 1
        if s.endswith(CLAUSE_MARKS)
        else 0
        for t in texts
    ]
    ranges: list[tuple[int, int]] = []
    i = 0
    while i < total:
        last_good = i + 1
        sentence_break: int | None = None
        phrase_break: int | None = None
        wrap = CueWrapState(max_chars_per_line, max_lines)
        wrap.advance(0, word_cols[i], nonempty[i])
        start_time = starts[i]
        truncated = False
        for j in range(i + 2, total + 1):
            idx = j - 1
            fits_wrap = wrap.advance(spaces[idx], word_cols[idx], nonempty[idx])
            if ends[idx] - start_time > max_duration_sec or not fits_wrap:
                truncated = True
                break
            last_good = j
            if j < total:
                kind = break_kind[idx]
                if kind == 2:
                    sentence_break = j
                elif kind == 1:
                    phrase_break = j
        end = (sentence_break or phrase_break or last_good) if truncated else last_good
        ranges.append((i, end))
        i = end
    return ranges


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
    ways = [way for text in texts if (way := _reads(text))]
    leftward = "R" in ways
    # A line that reads both ways goes the way most of its words do, and has no word marked:
    # between tags, libass would lay out each stretch on its own.
    if leftward and "L" in map(unicodedata.bidirectional, line):
        return f"{_RLE}{line}{_PDF}" if 2 * ways.count("R") >= len(ways) else line
    if said is None:
        return _leftward(line) if leftward else line
    before, after = spaced(texts[:said]), spaced(texts[said + 1 :])
    if leftward:
        stretches = [_leftward(after), f"{on}{_leftward(texts[said])}{off}", _leftward(before)]
        return " ".join(filter(None, stretches))
    spaces = [*spaces_before(texts), ""]
    return f"{before}{spaces[said]}{on}{texts[said]}{off}{spaces[said + 1]}{after}"


def _reads(word: str) -> str | None:
    """``R`` or ``L`` for the way *word* reads by its first letter, None for one without letters."""
    ways = map(unicodedata.bidirectional, word)
    return next(("L" if way == "L" else "R" for way in ways if way in {"L", "R", "AL"}), None)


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
    "CueWrapState",
    "can_break",
    "clean_text",
    "columns",
    "escape_ass_text",
    "escape_srt_text",
    "escape_vtt_text",
    "from_vtt_cues",
    "marked_line",
    "split_cue_ranges",
    "text_width",
    "unbreakable_parts",
    "vtt_cue_text",
    "wrap_cue_lines",
    "wrapped",
]
