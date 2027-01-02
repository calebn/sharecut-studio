"""Which frames and stretches of a session have someone speaking in them (#1055)."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Iterable

import numpy as np

from podcast_mcp.engines.lane_window import CLOCK_EPS_SEC, Placement
from podcast_mcp.engines.level_profile import LEVEL_FRAME_SEC


def frames_in(spans: Iterable[tuple[float, float]], frames: int) -> np.ndarray:
    """The frames of a ``frames``-long grid whose centre lies inside any of ``spans``."""
    inside = np.zeros(frames + 1, dtype=np.int32)
    for lo, hi in spans:
        first = max(0, math.ceil(lo / LEVEL_FRAME_SEC - 0.5))
        last = min(frames, math.ceil(hi / LEVEL_FRAME_SEC - 0.5))
        if last > first:
            inside[first] += 1
            inside[last] -= 1
    return np.cumsum(inside[:frames]) > 0


class Speaking:
    """The stretches of session time in which anyone is speaking: every dialogue recording's
    live words on the session clock, padded."""

    def __init__(self, spans: list[tuple[float, float]]) -> None:
        merged: list[list[float]] = []
        for lo, hi in sorted(spans):
            if merged and lo <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], hi)
            else:
                merged.append([lo, hi])
        self._starts = np.array([m[0] for m in merged])
        self._ends = np.array([m[1] for m in merged])
        self._starts_list = [m[0] for m in merged]
        self._ends_list = [m[1] for m in merged]

    def gap_around(self, lo: float, hi: float) -> float | None:
        """The length of the stretch around ``[lo, hi)`` in which nobody speaks, from the end of
        the last span before it to the start of the first after; ``None`` when a span overlaps
        it or none follows."""
        bounds = self.bounds_around(lo, hi)
        return None if bounds is None else bounds[1] - bounds[0]

    def bounds_around(self, lo: float, hi: float) -> tuple[float, float] | None:
        """Where the stretch :meth:`gap_around` measures starts and ends."""
        before = int(np.searchsorted(self._ends, lo + CLOCK_EPS_SEC, side="right"))
        after = int(np.searchsorted(self._starts, hi - CLOCK_EPS_SEC, side="left"))
        if before != after or after >= self._starts.size:
            return None
        return float(self._ends[before - 1]) if before else 0.0, float(self._starts[after])

    def within(self, lo: float, hi: float) -> list[tuple[float, float]]:
        """Each stretch of speech that overlaps ``[lo, hi)``, whole."""
        first = int(np.searchsorted(self._ends, lo, side="right"))
        last = int(np.searchsorted(self._starts, hi, side="left"))
        return [
            (float(a), float(b))
            for a, b in zip(self._starts[first:last], self._ends[first:last], strict=True)
        ]

    def covers(self, times: np.ndarray) -> np.ndarray:
        if self._starts.size == 0:
            return np.zeros(times.shape, dtype=bool)
        at = np.searchsorted(self._starts, times, side="right") - 1
        return (at >= 0) & (times < self._ends[np.maximum(at, 0)])


def silent_frames_for_placements(
    placements: Iterable[Placement],
    speaking: Speaking,
    frames: int,
) -> np.ndarray:
    """Return a read-only mask of frames played while ``speaking`` is silent."""
    images_diff = np.zeros(frames + 1, dtype=np.int32)
    quiet_diff = np.zeros(frames + 1, dtype=np.int32)
    starts = speaking._starts_list
    ends = speaking._ends_list
    n_iv = len(starts)
    frame_sec = LEVEL_FRAME_SEC
    for p in placements:
        hi_src = min(p.src_end, frames * frame_sec)
        first = max(0, math.ceil(p.src_start / frame_sec - 0.5))
        last = min(frames, math.ceil(hi_src / frame_sec - 0.5))
        if last <= first:
            continue
        images_diff[first] += 1
        images_diff[last] -= 1
        quiet_diff[first] += 1
        quiet_diff[last] -= 1
        if not n_iv:
            continue
        tl_start, src_start = p.tl_start, p.src_start
        offset = tl_start - src_start
        tl_first = tl_start + ((first + 0.5) * frame_sec - src_start)
        tl_last = tl_start + ((last - 0.5) * frame_sec - src_start)
        j_lo = max(0, bisect_right(starts, tl_first) - 1)
        j_hi = bisect_right(starts, tl_last)
        for j in range(j_lo, j_hi):
            s, e = starts[j], ends[j]
            k_lo = max(first, math.ceil((s - offset) / frame_sec - 0.5) - 1)
            while k_lo < last and tl_start + ((k_lo + 0.5) * frame_sec - src_start) < s:
                k_lo += 1
            k_hi = min(last, math.ceil((e - offset) / frame_sec - 0.5) + 2)
            while k_hi > k_lo and tl_start + ((k_hi - 0.5) * frame_sec - src_start) >= e:
                k_hi -= 1
            if k_hi > k_lo:
                quiet_diff[k_lo] -= 1
                quiet_diff[k_hi] += 1
    images = np.cumsum(images_diff[:frames])
    quiet = np.cumsum(quiet_diff[:frames])
    result = (images > 0) & (quiet == images)
    result.setflags(write=False)
    return result
