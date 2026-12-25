"""Pure burned-in captions and subtitle engine for ASS, SRT, and WebVTT (VID-10, #6037).

Composes with :mod:`podcast_mcp.engines.video_reframe` so the picture in the app and the
burned-in export (both ``libass``), and sidecar SRT/WebVTT deliverables share one deterministic
word-to-cue chunker, aspect-aware safe-area geometry, injection-safe escaping,
overflow-safe timestamp formatters, and a content digest for ``VID-04`` hashed render plans.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from bisect import bisect_left
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from itertools import accumulate, chain, pairwise
from typing import Literal, TypeVar

from podcast_mcp.engines.video_caption_text import (
    CONTROL_CHARS_RE,
    can_break,
    clean_text,
    columns,
    escape_ass_text,
    escape_srt_text,
    escape_vtt_text,
    marked_line,
    spaced,
    text_width,
    unbreakable_parts,
    wrapped,
)
from podcast_mcp.engines.video_fonts import INTER, VideoFontFace
from podcast_mcp.engines.video_reframe import AspectRatio, parse_aspect_ratio
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.intervals import HalfOpenIntervalIndex, intersect_intervals

CaptionFormat = Literal["ass", "srt", "vtt"]
_T = TypeVar("_T")

DEFAULT_MAX_CHARS_PER_LINE = 36
DEFAULT_MAX_LINES = 2
#: What a line of text takes, in font sizes.
_LINE_HEIGHT = 1.25
DEFAULT_MAX_CUE_DURATION_SEC = 4.5
DEFAULT_PAUSE_SPLIT_SEC = 0.65
#: As in caption files (``export/transcript.py``).
DEFAULT_MIN_CUE_DURATION_SEC = 1.0
#: The longest turn that gets no caption when most of it is said over another person's words.
_INTERJECTION_SEC = 0.8
#: Latin letters that a quick reader gets through in a second.
_READ_PER_SEC = 25
#: No caption makes the next one later than this.
_MOST_LATE_SEC = 2.0
#: What a caption keeps when more is said than anyone can read, unless the next is that late.
_SHORTEST_SEC = 0.3

_ASS_COLOR_RE = re.compile(r"^&H[0-9A-Fa-f]{8}$")

# aspect -> (default_w, default_h, mh_frac, mv_frac, mt_frac, font_frac, max_chars)
_ASPECT_SPECS: dict[AspectRatio, tuple[int, int, float, float, float, float, int]] = {
    "16:9": (1920, 1080, 0.075, 0.08, 0.06, 0.054, 42),
    "9:16": (1080, 1920, 0.10, 0.22, 0.12, 0.056, 22),
    "1:1": (1080, 1080, 0.08, 0.10, 0.08, 0.055, 28),
    "4:5": (1080, 1350, 0.08, 0.12, 0.08, 0.055, 26),
}
_ASS_STYLE_FIELDS = (
    "Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
    "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, "
    "Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding"
)
_ASS_COLOR_ATTRS = (
    "primary_color",
    "secondary_color",
    "highlight_color",
    "outline_color",
    "highlight_outline_color",
    "back_color",
)


def _invalid(message: str) -> CodedValueError:
    return CodedValueError(message, code="invalid_arguments")


def _pick(override: _T | None, default: _T) -> _T:
    return default if override is None else override


def _require_float(value: float, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid(f"{name} must be a finite number, got {value!r}")
    out = float(value)
    if not math.isfinite(out) or (out <= 0.0 if positive else out < 0.0):
        raise _invalid(f"{name} must be finite and {'> 0' if positive else '>= 0'}, got {value!r}")
    return 0.0 if out == 0.0 else out


def _require_int(value: int, name: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise _invalid(f"{name} must be an integer >= {minimum}, got {value!r}")
    return value


def _require_ass_color(value: str, name: str) -> str:
    if not isinstance(value, str) or not _ASS_COLOR_RE.match(value):
        raise _invalid(f"{name} must be an ASS &HAABBGGRR color string, got {value!r}")
    return value


def _require_ass_field_token(value: str, name: str) -> str:
    if not isinstance(value, str):
        raise _invalid(f"{name} must be a string")
    cleaned = CONTROL_CHARS_RE.sub("", value).strip()
    if not cleaned or any(ch in cleaned for ch in (",", "\r", "\n", "{", "}")):
        raise _invalid(f"{name} must be non-empty and free of commas, braces, or line breaks")
    return cleaned


def _to_ticks(seconds: float, scale: int) -> int:
    return math.floor(_require_float(seconds, "seconds") * scale + 0.5)


@dataclass(frozen=True)
class CaptionWord:
    """One timed transcript token entering the caption chunker."""

    text: str
    start_sec: float
    end_sec: float
    speaker_id: str | None = None
    ignored: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise _invalid("CaptionWord.text must be a string")
        start = _require_float(self.start_sec, "CaptionWord.start_sec")
        end = _require_float(self.end_sec, "CaptionWord.end_sec")
        if end < start:
            raise _invalid(f"CaptionWord.end_sec ({end}) must be >= start_sec ({start})")
        if self.speaker_id is not None and not isinstance(self.speaker_id, str):
            raise _invalid("CaptionWord.speaker_id must be a string or None")
        if not isinstance(self.ignored, bool):
            raise _invalid("CaptionWord.ignored must be a bool")
        object.__setattr__(self, "start_sec", start)
        object.__setattr__(self, "end_sec", end)


@dataclass(frozen=True)
class CaptionLine:
    """One wrapped visual line inside a caption cue, retaining word timing."""

    words: tuple[CaptionWord, ...]

    def __post_init__(self) -> None:
        if not self.words or not clean_text(self.text):
            raise _invalid("CaptionLine must contain at least one non-blank word")

    @property
    def text(self) -> str:
        """Plain single-line text, with spaces where the language has them."""
        return spaced([word.text for word in self.words])


@dataclass(frozen=True)
class CaptionCue:
    """One timed 1-to-N line caption cue with preserved per-word timing."""

    index: int
    start_sec: float
    end_sec: float
    lines: tuple[CaptionLine, ...]
    speaker_id: str | None = None

    def __post_init__(self) -> None:
        _require_int(self.index, "CaptionCue.index", minimum=1)
        start = _require_float(self.start_sec, "CaptionCue.start_sec")
        end = _require_float(self.end_sec, "CaptionCue.end_sec")
        if end <= start:
            raise _invalid(f"CaptionCue.end_sec ({end}) must be > start_sec ({start})")
        if not self.lines:
            raise _invalid("CaptionCue.lines must contain at least one line")
        object.__setattr__(self, "start_sec", start)
        object.__setattr__(self, "end_sec", end)

    @property
    def words(self) -> tuple[CaptionWord, ...]:
        """Flattened words across all lines in display order."""
        return tuple(word for line in self.lines for word in line.words)

    @property
    def text(self) -> str:
        """Plain multi-line cue text joined by newlines."""
        return "\n".join(line.text for line in self.lines)


@dataclass(frozen=True)
class CaptionChunkConfig:
    """Cue grouping and wrapping constraints for :func:`build_caption_cues`."""

    max_chars_per_line: int = DEFAULT_MAX_CHARS_PER_LINE
    max_lines: int = DEFAULT_MAX_LINES
    max_cue_duration_sec: float = DEFAULT_MAX_CUE_DURATION_SEC
    pause_split_sec: float = DEFAULT_PAUSE_SPLIT_SEC
    min_cue_duration_sec: float = DEFAULT_MIN_CUE_DURATION_SEC
    split_on_speaker_change: bool = True

    def __post_init__(self) -> None:
        _require_int(self.max_chars_per_line, "max_chars_per_line", minimum=1)
        _require_int(self.max_lines, "max_lines", minimum=1)
        max_dur = _require_float(self.max_cue_duration_sec, "max_cue_duration_sec", positive=True)
        pause = _require_float(self.pause_split_sec, "pause_split_sec")
        min_dur = _require_float(self.min_cue_duration_sec, "min_cue_duration_sec", positive=True)
        if min_dur > max_dur:
            raise _invalid(f"min_cue_duration_sec ({min_dur}) > max_cue_duration_sec ({max_dur})")
        if not isinstance(self.split_on_speaker_change, bool):
            raise _invalid("split_on_speaker_change must be a bool")
        object.__setattr__(self, "max_cue_duration_sec", max_dur)
        object.__setattr__(self, "pause_split_sec", pause)
        object.__setattr__(self, "min_cue_duration_sec", min_dur)


@dataclass(frozen=True)
class CaptionStyle:
    """Aspect-aware ASS style geometry and active-word highlight settings."""

    name: str = "Default"
    aspect: AspectRatio = "16:9"
    play_res_x: int = 1920
    play_res_y: int = 1080
    font: VideoFontFace = INTER
    #: As for Inter. ``font`` knows the size at which it looks as large.
    font_size: int = 58
    primary_color: str = "&H00FFFFFF"
    secondary_color: str = "&H00B8B8B8"
    highlight_color: str = "&H0000D4FF"
    outline_color: str = "&H00000000"
    highlight_outline_color: str = "&H00000000"
    back_color: str = "&H80000000"
    outline_px: float = 3.0
    shadow_px: float = 1.5
    alignment: int = 2
    margin_l: int = 144
    margin_r: int = 144
    margin_v: int = 86
    margin_top: int = 65
    highlight_active_word: bool = False
    max_chars_per_line: int = 42
    max_lines: int = 2
    #: Draws capitals. Caption files keep the words as they were said.
    uppercase: bool = False
    #: One box of ``back_color`` behind the lines, ``shadow_px`` wider than them on each side.
    boxed: bool = False

    def __post_init__(self) -> None:
        parsed_aspect = parse_aspect_ratio(self.aspect)
        _require_ass_field_token(self.name, "CaptionStyle.name")
        _require_ass_field_token(self.font.family, "CaptionStyle.font")
        for k in ("play_res_x", "play_res_y", "font_size", "max_chars_per_line", "max_lines"):
            _require_int(getattr(self, k), f"CaptionStyle.{k}", minimum=1)
        for k in _ASS_COLOR_ATTRS:
            _require_ass_color(getattr(self, k), f"CaptionStyle.{k}")
        outline = _require_float(self.outline_px, "CaptionStyle.outline_px")
        shadow = _require_float(self.shadow_px, "CaptionStyle.shadow_px")
        if _require_int(self.alignment, "CaptionStyle.alignment", minimum=1) > 9:
            raise _invalid(f"CaptionStyle.alignment must be in 1..9, got {self.alignment}")
        for k in ("margin_l", "margin_r", "margin_v", "margin_top"):
            _require_int(getattr(self, k), f"CaptionStyle.{k}", minimum=0)
        if self.margin_l + self.margin_r >= self.play_res_x:
            raise _invalid("CaptionStyle horizontal margins must be smaller than play_res_x")
        if self.margin_v >= self.play_res_y or self.margin_top >= self.play_res_y:
            raise _invalid("CaptionStyle vertical margins must be smaller than play_res_y")
        for k in ("highlight_active_word", "uppercase", "boxed"):
            if not isinstance(getattr(self, k), bool):
                raise _invalid(f"CaptionStyle.{k} must be bool")
        object.__setattr__(self, "aspect", parsed_aspect)
        object.__setattr__(self, "outline_px", outline)
        object.__setattr__(self, "shadow_px", shadow)

    @property
    def effective_margin_v(self) -> int:
        """Vertical ASS margin: top safe clearance for top alignments, else bottom."""
        return self.margin_top if self.alignment in (7, 8, 9) else self.margin_v

    @property
    def edge_px(self) -> float:
        """How far the outline or the box reaches past the letters."""
        return self.shadow_px if self.boxed else self.outline_px


def default_caption_style(
    aspect: AspectRatio | str = "16:9",
    width: int | None = None,
    height: int | None = None,
    *,
    highlight_active_word: bool = False,
    alignment: int = 2,
) -> CaptionStyle:
    """Build an aspect-aware safe-area caption style scaled to ``(width, height)``."""
    parsed = parse_aspect_ratio(aspect)
    default_w, default_h, mh_frac, mv_frac, mt_frac, font_frac, max_chars = _ASPECT_SPECS[parsed]
    res_x = default_w if width is None else _require_int(width, "width", minimum=1)
    res_y = default_h if height is None else _require_int(height, "height", minimum=1)
    short_edge = min(res_x, res_y)
    scale = short_edge / 1080.0
    margin_h = min(round(res_x * mh_frac), max(0, (res_x - 1) // 2))
    return CaptionStyle(
        name="Default",
        aspect=parsed,
        play_res_x=res_x,
        play_res_y=res_y,
        font_size=max(12, round(short_edge * font_frac)),
        outline_px=round(max(1.0, 3.0 * scale), 2),
        shadow_px=round(max(0.5, 1.5 * scale), 2),
        alignment=alignment,
        margin_l=margin_h,
        margin_r=margin_h,
        margin_v=min(round(res_y * mv_frac), res_y - 1),
        margin_top=min(round(res_y * mt_frac), res_y - 1),
        highlight_active_word=highlight_active_word,
        max_chars_per_line=max_chars,
        max_lines=DEFAULT_MAX_LINES,
    )


def _wrap_words(
    words: Sequence[CaptionWord], max_chars_per_line: int, max_lines: int
) -> tuple[CaptionLine, ...] | None:
    lines = wrapped([word.text for word in words], max_chars_per_line, max_lines)
    if lines is None:
        return None
    return tuple(CaptionLine(tuple(words[start:end])) for start, end in lines)


_CueWords = tuple[list[CaptionWord], tuple[CaptionLine, ...]]


def _clamp_words_to_cue(
    lines: tuple[CaptionLine, ...], cue_start: float, cue_end: float
) -> tuple[CaptionLine, ...]:
    cursor = cue_start
    out: list[CaptionLine] = []
    for line in lines:
        clamped: list[CaptionWord] = []
        for word in line.words:
            w_start = max(cursor, min(cue_end, word.start_sec))
            w_end = max(w_start, min(cue_end, word.end_sec))
            cursor = w_start
            clamped.append(replace(word, start_sec=w_start, end_sec=w_end))
        out.append(CaptionLine(tuple(clamped)))
    return tuple(out)


def _cue_spans(groups: Sequence[_CueWords], cfg: CaptionChunkConfig) -> list[tuple[float, float]]:
    """When each cue is up, one after the other.

    A cue stays until its words are said, also when another person starts before that. The
    other one's cue then comes late, and shares the time with the next cue. It is never much
    late, and is up before the last word of all is said, where the video may end.
    """
    starts = [words[0].start_sec for words, _ in groups]
    said = [max(word.end_sec for word in words) for words, _ in groups]
    lengths = [
        min(max(end - start, cfg.min_cue_duration_sec), cfg.max_cue_duration_sec)
        for start, end in zip(starts, said, strict=True)
    ]
    reads = [sum(columns(line.text) for line in lines) / _READ_PER_SEC for _, lines in groups]
    # When each cue has to be up, so that it and those after it have time to be read.
    due = max(said, default=0.0)
    latest: list[float] = []
    for start in reversed(starts):
        due = max(start, min(start + _MOST_LATE_SEC, due - cfg.min_cue_duration_sec))
        latest.append(due)
    latest.reverse()
    spans: list[tuple[float, float]] = []
    for idx, (start, length) in enumerate(zip(starts, lengths, strict=True)):
        shown = max(start, spans[-1][1]) if spans else start
        end = shown + length
        if idx + 1 < len(groups):
            following, its_length = starts[idx + 1], lengths[idx + 1]
            if shown == start:
                end = min(end, max(said[idx], following))
            else:
                room = following + its_length - shown
                share = length * min(1.0, room / (length + its_length))
                end = shown + max(share, cfg.min_cue_duration_sec)
            end = max(end, shown + min(reads[idx], length))
            shortest = min(shown + _SHORTEST_SEC, following + _MOST_LATE_SEC)
            end = min(end, max(latest[idx + 1], shortest))
        spans.append((shown, max(end, shown + 0.01)))
    return spans


def _finalize_monotonic_cues(
    groups: Sequence[_CueWords], cfg: CaptionChunkConfig
) -> tuple[CaptionCue, ...]:
    spans = _cue_spans(groups, cfg)
    return tuple(
        CaptionCue(
            idx + 1,
            start,
            end,
            _clamp_words_to_cue(lines, start, end),
            group_words[0].speaker_id,
        )
        for idx, ((group_words, lines), (start, end)) in enumerate(zip(groups, spans, strict=True))
    )


def build_caption_cues(
    words: Sequence[CaptionWord],
    *,
    config: CaptionChunkConfig | None = None,
    max_chars_per_line: int | None = None,
    max_lines: int | None = None,
    max_cue_duration_sec: float | None = None,
    pause_split_sec: float | None = None,
    min_cue_duration_sec: float | None = None,
    split_on_speaker_change: bool | None = None,
) -> tuple[CaptionCue, ...]:
    """Group timed words into strictly monotonic, non-overlapping 1-to-N line cues."""
    base = config if config is not None else CaptionChunkConfig()
    cfg = CaptionChunkConfig(
        max_chars_per_line=_pick(max_chars_per_line, base.max_chars_per_line),
        max_lines=_pick(max_lines, base.max_lines),
        max_cue_duration_sec=_pick(max_cue_duration_sec, base.max_cue_duration_sec),
        pause_split_sec=_pick(pause_split_sec, base.pause_split_sec),
        min_cue_duration_sec=_pick(min_cue_duration_sec, base.min_cue_duration_sec),
        split_on_speaker_change=_pick(split_on_speaker_change, base.split_on_speaker_change),
    )

    groups = [cue for turn in _readable_turns(_turns(words, cfg)) for cue in _split_turn(turn, cfg)]
    groups.sort(key=lambda group: group[0][0].start_sec)
    return _finalize_monotonic_cues(groups, cfg)


def _parts(word: CaptionWord, until: float) -> Iterator[CaptionWord]:
    """*word* where lines can break, such as one corrected to several, with its time shared out.

    It ends by *until*, when the same person's next word starts.
    """
    texts = unbreakable_parts(word.text)
    ends = list(accumulate(map(len, texts)))
    per_letter = (min(word.end_sec, until) - word.start_sec) / ends[-1]
    for text, end in zip(texts, ends, strict=True):
        yield replace(
            word,
            text=text,
            start_sec=word.start_sec + (end - len(text)) * per_letter,
            end_sec=word.start_sec + end * per_letter,
        )


def _turns(words: Sequence[CaptionWord], cfg: CaptionChunkConfig) -> list[list[CaptionWord]]:
    """What each person says without a pause, by when they start."""
    spoken = [
        replace(word, text=text)
        for word in words
        if not word.ignored and (text := clean_text(word.text))
    ]
    spoken.sort(key=lambda word: word.start_sec)
    # Each person's turns, with the end of the last one.
    turns: list[list[CaptionWord]] = []
    current: dict[str | None, tuple[list[CaptionWord], float]] = {}
    for word in spoken:
        speaker = word.speaker_id if cfg.split_on_speaker_change else None
        turn, end = current.get(speaker, ([], -math.inf))
        if word.start_sec - end > cfg.pause_split_sec:
            turn = []
            turns.append(turn)
        turn.append(word)
        current[speaker] = (turn, max(end, word.end_sec))
    return turns


def _readable_turns(turns: Sequence[list[CaptionWord]]) -> Iterator[list[CaptionWord]]:
    """*turns* without the interjections, each split where another person answers in a pause."""
    spans = [(turn[0].start_sec, max(word.end_sec for word in turn)) for turn in turns]
    # An interjection without length still lies in someone's word.
    spans = [(start, max(end, start + 0.01)) for start, end in spans]
    said = [(word.start_sec, word.end_sec) for turn in turns for word in turn]
    turn_of = [number for number, turn in enumerate(turns) for _ in turn]
    near_words = HalfOpenIntervalIndex.build(said)
    near_turns = HalfOpenIntervalIndex.build(spans)
    # The turns that stay, with the middle of each answer inside them.
    kept: dict[int, list[float]] = {}
    # By start, since who talks first interjects nothing. Of two at once the longer one stays.
    for number in sorted(range(len(turns)), key=lambda n: (spans[n][0], -spans[n][1])):
        start, end = spans[number]
        others = [
            said[i] for i in near_words.overlapping_ordinals(start, end) if turn_of[i] in kept
        ]
        talked_over = sum(b - a for a, b in intersect_intervals([(start, end)], others))
        if talked_over * 2 <= end - start:
            for i in near_turns.overlapping_ordinals(start, end):
                if i in kept and spans[i][0] < start and end < spans[i][1]:
                    kept[i].append((start + end) / 2)
        elif end - start <= _INTERJECTION_SEC:
            continue
        kept[number] = []
    for number, middles in kept.items():
        turn = turns[number]
        starts = [word.start_sec for word in turn]
        splits = [bisect_left(starts, middle) for middle in sorted(middles)]
        yield from (turn[a:b] for a, b in pairwise([0, *splits, len(turn)]) if a < b)


def _unbroken(turn: Sequence[CaptionWord]) -> Iterator[list[CaptionWord]]:
    """The words of *turn*, or their parts, in groups between which a line can break."""
    group: list[CaptionWord] = []
    nexts = [*(word.start_sec for word in turn[1:]), math.inf]
    for part in chain.from_iterable(map(_parts, turn, nexts)):
        if group and can_break(group[-1].text, part.text):
            yield group
            group = []
        group.append(part)
    yield group


def _split_turn(turn: Sequence[CaptionWord], cfg: CaptionChunkConfig) -> Iterator[_CueWords]:
    cue: list[CaptionWord] = []
    lines: tuple[CaptionLine, ...] = ()
    for group in _unbroken(turn):
        fitting = None
        if cue and group[-1].end_sec - cue[0].start_sec <= cfg.max_cue_duration_sec:
            fitting = _wrap_words([*cue, *group], cfg.max_chars_per_line, cfg.max_lines)
        if fitting is None:
            if cue:
                yield cue, lines
            cue, fitting = [], (CaptionLine(tuple(group)),)
        cue.extend(group)
        lines = fitting
    yield cue, lines


def format_ass_timestamp(seconds: float) -> str:
    """Format finite non-negative seconds as overflow-safe ASS ``H:MM:SS.cc``."""
    total_s, cs = divmod(_to_ticks(seconds, 100), 100)
    return f"{total_s // 3600}:{(total_s // 60) % 60:02d}:{total_s % 60:02d}.{cs:02d}"


def format_srt_timestamp(seconds: float) -> str:
    """Format finite non-negative seconds as overflow-safe SRT ``HH:MM:SS,mmm``."""
    total_s, ms = divmod(_to_ticks(seconds, 1000), 1000)
    return f"{total_s // 3600:02d}:{(total_s // 60) % 60:02d}:{total_s % 60:02d},{ms:03d}"


def format_vtt_timestamp(seconds: float) -> str:
    """Format finite non-negative seconds as overflow-safe WebVTT ``HH:MM:SS.mmm``."""
    return format_srt_timestamp(seconds).replace(",", ".")


def _shown(text: str, style: CaptionStyle) -> str:
    return text.upper() if style.uppercase else text


def _ass_word(word: CaptionWord, style: CaptionStyle) -> str:
    return escape_ass_text(_shown(word.text, style))


def _line_tags(cue: CaptionCue, style: CaptionStyle) -> tuple[str, ...]:
    """Makes a line smaller that would pass the margins, such as a long web address."""
    room = style.play_res_x - style.margin_l - style.margin_r
    lines = [_shown(line.text, style) for line in cue.lines]
    sizes = [max(1, min(style.font_size, int(room / text_width(line)))) for line in lines]
    return style.font.line_tags(list(zip(lines, sizes, strict=True)), style.font_size)


def _color_tags(letters: str, outline: str) -> str:
    return f"{{\\1c&H{letters[4:]}&\\3c&H{outline[4:]}&}}"


def _ass_text(cue: CaptionCue, style: CaptionStyle, *, said: int | None = None) -> str:
    """The words of *cue*, with the one at index *said* in the highlight color."""
    on = _color_tags(style.highlight_color, style.highlight_outline_color)
    off = _color_tags(style.primary_color, style.outline_color)
    lines = []
    for line, tag in zip(cue.lines, _line_tags(cue, style), strict=True):
        words = [_ass_word(word, style) for word in line.words]
        here = said if said is not None and 0 <= said < len(words) else None
        lines.append(tag + marked_line(words, here, on, off))
        said = None if said is None else said - len(words)
    return "\\N".join(lines)


def _word_turns(cue: CaptionCue, start_cs: int, end_cs: int) -> Iterator[tuple[int, int, int]]:
    """Each word's index with the centiseconds until the next word, from *start_cs* to *end_cs*."""
    turns = [min(end_cs, max(start_cs, _to_ticks(w.start_sec, 100))) for w in cue.words]
    turns[0] = start_cs
    at = start_cs
    for index, until in enumerate([*turns[1:], end_cs]):
        if until > at:
            yield index, at, until
            at = until


