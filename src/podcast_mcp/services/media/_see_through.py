"""Whether the show can be seen through a picture, such as a logo on nothing."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from podcast_mcp.engines.ffmpeg.video_picture_args import build_see_through_probe_args
from podcast_mcp.engines.video_image_probe import probe_image_file
from podcast_mcp.services.media._drawn_picture import draw_picture
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import file_revision_key

#: A screenshot can have an alpha channel in which every pixel is solid, give or take a rounding.
_SOLID = 250


def picture_is_see_through(path: Path) -> bool:
    """Whether some part of the image at *path* lets through what is under it."""
    info = probe_image_file(path)
    if info is None or info.codec not in ("png", "webp"):
        return False
    return _looked_at(path, file_revision_key(path))


@lru_cache(maxsize=256)
def _looked_at(path: Path, _revision: str) -> bool:
    try:
        solid = draw_picture(
            lambda ffmpeg, out: build_see_through_probe_args(path, out, ffmpeg_bin=ffmpeg)
        )
    except CodedValueError:
        return False  # The render that needs it says what is wrong with the file.
    return min(solid) < _SOLID
