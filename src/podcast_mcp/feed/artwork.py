"""The show's artwork file: the copy an export set holds, and whether podcast apps take the picture."""

from __future__ import annotations

import filecmp
from pathlib import Path
from typing import BinaryIO

from podcast_mcp.export.names import sanitize_export_stem
from podcast_mcp.feed.urls import art_extension

ART_MIN_PX = 1400
ART_MAX_PX = 3000

_PNG = b"\x89PNG\r\n\x1a\n"
_JPEG = b"\xff\xd8"
# Every start-of-frame marker: C4, C8 and CC in the same row mean something else.
_JPEG_FRAMES = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
_JPEG_BARE = frozenset({0x01, *range(0xD0, 0xD9)})


def cover_file_name(project_name: str, source: str) -> str:
    """The name the show's artwork file takes in this episode's export set."""
    return f"{sanitize_export_stem(project_name)}.cover{art_extension(source)}"


def is_copied(source: Path, copy: Path) -> bool:
    try:
        return copy.is_file() and filecmp.cmp(source, copy, shallow=False)
    except OSError:
        return False


def picture_size(path: Path) -> tuple[int, int] | None:
    """Width and height of a PNG or JPEG from its header, or None when it is neither."""
    try:
        with path.open("rb") as file:
            head = file.read(24)
            if head.startswith(_PNG) and head[12:16] == b"IHDR" and len(head) == 24:
                return int.from_bytes(head[16:20]), int.from_bytes(head[20:24])
            if head.startswith(_JPEG):
                file.seek(2)
                return _jpeg_size(file)
    except OSError:
        pass
    return None


def _jpeg_size(file: BinaryIO) -> tuple[int, int] | None:
    while file.read(1) == b"\xff":
        while (marker := file.read(1)) == b"\xff":
            pass
        if not marker:
            return None
        if marker[0] in _JPEG_BARE:
            continue
        length = int.from_bytes(file.read(2))
        if marker[0] in _JPEG_FRAMES:
            frame = file.read(5)
            if len(frame) < 5:
                return None
            return int.from_bytes(frame[3:5]), int.from_bytes(frame[1:3])
        if length < 2:
            return None
        file.seek(length - 2, 1)
    return None


def artwork_problem(path: Path) -> str | None:
    """Why podcast apps would refuse the picture, as a sentence."""
    size = picture_size(path)
    if size is None or 0 in size:
        return f"{path.name} can't be read as a picture. Choose a JPEG or PNG."
    if size[0] == size[1] and ART_MIN_PX <= size[0] <= ART_MAX_PX:
        return None
    return (
        f"The artwork is {size[0]} by {size[1]} pixels. "
        f"It must be square, {ART_MIN_PX} to {ART_MAX_PX} pixels."
    )
