"""A small picture of what the show has on screen at one moment, for a comment about it (#6044)."""

from __future__ import annotations

import logging
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from podcast_mcp.engines.ffmpeg.video_picture_args import ThumbnailTile, build_thumbnail_args
from podcast_mcp.engines.video_cache import CACHE_BUCKET_RELPATHS
from podcast_mcp.engines.video_plan_layers import Rect, crop_shown, layout_for, slot_rects
from podcast_mcp.engines.video_proxy_plan import PROXY_TIER_SPECS, ProxyTier
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.video import FrameBox
from podcast_mcp.services.media._drawn_picture import draw_picture
from podcast_mcp.services.media.review_picture_plan import (
    PicturePlan,
    ShownMoment,
    ShownTile,
    moment_shown_at,
    plan_at,
)
from podcast_mcp.services.media.see_through_clip import draw_see_through_clip
from podcast_mcp.services.media.video_proxies import VideoProxyService
from podcast_mcp.services.media.video_review_picture import ReviewPictureAspectRatio
from podcast_mcp.util.coded_error import CodedValueError

log = logging.getLogger(__name__)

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

ReadPreview = Callable[[str, str], Path]


def draw_shown_frame(
    shown: EpisodeProject | PicturePlan,
    ws_root: Path,
    at_sec: float,
    *,
    ffmpeg_bin: str | None = None,
    preview: ReadPreview | None = None,
) -> bytes:
    """A JPEG of the cameras on screen at *at_sec*, or of the b-roll over them, read from their
    cached previews.

    A camera without a preview has no picture yet, since decoding its original for every comment
    would hold up the computer that is also playing the show. Only b-roll that can be seen through
    is read from its original, once, as its preview hides what is under it. Stills, name titles
    and captions are left out: at this size their words can't be read.
    """
    read = preview or whole_previews(ws_root)
    plan = plan_at(shown, at_sec)
    moment = moment_shown_at(plan, at_sec)
    width, height = _SIZES[moment.shape]
    places = slot_rects(layout_for(len(moment.tiles)), width, height)
    if moment.clip is not None:
        shown_tiles = [preview_tile(read, moment.clip, Rect(0, 0, width, height))]
    else:
        shown_tiles = [
            preview_tile(read, tile, dest) for tile, dest in zip(moment.tiles, places, strict=True)
        ]
    tiles = [tile for tile in shown_tiles if tile is not None]
    if not tiles:
        raise CodedValueError("This camera has no preview yet.", code="not_found")
    over = _see_through_clips(plan, moment, ws_root, at_sec)
    return draw_tiles(tiles, width, height, over, ffmpeg_bin=ffmpeg_bin)


def _see_through_clips(
    plan: PicturePlan, moment: ShownMoment, ws_root: Path, at_sec: float
) -> list[bytes]:
    """The b-roll that the picture can be seen through. One that can't be drawn is left out."""
    drawn: list[bytes] = []
    for layer in moment.over:
        assert plan.over is not None
        into_sec = at_sec - layer.overlay.start
        try:
            drawn.append(draw_see_through_clip(plan, plan.over, layer, ws_root, into_sec))
        except CodedValueError as exc:
            log.info("Leaving b-roll out of the picture beside a comment: %s", exc)
    return drawn


def whole_previews(ws_root: Path) -> ReadPreview:
    """The previews as they are, with footage that the show doesn't play. Not for a guest."""
    previews = VideoProxyService(ws_root)
    return lambda fp, key: previews.resolve_guest_review_picture_asset(fp, key).path


def draw_tiles(
    tiles: Sequence[ThumbnailTile],
    width: int,
    height: int,
    over: Sequence[bytes] = (),
    *,
    ffmpeg_bin: str | None = None,
) -> bytes:
    """A JPEG of *tiles*, with the pictures *over* laid over them all."""
    with tempfile.TemporaryDirectory(prefix="sharecut-over-") as name:
        pictures = []
        for n, data in enumerate(over):
            path = Path(name) / f"{n}.png"
            path.write_bytes(data)
            pictures.append(path)
        return draw_picture(
            lambda ffmpeg, picture: build_thumbnail_args(
                tiles, picture, over=pictures, width=width, height=height, ffmpeg_bin=ffmpeg
            ),
            ffmpeg_bin=ffmpeg_bin,
        )


def preview_tile(
    preview: ReadPreview, shown: ShownTile, dest: Rect, tiers: Sequence[ProxyTier] = _TIERS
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
    for tier in tiers:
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
