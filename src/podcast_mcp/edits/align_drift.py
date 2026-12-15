"""Where a lane's clean clock drift puts its clips (#5589).

A recorder whose clock runs fast or slow trails the reference by a latency that grows
steadily: 80 ppm is 48 ms across a 600 s episode, so one offset leaves each end 24 ms off.
The latency solve (``engines/bleed_latency.py``) gives such a lane a line,
``latency(t) = latency_at_zero_sec + line_rate_sec_per_sec * t`` over timeline seconds,
and a clip on that line gets a new start and a ``drift_ppm`` rate on its timing map, which
the renderer and the web player play as a varispeed.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple

from podcast_mcp.engines import bleed_latency
from podcast_mcp.models import Clip
from podcast_mcp.models.clip_timing import ClipTiming


class DriftLine(NamedTuple):
    """A lane plays ``at_zero_sec + rate * t`` seconds late at timeline second ``t``."""

    at_zero_sec: float
    rate: float


def _span(clips: Sequence[Clip]) -> float:
    return max(c.timeline_end for c in clips) - min(c.timeline_start for c in clips)


def lane_rate_counts(
    clips: Sequence[Clip],
    found: bleed_latency.TrackLatency,
    settings: bleed_latency.LatencySettings,
) -> bool:
    """Whether the lane's measured line drifts: it moves more than the tolerance across the
    lane's span (as a pair's trend must to read as drift), inside the realistic limit.

    The tolerance, not the deadband, keeps a steady lane's slope noise (about 14 ppm a pair
    over ten minutes) from reading as a rate when another lane drifts.
    """
    rate = found.line_rate_sec_per_sec
    if not clips or rate is None or found.latency_at_zero_sec is None:
        return False
    return (
        abs(rate) * _span(clips) > settings.tolerance_sec
        and abs(rate) <= bleed_latency.MAX_LINEAR_DRIFT_RATE
    )


def lane_drifts(
    clips: Sequence[Clip],
    found: bleed_latency.TrackLatency,
    settings: bleed_latency.LatencySettings,
) -> bool:
    """Whether a lane's clips carry a rate, or its measured line drifts.

    The step search reads the lane's media on its own clock, where a clean drift reads as a
    staircase of steps, so such a lane is not stepped.
    """
    if any(c.timing is not None and c.timing.drift_ppm for c in clips):
        return True
    return lane_rate_counts(clips, found, settings)


def drift_line(
    found: bleed_latency.TrackLatency,
    clip: Clip,
    lane: Sequence[Clip],
    measured_move: float,
    settings: bleed_latency.LatencySettings,
) -> DriftLine | None:
    """The clip's latency line when its lane drifts, or the clip already drifts.

    Whether the lane drifts is judged over the whole lane (``lane``), so every clip of a
    drifting lane goes on the line, short ones included. A clip that already carries a
    rate keeps it when its lane only needs a steady move, so moving it never drops its
    drift; inside the deadband (``aligned``) it is kept as it is. A clip with steps is left
    to the steady path. The solve measured each lane moved by ``measured_move``, so its
    line's seconds run that much later than where the clip sits now.
    """
    if found.latency_sec is None or (clip.timing is not None and clip.timing.steps):
        return None
    if lane_rate_counts(lane, found, settings):
        rate = found.line_rate_sec_per_sec or 0.0
        return DriftLine((found.latency_at_zero_sec or 0.0) + rate * measured_move, rate)
    if clip.timing is None or found.reason == "aligned":
        return None
    return DriftLine(found.latency_sec, 0.0)


def drift_placement(clip: Clip, line: DriftLine) -> tuple[float, ClipTiming | None, str]:
    """``(shift at source_start, timing, detail suffix)`` for the clip on its lane's line.

    Source second ``s`` sits at ``tl(s)`` (``Clip.source_to_timeline``, a line of slope
    ``scale`` through the clip's start) and moves to ``tl(s) - (at_zero + rate * tl(s))``, again a line: the clip starts at
    ``timeline_start * (1 - rate) - at_zero`` and plays at ``scale * (1 - rate)``. The rate
    is stored to 0.1 ppm, under 0.1 ms across an hour. A slip of the source start (the clip
    keeps its timeline window) moves the line by the slip times the rate, microseconds for
    a latency.
    """
    scale = clip.time_scale * (1.0 - line.rate)
    ppm = round((scale - 1.0) * 1e6, 1)
    start = clip.timeline_start * (1.0 - line.rate) - line.at_zero_sec
    timing = ClipTiming(steps=[], drift_ppm=ppm) if ppm else None
    return start - clip.source_start, timing, f"; clock drift {ppm:+.1f} ppm" if ppm else ""
