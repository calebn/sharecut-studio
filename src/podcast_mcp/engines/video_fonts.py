"""The fonts that name titles and captions can have. Their files are in ``podcast_mcp/fonts/video``."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from podcast_mcp.models.video import VideoFont

# As the inside of a regular expression's [...]: what our fonts besides Inter all draw,
# then the alphabets that only some of them have.
_LATIN: Final = (
    " -~\u00a0-\u012b\u012e-\u0131\u0134-\u0165\u0168-\u017e\u0218-\u021b\u200b-\u200f"
    "\u2013\u2014\u2018-\u201a\u201c-\u201e\u2020-\u2022\u2026\u2030\u2039\u203a\u2060\u20ac\u2122"
)
_VIETNAMESE: Final = "\u01a0\u01a1\u01af\u01b0\u1ea0-\u1ef9"
_CYRILLIC: Final = "\u0400-\u045f\u0490\u0491"
_GREEK: Final = "\u0384-\u03ce"


@dataclass(frozen=True, slots=True)
class VideoFontFace:
    """How a script for ``libass`` asks for a font."""

    family: str
    #: How much larger than Inter it is set, so that its letters look about as large.
    scale: float = 1.0
    #: Off for a font with one weight, which libass would smear to make it bold.
    bold: bool = True
    #: The characters it draws, or None for Inter, which draws whatever none of the others can.
    draws: str | None = None

    def size(self, inter_size: int) -> int:
        """The size at which it looks like Inter does at *inter_size*."""
        return round(inter_size * self.scale)

    def for_line(self, text: str) -> VideoFontFace:
        """This font, or Inter for a line with a letter that this one lacks.

        libass would take that letter from any font on the computer, or draw an empty box.
        """
        drawn = " ".join(unicodedata.normalize("NFC", text).split())
        if self.draws is None or re.fullmatch(f"[{self.draws}]*", drawn):
            return self
        return INTER

    def line_tags(self, lines: Sequence[tuple[str, int]], usual_size: int) -> tuple[str, ...]:
        """The tag before each line's text, for lines given with their sizes in Inter.

        A tag holds for the lines after it too, so either no line has one or all do.
        """
        faces = [self.for_line(text) for text, _ in lines]
        if any(face != self for face in faces):
            names = [f"\\fn{face.family}\\b{int(face.bold)}" for face in faces]
        elif any(size != usual_size for _, size in lines):
            names = [""] * len(lines)
        else:
            return ("",) * len(lines)
        return tuple(
            f"{{{name}\\fs{face.size(size)}}}"
            for name, face, (_, size) in zip(names, faces, lines, strict=True)
        )


INTER: Final = VideoFontFace("Inter")

VIDEO_FONTS: Final[Mapping[VideoFont, VideoFontFace]] = {
    "inter": INTER,
    "nunito": VideoFontFace("Nunito", 1.15, draws=_LATIN + _VIETNAMESE + _CYRILLIC),
    "source_serif": VideoFontFace(
        "Source Serif 4", 1.1, draws=_LATIN + _VIETNAMESE + _CYRILLIC + _GREEK
    ),
    "bebas_neue": VideoFontFace("Bebas Neue", 1.2, bold=False, draws=_LATIN),
}

__all__ = ["INTER", "VIDEO_FONTS", "VideoFontFace"]
