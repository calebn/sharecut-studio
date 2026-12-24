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
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from typing import Literal, TypeVar

from podcast_mcp.engines.video_fonts import INTER, VideoFontFace
from podcast_mcp.engines.video_reframe import AspectRatio, parse_aspect_ratio
from podcast_mcp.util.coded_error import CodedValueError

CaptionFormat = Literal["ass", "srt", "vtt"]
_T = TypeVar("_T")

DEFAULT_MAX_CHARS_PER_LINE = 36
DEFAULT_MAX_LINES = 2
#: What a line of text takes, in font sizes.
_LINE_HEIGHT = 1.25
#: About as wide as they are high, like the letters of Chinese and Japanese: the dash, the
#: ellipsis and the wide Cyrillic letters too.
_WIDE_CHARS = frozenset(
    "MWmw@%\u2014\u2026\u0428\u0429\u0416\u041c\u042e\u0424\u0448\u0449\u0436\u043c\u044e\u0444"
)
DEFAULT_MAX_CUE_DURATION_SEC = 4.5
DEFAULT_PAUSE_SPLIT_SEC = 0.65
DEFAULT_MIN_CUE_DURATION_SEC = 0.25

_ASS_COLOR_RE = re.compile(r"^&H[0-9A-Fa-f]{8}$")
_ARROW_RUN_RE = re.compile(r"-{2,}>")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WORD_JOINER = "\u2060"
_RIGHT_ARROW = "\u2192"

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
    cleaned = _CONTROL_CHARS_RE.sub("", value).strip()
    if not cleaned or any(ch in cleaned for ch in (",", "\r", "\n", "{", "}")):
        raise _invalid(f"{name} must be non-empty and free of commas, braces, or line breaks")
    return cleaned


def _normalize_word_text(raw: str) -> str:
    return " ".join(_CONTROL_CHARS_RE.sub("", raw).split())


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
        if not self.words or not _normalize_word_text(" ".join(w.text for w in self.words)):
            raise _invalid("CaptionLine must contain at least one non-blank word")

    @property
    def text(self) -> str:
        """Plain single-line text joined by single spaces."""
        return " ".join(word.text for word in self.words)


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
    words: Sequence[CaptionWord],
    max_chars_per_line: int,
    max_lines: int,
) -> tuple[CaptionLine, ...] | None:
    if not words:
        return None
    full_len = sum(len(w.text) for w in words) + len(words) - 1
    if full_len <= max_chars_per_line or len(words) == 1:
        return (CaptionLine(words=tuple(words)),)

    if max_lines == 2:
        best: tuple[int, int, int] | None = None
        for idx in range(1, len(words)):
            left_len = sum(len(w.text) for w in words[:idx]) + idx - 1
            right_len = sum(len(w.text) for w in words[idx:]) + (len(words) - idx) - 1
            if left_len <= max_chars_per_line and right_len <= max_chars_per_line:
                cand = (abs(left_len - right_len), 0 if left_len >= right_len else 1, idx)
                if best is None or cand < best:
                    best = cand
        if best is not None:
            return (CaptionLine(tuple(words[: best[2]])), CaptionLine(tuple(words[best[2] :])))

    packed: list[list[CaptionWord]] = []
    cur: list[CaptionWord] = []
    cur_len = 0
    for word in words:
        wlen = len(word.text)
        if not cur:
            cur, cur_len = [word], wlen
        elif cur_len + 1 + wlen <= max_chars_per_line:
            cur.append(word)
            cur_len += 1 + wlen
        else:
            packed.append(cur)
            cur, cur_len = [word], wlen
    if cur:
        packed.append(cur)
    return None if len(packed) > max_lines else tuple(CaptionLine(tuple(ln)) for ln in packed)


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


def _finalize_monotonic_cues(
    groups: Sequence[tuple[list[CaptionWord], tuple[CaptionLine, ...]]], cfg: CaptionChunkConfig
) -> tuple[CaptionCue, ...]:
    min_step = 0.01
    spans: list[tuple[float, float]] = []
    for idx, (group_words, _) in enumerate(groups):
        start = max(group_words[0].start_sec, spans[-1][1]) if spans else group_words[0].start_sec
        raw_end = max(w.end_sec for w in group_words)
        end = min(max(raw_end, start + cfg.min_cue_duration_sec), start + cfg.max_cue_duration_sec)
        if idx + 1 < len(groups):
            next_start = groups[idx + 1][0][0].start_sec
            fallback = min(max(raw_end, start + min_step), start + cfg.max_cue_duration_sec)
            end = min(end, next_start) if next_start > start else fallback
        spans.append((start, max(end, start + min_step)))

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

    cleaned: list[tuple[float, int, CaptionWord]] = []
    for pos, word in enumerate(words):
        if word.ignored:
            continue
        text = _normalize_word_text(word.text)
        if text:
            cleaned.append((word.start_sec, pos, replace(word, text=text)))
    if not cleaned:
        return ()

    cleaned.sort(key=lambda item: (item[0], item[1]))
    groups: list[tuple[list[CaptionWord], tuple[CaptionLine, ...]]] = []
    cur_words: list[CaptionWord] = []
    cur_lines: tuple[CaptionLine, ...] = ()

    for _, _, word in cleaned:
        if not cur_words:
            cur_words, cur_lines = [word], (CaptionLine((word,)),)
            continue
        speaker_changed = cfg.split_on_speaker_change and word.speaker_id != cur_words[0].speaker_id
        pause_exceeded = (word.start_sec - cur_words[-1].end_sec) > cfg.pause_split_sec
        dur_exceeded = (
            max(word.end_sec, word.start_sec) - cur_words[0].start_sec
        ) > cfg.max_cue_duration_sec
        candidate = (
            None
            if (speaker_changed or pause_exceeded or dur_exceeded)
            else _wrap_words([*cur_words, word], cfg.max_chars_per_line, cfg.max_lines)
        )
        if candidate is None:
            groups.append((cur_words, cur_lines))
            cur_words, cur_lines = [word], (CaptionLine((word,)),)
        else:
            cur_words.append(word)
            cur_lines = candidate

    if cur_words:
        groups.append((cur_words, cur_lines))
    return _finalize_monotonic_cues(groups, cfg)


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


