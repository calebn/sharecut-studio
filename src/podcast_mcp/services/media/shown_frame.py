"""A small picture of what the show has on screen at one moment, for a comment about it (#6044)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

from podcast_mcp.engines.ffmpeg.video_args import ThumbnailTile, build_thumbnail_args
from podcast_mcp.engines.video_cache import CACHE_BUCKET_RELPATHS
from podcast_mcp.engines.video_plan_layers import Rect, crop_shown, layout_for, slot_rects
from podcast_mcp.engines.video_proxy_plan import PROXY_TIER_SPECS, ProxyTier
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.video import FrameBox
from podcast_mcp.services.media._drawn_picture import draw_picture
from podcast_mcp.services.media.review_picture_plan import (
    PicturePlan,
    ShownTile,
    moment_shown_at,
)
from podcast_mcp.services.media.video_proxies import VideoProxyService
from podcast_mcp.services.media.video_review_picture import ReviewPictureAspectRatio
from podcast_mcp.util.coded_error import CodedValueError

#: 180 pixels high, on even sides.
_SIZES: Mapping[ReviewPictureAspectRatio, tuple[int, int]] = {
    "16:9": (320, 180),
    "9:16": (102, 180),
}
_LAST_FRAME_SEC = 1e-3
# A moment a rounding error before a segment is the first of it.
_ROUNDING_SEC = 1e-6
# The smallest first: it is the quickest to read and every size is above the thumbnail's.
_TIERS: tuple[ProxyTier, ...] = ("proxy_360p", "proxy_540p")


def draw_shown_frame(
    shown: EpisodeProject | PicturePlan,
    ws_root: Path,
    at_sec: float,
    *,
    ffmpeg_bin: str | None = None,
    preview: Callable[[str, str], Path] | None = None,
) -> bytes:
    """A JPEG of the cameras on screen at *at_sec*, or of the b-roll over them, read from their
    cached previews.

    Only previews are read. A camera without one has no picture yet, since decoding its original
    for every comment would hold up the computer that is also playing the show. Stills, name
    titles and captions are left out: their originals would have to be read, and at this size
    their words can't be.
    """
    previews = VideoProxyService(ws_root)
    read = preview or (lambda fp, key: previews.resolve_guest_review_picture_asset(fp, key).path)
    moment = moment_shown_at(shown, at_sec)
    width, height = _SIZES[moment.shape]
    places = slot_rects(layout_for(len(moment.tiles)), width, height)
    clips = (_tile(read, clip, Rect(0, 0, width, height)) for clip in moment.clips)
    clip = next((found for found in clips if found is not None), None)
    cameras = [_tile(read, tile, dest) for tile, dest in zip(moment.tiles, places, strict=True)]
    tiles = [clip] if clip is not None else [tile for tile in cameras if tile is not None]
    if not tiles:
        raise CodedValueError("This camera has no preview yet.", code="not_found")
    return draw_picture(
        lambda ffmpeg, picture: build_thumbnail_args(
            tiles, picture, width=width, height=height, ffmpeg_bin=ffmpeg
        ),
        ffmpeg_bin=ffmpeg_bin,
    )


def _tile(
    preview: Callable[[str, str], Path], shown: ShownTile, dest: Rect
) -> ThumbnailTile | None:
    """The moment of a cached preview segment that *shown* has on screen, if there is one."""
    file, tile = shown.file, shown.tile
    if file is None:
        return None
    crop = None
    if tile is not None and not tile.whole:
        box = FrameBox(aspect="16:9", cx=tile.cx, cy=tile.cy, zoom=tile.zoom)
        crop = crop_shown((tile.width, tile.height), (dest.w, dest.h), box)
    # A frame held past the file's end is its last one.
    in_file = min(shown.file_sec, max(0.0, file.duration_sec - _LAST_FRAME_SEC))
    for tier in _TIERS:
        spec = PROXY_TIER_SPECS[tier]
        step = spec.segment_duration_sec
        index = int((in_file + _ROUNDING_SEC) // step)
        key = "/".join((*CACHE_BUCKET_RELPATHS[spec.cache_bucket], f"seg_{index:05d}.mp4"))
        try:
            segment = preview(file.fp, key)
        except CodedValueError:
            continue
        start = index * step
        length = min(step, file.duration_sec - start)
        return ThumbnailTile(
            segment, max(0.0, in_file - start), length, (dest.x, dest.y, dest.w, dest.h), crop
        )
    return None