@dataclass(frozen=True, slots=True)
class KeepClear:
    """Rows of the frame that captions leave free from *start_sec* until *end_sec*."""

    start_sec: float
    end_sec: float
    top: int
    bottom: int


def raised_margins(
    cues: Sequence[CaptionCue], style: CaptionStyle, keep_clear: Sequence[KeepClear]
) -> tuple[int, ...]:
    """The bottom margin that lifts each cue over *keep_clear*, 0 where it can stay.

    A cue is lifted for all of its time, so it never jumps while someone reads it. One that
    would leave the frame stays where it is.
    """
    if style.alignment > 3 or not keep_clear:
        return (0,) * len(cues)
    # The lowest first, so that a caption lifted over one also clears the next.
    areas = sorted(keep_clear, key=lambda area: -area.bottom)
    # Whether a cue moves goes by the most lines any of them has, so that short and long ones
    # take turns at one height while a title is up.
    lines = max((len(cue.lines) for cue in cues), default=0)
    line_height = style.font.size(style.font_size) * _LINE_HEIGHT
    height = math.ceil(lines * line_height + style.edge_px)
    return tuple(_raised_margin(cue, style, areas, height) for cue in cues)


def _raised_margin(
    cue: CaptionCue, style: CaptionStyle, areas: Sequence[KeepClear], height: int
) -> int:
    margin = style.margin_v
    reach = math.ceil(style.shadow_px) if style.boxed else 0
    for area in areas:
        bottom = style.play_res_y - margin + reach
        meets = area.start_sec < cue.end_sec and area.end_sec > cue.start_sec
        if meets and area.top < bottom and area.bottom > bottom - height:
            margin = style.play_res_y - area.top + style.font_size // 4 + reach
    if margin == style.margin_v or margin + height > style.play_res_y:
        return 0
    return margin