def escape_ass_text(text: str) -> str:
    """Escape untrusted text so it can never inject ASS override tags or line breaks."""
    # Composed, as ``VideoFontFace.for_line`` looks for its letters.
    composed = unicodedata.normalize("NFC", _normalize_word_text(text))
    escaped = composed.replace("\\", f"\\{_WORD_JOINER}")
    return escaped.replace("{", "[").replace("}", "]")


def escape_srt_text(text: str) -> str:
    """Normalize untrusted single-line text for SRT cue bodies."""
    return _ARROW_RUN_RE.sub(_RIGHT_ARROW, _normalize_word_text(text))


def escape_vtt_text(text: str) -> str:
    """Escape untrusted single-line text for WebVTT cue bodies."""
    normalized = _ARROW_RUN_RE.sub(_RIGHT_ARROW, _normalize_word_text(text))
    return normalized.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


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


def _format_ass_highlight_payload(
    cue: CaptionCue, style: CaptionStyle, *, start_cs: int, end_cs: int
) -> str:
    total_cs = max(1, end_cs - start_cs)
    flat_words = cue.words
    lead_cs = max(0, min(total_cs, _to_ticks(flat_words[0].start_sec, 100) - start_cs))
    remaining = total_cs - lead_cs

    durations: list[int] = []
    cursor = lead_cs
    for idx in range(len(flat_words)):
        end_c = (
            total_cs
            if idx == len(flat_words) - 1
            else max(
                cursor, min(total_cs, _to_ticks(flat_words[idx + 1].start_sec, 100) - start_cs)
            )
        )
        durations.append(max(0, end_c - cursor))
        cursor += durations[-1]
    if remaining > 0 and sum(durations) != remaining:
        durations[-1] += remaining - sum(durations)

    prefix = f"{{\\k{lead_cs}}}" if lead_cs > 0 else ""
    word_idx = 0
    rendered_lines: list[str] = []
    for line, tag in zip(cue.lines, _line_tags(cue, style), strict=True):
        parts = [tag]
        for pos, word in enumerate(line.words):
            parts.append(
                f"{{\\k{durations[word_idx]}}}{' ' if pos > 0 else ''}{_ass_word(word, style)}"
            )
            word_idx += 1
        rendered_lines.append("".join(parts))
    return prefix + "\\N".join(rendered_lines)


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
    safe_title = _normalize_word_text(title) or "ShareCut Captions"
    primary_col = st.highlight_color if st.highlight_active_word else st.primary_color
    secondary_col = st.primary_color if st.highlight_active_word else st.secondary_color
    bold_flag = -1 if st.font.bold else 0
    # Border style 4 draws one box around all lines, with the shadow as its padding.
    border = f"4,0,{st.shadow_px:g}" if st.boxed else f"1,{st.outline_px:g},{st.shadow_px:g}"

    lines: list[str] = [
        f"[Script Info]\nTitle: {safe_title}",
        "ScriptType: v4.00+\nWrapStyle: 2\nScaledBorderAndShadow: yes",
        f"PlayResX: {st.play_res_x}\nPlayResY: {st.play_res_y}",
        f"\n[V4+ Styles]\nFormat: {_ASS_STYLE_FIELDS}",
        (
            f"Style: {st.name},{st.font.family},{st.font.size(st.font_size)},{primary_col},{secondary_col},"
            f"{st.outline_color},{st.back_color},{bold_flag},0,0,0,100,100,0,0,"
            f"{border},{st.alignment},"
            f"{st.margin_l},{st.margin_r},{st.effective_margin_v},1"
        ),
        "\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    raised = margins if margins is not None else (0,) * len(cues)
    for (cue, start_cs, end_cs), margin in zip(iter_ass_cues(cues), raised, strict=True):
        speaker = _normalize_word_text(cue.speaker_id.replace(",", " ")) if cue.speaker_id else ""
        if st.highlight_active_word:
            payload = _format_ass_highlight_payload(cue, st, start_cs=start_cs, end_cs=end_cs)
        else:
            payload = "\\N".join(
                tag + " ".join(_ass_word(w, st) for w in ln.words)
                for ln, tag in zip(cue.lines, _line_tags(cue, st), strict=True)
            )
        start_s = format_ass_timestamp(start_cs / 100.0)
        end_s = format_ass_timestamp(end_cs / 100.0)
        lines.append(f"Dialogue: 0,{start_s},{end_s},{st.name},{speaker},0,0,{margin},,{payload}")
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
    "escape_ass_text",
    "escape_srt_text",
    "escape_vtt_text",
    "format_ass_timestamp",
    "format_srt_timestamp",
    "format_vtt_timestamp",
    "render_ass",
    "render_srt",
    "render_vtt",
    "text_width",
]
