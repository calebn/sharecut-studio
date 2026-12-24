"""Which frames and stretches of a session have someone speaking in them (#1055)."""

from __future__ import annotations

import math

import numpy as np

from podcast_mcp.engines.lane_window import CLOCK_EPS_SEC
from podcast_mcp.engines.level_profile import LEVEL_FRAME_SEC


def frames_in(spans: list[tuple[float, float]], frames: int) -> np.ndarray:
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
