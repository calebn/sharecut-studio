"""The looks a program's captions can have (#6037)."""

from __future__ import annotations

from dataclasses import replace
from typing import Final

from podcast_mcp.engines.video_captions import CaptionStyle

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
        back_color="&H59000000",
        shadow_px=max(2.0, round(smaller.font_size * 0.25)),
    )


_LOOKS: Final = {"bold": _bold, "clean": _clean}


def with_caption_look(style: CaptionStyle, look: str | None) -> CaptionStyle:
    """*style* in the look a project names. A name from before there were looks changes nothing."""
    change = _LOOKS.get(look or "")
    return style if change is None else change(style)


__all__ = ["with_caption_look"]
