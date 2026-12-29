"""The show's artwork file: the copy an export set holds, and whether podcast apps take the picture."""

from __future__ import annotations

import filecmp
from pathlib import Path
from typing import BinaryIO, NamedTuple

from podcast_mcp.export.names import sanitize_export_stem
from podcast_mcp.feed.urls import art_extension

ART_MIN_PX = 1400
ART_MAX_PX = 3000

_PNG = b"\x89PNG\r\n\x1a\n"
_JPEG = b"\xff\xd8"
_PNG_CLEAR_COLOR, _PNG_PIXELS, _PNG_END = b"tRNS", b"IDAT", b"IEND"
_JPEG_END = b"\xff\xd9"
_PNG_WITH_ALPHA = (4, 6)  # the color types of its header
# Every start-of-frame marker: C4, C8 and CC in the same row mean something else.
_JPEG_FRAMES = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
_JPEG_BARE = frozenset({0x01, *range(0xD0, 0xD9)})


def cover_file_name(project_name: str, source: str) -> str:
    """The name the show's artwork file takes in this episode's export set."""
    return (
        f"{sanitize_export_stem(project_name)}.cover{_kind(Path(source)) or art_extension(source)}"
    )


def _kind(path: Path) -> str | None:
    """The ending that fits what *path* holds: podcast apps go by both, and they must agree."""
    try:
        with path.open("rb") as file:
            head = file.read(len(_PNG))
    except OSError:
        return None
    return ".png" if head == _PNG else ".jpg" if head.startswith(_JPEG) else None


def is_copied(source: Path, copy: Path) -> bool:
    try:
        return copy.is_file() and filecmp.cmp(source, copy, shallow=False)
    except OSError:
        return False


class _Picture(NamedTuple):
    width: int
    height: int
    wrong: str | None = None
    """What podcast apps don't take, apart from its size."""


def _picture(path: Path) -> _Picture | None:
    """A PNG or JPEG from its header, or None when it is neither, or cut off before its end."""
    try:
        with path.open("rb") as file:
            head = file.read(26)
            if head.startswith(_PNG) and head[12:16] == b"IHDR" and len(head) == 26:
                before, pixels, rest = file.read().partition(_PNG_PIXELS)
                if not pixels or _PNG_END not in rest:
                    return None
                clear = head[25] in _PNG_WITH_ALPHA or _PNG_CLEAR_COLOR in before
                wrong = "has a transparent layer" if clear else None
                return _Picture(int.from_bytes(head[16:20]), int.from_bytes(head[20:24]), wrong)
            if head.startswith(_JPEG):
                file.seek(2)
                picture = _jpeg(file)
                # A small picture inside its header has an end of its own.
                return picture if _JPEG_END in file.read() else None
    except OSError:
        pass
    return None


def _jpeg(file: BinaryIO) -> _Picture | None:
    while file.read(1) == b"\xff":
        while (marker := file.read(1)) == b"\xff":
            pass
        if not marker:
            return None
        if marker[0] in _JPEG_BARE:
            continue
        length = int.from_bytes(file.read(2))
        if marker[0] in _JPEG_FRAMES:
            frame = file.read(6)
            if len(frame) < 6:
                return None
            wrong = "has the colors of print (CMYK)" if frame[5] == 4 else None
            return _Picture(int.from_bytes(frame[3:5]), int.from_bytes(frame[1:3]), wrong)
        if length < 2:
            return None
        file.seek(length - 2, 1)
    return None


def artwork_problem(path: Path) -> str | None:
    """Why podcast apps would refuse the picture, as a sentence."""
    picture = _picture(path)
    if picture is None or 0 in (picture.width, picture.height):
        return f"{path.name} can't be read as a picture. Choose a JPEG or PNG."
    if picture.width != picture.height or not ART_MIN_PX <= picture.width <= ART_MAX_PX:
        return (
            f"The artwork is {picture.width} by {picture.height} pixels. "
            f"It must be square, {ART_MIN_PX} to {ART_MAX_PX} pixels."
        )
    if picture.wrong is not None:
        return f"The artwork {picture.wrong}. Save it as an RGB picture without transparency."
    return None
