"""Which native samples a clip piece plays, and where, on a reader's sample grid (#1258).

Every reader that turns clips into samples (the raw timeline projection, the placed lane
read, the peer guard's removed-sample spans) asks this module, so they cannot disagree on
the rounding. At a reader's rate ``r`` a piece plays source samples
``[round(source_start * r), round(source_end * r))``: its edges round in the source clock,
as the renderer's per-piece trim does, so a piece and the piece that starts where it ends
share one real boundary and neither loses nor repeats a sample. Its first sample lands on
timeline sample ``round(timeline_start * r)``, except that a piece whose timeline start
meets the previous piece's end is laid straight after it when that is within two samples of
its own rounded start (rounding a piece's length can move its end by one, and its start by one
more): pieces the render joins back to back (a ripple closed the gap) leave no overlap and no
hole, and no piece lies more than two samples from the timeline.

A piece of a clip with clock drift (#5589) plays its source samples stretched by ``scale``:
``count`` is the timeline samples it fills, ``source_count`` the source samples behind them,
and :func:`cell_samples` resamples one into the other.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from podcast_mcp.models.timeline import Clip

_CLOCK_EPS_SEC = 1e-6
_SNAP_SAMPLES = 2


@dataclass(frozen=True)
class Piece:
    """One stretch of a recording with finite bounds."""

    source_start: float
    source_end: float
    timeline_start: float
    timeline_end: float
    scale: float = 1.0  # timeline seconds per source second

    @classmethod
    def of(cls, clip: Clip) -> Piece:
        """A step-free clip (or one piece of a timed clip) as a piece."""
        return cls(
            clip.source_start,
            clip.source_end,
            clip.timeline_start,
            clip.timeline_end,
            clip.time_scale,
        )


@dataclass(frozen=True)
class PieceCells:
    """Where a piece's samples play: ``source_count`` samples from source sample ``first``
    fill ``count`` timeline samples from ``dest`` onward (the same number without drift)."""

    dest: int
    first: int
    count: int
    scale: float = 1.0

    @property
    def source_count(self) -> int:
        return self.count if self.scale == 1 else round(self.count / self.scale)

    @property
    def stop(self) -> int:
        return self.dest + self.count

    def clip_to(self, lo: int, hi: int) -> tuple[int, int] | None:
        """The timeline samples ``[k0, k1)`` of ``[lo, hi)`` this piece plays, if any."""
        k0, k1 = max(self.dest, lo), min(self.stop, hi)
        return (k0, k1) if k1 > k0 else None

    def source_of(self, timeline_sample: int) -> int:
        if self.scale == 1:
            return self.first + timeline_sample - self.dest
        return self.first + round((timeline_sample - self.dest) / self.scale)

    def timeline_of(self, source_sample: int) -> int:
        if self.scale == 1:
            return self.dest + source_sample - self.first
        return self.dest + round((source_sample - self.first) * self.scale)


def lay_out(pieces: Sequence[Piece], rate: int) -> list[PieceCells]:
    """The sample cells of ``pieces`` (in timeline order) at ``rate``."""
    cells: list[PieceCells] = []
    stops: dict[int, int] = {}
    append_cell = cells.append
    stops_get = stops.get
    isfinite = math.isfinite
    eps = _CLOCK_EPS_SEC
    snap = _SNAP_SAMPLES
    for piece in pieces:
        tl_start = piece.timeline_start
        tl_end = piece.timeline_end
        scale = piece.scale
        first = round(piece.source_start * rate)
        count = round(piece.source_end * rate) - first
        if count < 0:
            count = 0
        if scale != 1:
            count = round(count * scale)
        dest = round(tl_start * rate)
        tick = round(tl_start / eps)
        joined = stops_get(tick)
        if joined is None:
            joined = stops_get(tick - 1)
            if joined is None:
                joined = stops_get(tick + 1)
        if joined is not None and abs(joined - dest) <= snap:
            dest = joined
        append_cell(PieceCells(dest, first, count, scale))
        if isfinite(tl_end):
            stops[round(tl_end / eps)] = dest + count
    return cells


def _tick(seconds: float) -> int:
    return round(seconds / _CLOCK_EPS_SEC)


def _stop_meeting(stops: dict[int, int], timeline_start: float) -> int | None:
    """The timeline sample where the latest piece ending at ``timeline_start`` stops."""
    tick = round(timeline_start / _CLOCK_EPS_SEC)
    joined = stops.get(tick)
    if joined is not None:
        return joined
    joined = stops.get(tick - 1)
    if joined is not None:
        return joined
    return stops.get(tick + 1)


def stretch(samples: np.ndarray, count: int) -> np.ndarray:
    """``samples`` resampled along their first axis to ``count`` by linear interpolation.

    For analysis reads of a drifting clip: the ratio is within 0.1 %, so linear
    interpolation keeps every sample on its source instant.
    """
    if samples.shape[0] == count:
        return samples
    if samples.shape[0] == 0 or count <= 0:
        return np.zeros((max(0, count), *samples.shape[1:]), dtype=samples.dtype)
    at = np.linspace(0.0, samples.shape[0] - 1, count) if count > 1 else np.zeros(1)
    grid = np.arange(samples.shape[0])
    if samples.ndim == 1:
        return np.interp(at, grid, samples).astype(samples.dtype)
    columns = [np.interp(at, grid, samples[:, k]) for k in range(samples.shape[1])]
    return np.stack(columns, axis=1).astype(samples.dtype)


def cell_samples(source: np.ndarray, cell: PieceCells) -> np.ndarray:
    """The ``cell.count`` timeline samples a cell plays from its recording's ``source``."""
    return stretch(source[cell.first : cell.first + cell.source_count], cell.count)