def iter_ass_cues(cues: Sequence[CaptionCue]) -> Iterator[tuple[CaptionCue, int, int]]:
    """Each cue with the centiseconds an ASS script shows it for, one after the other."""
    prev_end_cs = 0
    for cue in cues:
        start_cs = max(prev_end_cs, _to_ticks(cue.start_sec, 100))
        end_cs = max(start_cs + 1, _to_ticks(cue.end_sec, 100))
        prev_end_cs = end_cs
        yield cue, start_cs, end_cs


def render_ass(
    cues: Sequence[CaptionCue],
    style: CaptionStyle | None = None,
    *,
    title: str = "ShareCut Captions",
    margins: Sequence[int] | None = None,
) -> str:
    """Render cues into a deterministic ASS v4+ script for ``libass``.

    *margins* holds the bottom margin of each cue that leaves its usual place, 0 for the others.
    """
    st = style if style is not None else default_caption_style()
    safe_title = clean_text(title) or "ShareCut Captions"
    bold_flag = -1 if st.font.bold else 0
    # Border style 4 draws one box around all lines, with the shadow as its padding.
    border = f"4,0,{st.shadow_px:g}" if st.boxed else f"1,{st.outline_px:g},{st.shadow_px:g}"

    lines: list[str] = [
        f"[Script Info]\nTitle: {safe_title}",
        "ScriptType: v4.00+\nWrapStyle: 2\nScaledBorderAndShadow: yes",
        f"PlayResX: {st.play_res_x}\nPlayResY: {st.play_res_y}",
        f"\n[V4+ Styles]\nFormat: {_ASS_STYLE_FIELDS}",
        (
            f"Style: {st.name},{st.font.family},{st.font.size(st.font_size)},{st.primary_color},{st.secondary_color},"
            f"{st.outline_color},{st.back_color},{bold_flag},0,0,0,100,100,0,0,"
            f"{border},{st.alignment},"
            f"{st.margin_l},{st.margin_r},{st.effective_margin_v},1"
        ),
        "\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    raised = margins if margins is not None else (0,) * len(cues)
    for (cue, start_cs, end_cs), margin in zip(iter_ass_cues(cues), raised, strict=True):
        speaker = clean_text(cue.speaker_id.replace(",", " ")) if cue.speaker_id else ""
        turns: Iterable[tuple[int | None, int, int]] = [(None, start_cs, end_cs)]
        if st.highlight_active_word:
            turns = _word_turns(cue, start_cs, end_cs)
        for said, from_cs, until_cs in turns:
            when = (
                f"{format_ass_timestamp(from_cs / 100.0)},{format_ass_timestamp(until_cs / 100.0)}"
            )
            text = _ass_text(cue, st, said=said)
            lines.append(f"Dialogue: 0,{when},{st.name},{speaker},0,0,{margin},,{text}")
    return "\n".join(lines) + "\n"


def _iter_ms_cues(cues: Sequence[CaptionCue]) -> Iterator[tuple[int, CaptionCue, float, float]]:
    prev_end_ms = 0
    for idx, cue in enumerate(cues, start=1):
        start_ms = max(prev_end_ms, _to_ticks(cue.start_sec, 1000))
        end_ms = max(start_ms + 1, _to_ticks(cue.end_sec, 1000))
        prev_end_ms = end_ms
        yield idx, cue, start_ms / 1000.0, end_ms / 1000.0


def render_srt(cues: Sequence[CaptionCue]) -> str:
    """Render cues into an injection-safe SubRip (SRT) document."""
    if not cues:
        return ""
    blocks = []
    for idx, cue, start, end in _iter_ms_cues(cues):
        timing = f"{format_srt_timestamp(start)} --> {format_srt_timestamp(end)}"
        blocks.append(
            "\n".join((str(idx), timing, *(escape_srt_text(ln.text) for ln in cue.lines)))
        )
    return "\n\n".join(blocks) + "\n"


def render_vtt(cues: Sequence[CaptionCue]) -> str:
    """Render cues into an injection-safe WebVTT document."""
    if not cues:
        return "WEBVTT\n"
    blocks = ["WEBVTT"]
    for _, cue, start, end in _iter_ms_cues(cues):
        timing = f"{format_vtt_timestamp(start)} --> {format_vtt_timestamp(end)}"
        blocks.append("\n".join((timing, *(escape_vtt_text(ln.text) for ln in cue.lines))))
    return "\n\n".join(blocks) + "\n"


def captions_digest(
    cues: Sequence[CaptionCue],
    style: CaptionStyle | None = None,
    *,
    fmt: CaptionFormat = "ass",
) -> str:
    """Return a deterministic SHA-256 hex digest for hashed video render plans (VID-04)."""
    if fmt == "ass":
        rendered = render_ass(cues, style)
    elif fmt == "srt":
        rendered = render_srt(cues)
    elif fmt == "vtt":
        rendered = render_vtt(cues)
    else:
        raise _invalid(f"unsupported caption format {fmt!r}; expected 'ass', 'srt', or 'vtt'")
    cue_rows = []
    for cue in cues:
        w_rows = [
            [[w.text, _to_ticks(w.start_sec, 1000), _to_ticks(w.end_sec, 1000)] for w in ln.words]
            for ln in cue.lines
        ]
        cue_rows.append(
            [
                cue.index,
                _to_ticks(cue.start_sec, 1000),
                _to_ticks(cue.end_sec, 1000),
                cue.speaker_id,
                w_rows,
            ]
        )
    envelope = {"fmt": fmt, "rendered": rendered, "cues": cue_rows}
    raw = json.dumps(envelope, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


__all__ = [
    "DEFAULT_MAX_CHARS_PER_LINE",
    "DEFAULT_MAX_CUE_DURATION_SEC",
    "DEFAULT_MAX_LINES",
    "DEFAULT_MIN_CUE_DURATION_SEC",
    "DEFAULT_PAUSE_SPLIT_SEC",
    "CaptionChunkConfig",
    "CaptionCue",
    "CaptionFormat",
    "CaptionLine",
    "CaptionStyle",
    "CaptionWord",
    "build_caption_cues",
    "captions_digest",
    "default_caption_style",
    "format_ass_timestamp",
    "format_srt_timestamp",
    "format_vtt_timestamp",
    "render_ass",
    "render_srt",
    "render_vtt",
]
