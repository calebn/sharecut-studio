"""The looks a program's captions can have (#6037)."""

from __future__ import annotations

import math
import re
from dataclasses import replace
from typing import Final

from podcast_mcp.engines.video_captions import CaptionStyle
from podcast_mcp.engines.video_fonts import VIDEO_FONTS
from podcast_mcp.models.video import VideoFont
from podcast_mcp.util.coded_error import CodedValueError

_HEX_RE = re.compile(r"\A#([0-9A-Fa-f]{6})([0-9A-Fa-f]{2})?\Z")
#: How much of the picture the box behind Clean captions covers.
_BOX_OPACITY = 0.65

#: How much wider capitals run than small letters in Inter Bold.
_CAPITALS_WIDER = 1.25
_BOLD_SCALE = 1.1
_CLEAN_SCALE = 0.85


def _sized(style: CaptionStyle, scale: float, *, wider: float = 1.0) -> CaptionStyle:
    """*style* with letters *scale* times as large and lines of about the same width."""
    return replace(
        style,
        font_size=max(12, round(style.font_size * scale)),
        max_chars_per_line=max(1, int(style.max_chars_per_line / (scale * wider))),
    )


def _bold(style: CaptionStyle) -> CaptionStyle:
    larger = _sized(style, _BOLD_SCALE, wider=_CAPITALS_WIDER)
    return replace(larger, uppercase=True, outline_px=round(style.outline_px * 1.5, 2))


def _clean(style: CaptionStyle) -> CaptionStyle:
    smaller = _sized(style, _CLEAN_SCALE)
    return replace(
        smaller,
        boxed=True,
        shadow_px=max(2.0, round(smaller.font_size * 0.25)),
    )


_LOOKS: Final = {"bold": _bold, "clean": _clean}


def with_caption_look(style: CaptionStyle, look: str | None) -> CaptionStyle:
    """*style* in the look a project names. A name from before there were looks changes nothing."""
    change = _LOOKS.get(look or "")
    return style if change is None else change(style)


def hex_to_ass_color(hex_color: str, *, opacity: float | None = None) -> str:
    """Convert ``#RRGGBB`` or ``#RRGGBBAA`` CSS hex into uppercase ASS ``&HAABBGGRR``."""
    if not isinstance(hex_color, str):
        raise CodedValueError("hex_color must be a string", code="invalid_arguments")
    match = _HEX_RE.fullmatch(hex_color.strip())
    if match is None:
        raise CodedValueError(f"invalid hex color {hex_color!r}", code="invalid_arguments")
    rgb, aa = match.group(1), match.group(2)
    r, g, b = int(rgb[0:2], 16), int(rgb[2:4], 16), int(rgb[4:6], 16)
    hex_alpha = 1.0 if aa is None else int(aa, 16) / 255.0
    if opacity is None:
        eff_opacity = hex_alpha
    else:
        if isinstance(opacity, bool) or not isinstance(opacity, (int, float)):
            raise CodedValueError("opacity must be a number", code="invalid_arguments")
        if not math.isfinite(float(opacity)):
            raise CodedValueError("opacity must be finite", code="invalid_arguments")
        clamped = max(0.0, min(1.0, float(opacity)))
        eff_opacity = clamped if aa is None else min(hex_alpha, clamped)
    ass_alpha = max(0, min(255, 255 - round(eff_opacity * 255.0)))
    return f"&H{ass_alpha:02X}{b:02X}{g:02X}{r:02X}"


def _is_dark(hex_color: str) -> bool:
    red, green, blue = (int(hex_color[at : at + 2], 16) for at in (1, 3, 5))
    return 0.299 * red + 0.587 * green + 0.114 * blue < 110


def _outline_of(letters: str) -> str:
    return hex_to_ass_color("#FFFFFF" if _is_dark(letters) else "#000000")


def with_caption_font(style: CaptionStyle, font: VideoFont) -> CaptionStyle:
    """*style* in a font that ShareCut brings, with letters that look as large."""
    return replace(style, font=VIDEO_FONTS[font])


def with_caption_colors(
    style: CaptionStyle, *, text: str, box: str, highlight: str
) -> CaptionStyle:
    """*style* in the show's own ``#RRGGBB`` colors. Dark letters get a light outline."""
    color = hex_to_ass_color(text)
    return replace(
        style,
        primary_color=color,
        secondary_color=color,
        highlight_color=hex_to_ass_color(highlight),
        outline_color=_outline_of(text),
        highlight_outline_color=_outline_of(highlight),
        back_color=hex_to_ass_color(box, opacity=_BOX_OPACITY) if style.boxed else style.back_color,
    )


__all__ = ["hex_to_ass_color", "with_caption_colors", "with_caption_font", "with_caption_look"]
