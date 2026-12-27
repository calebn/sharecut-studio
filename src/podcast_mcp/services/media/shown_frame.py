"""A small picture of what the show has on screen at one moment, for a comment about it (#6044)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from podcast_mcp.engines.ffmpeg.video_args import build_thumbnail_args
from podcast_mcp.engines.video_cache import CACHE_BUCKET_RELPATHS
from podcast_mcp.engines.video_proxy_plan import PROXY_TIER_SPECS, ProxyTier
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.services.media._drawn_picture import draw_picture
from podcast_mcp.services.media.review_picture_plan import PicturePlan, PlanFile, frame_shown_at
from podcast_mcp.services.media.video_proxies import VideoProxyService
from podcast_mcp.util.coded_error import CodedValueError

THUMBNAIL_HEIGHT = 180
_LAST_FRAME_SEC = 1e-3
# A moment a rounding error before a segment is the first of it.
_ROUNDING_SEC = 1e-6
# The smallest first: it is the quickest to read and every size is above the thumbnail's.
_TIERS: tuple[ProxyTier, ...] = ("proxy_360p", "proxy_540p")


class _PreviewFrame(NamedTuple):
    """One moment of a cached preview segment."""

    segment: Path
    at_sec: float
    length_sec: float


def draw_shown_frame(
    shown: EpisodeProject | PicturePlan,
    ws_root: Path,
    at_sec: float,
    *,
    ffmpeg_bin: str | None = None,
    preview: Callable[[str, str], Path] | None = None,
) -> bytes:
    """A JPEG of the camera on screen at *at_sec*, read from its cached preview.

    Only previews are read. A camera without one has no picture yet, since decoding its original
    for every comment would hold up the computer that is also playing the show.
    """
    previews = VideoProxyService(ws_root)
    frame = _preview_frame(
        preview or (lambda fp, key: previews.resolve_guest_review_picture_asset(fp, key).path),
        *frame_shown_at(shown, at_sec),
    )
    return draw_picture(
        lambda ffmpeg, picture: build_thumbnail_args(
            frame.segment,
            picture,
            frame.at_sec,
            height=THUMBNAIL_HEIGHT,
            length_sec=frame.length_sec,
            ffmpeg_bin=ffmpeg,
        ),
        ffmpeg_bin=ffmpeg_bin,
    )


def _preview_frame(
    preview: Callable[[str, str], Path], file: PlanFile, file_sec: float
) -> _PreviewFrame:
    # A frame held past the file's end is its last one.
    in_file = min(file_sec, max(0.0, file.duration_sec - _LAST_FRAME_SEC))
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
        return _PreviewFrame(
            segment, max(0.0, in_file - start), min(step, file.duration_sec - start)
        )
    raise CodedValueError("This camera has no preview yet.", code="not_found")
