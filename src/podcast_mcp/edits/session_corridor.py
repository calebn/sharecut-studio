"""The original audio between two kept words, read against the room's reach (#1449)."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

import numpy as np

from podcast_mcp.edits.room_model import SMOOTH_SEC
from podcast_mcp.engines.lane_window import CLOCK_EPS_SEC
from podcast_mcp.engines.level_profile import LEVEL_FRAME_SEC


class CollarVerdict(Enum):
    QUIET = "quiet"
    ELEVATED = "elevated"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class OriginalCorridor:
    """The original audio between two words, in whole frames counted from the first word's
    release, so where the recording starts does not move them."""

    anchor_sec: float
    smoothed_levels: tuple[np.ndarray, ...]
    reach_of: Callable[[int, int], tuple[np.ndarray, ...] | None]

    def collar(self, lo: float, hi: float) -> CollarVerdict:
        if not math.isfinite(lo) or not math.isfinite(hi):
            return CollarVerdict.UNAVAILABLE
        slack = CLOCK_EPS_SEC / LEVEL_FRAME_SEC
        first = math.ceil((lo - self.anchor_sec) / LEVEL_FRAME_SEC - slack)
        last = math.floor((hi - self.anchor_sec) / LEVEL_FRAME_SEC + slack)
        if first < 0 or last - first < round(SMOOTH_SEC / LEVEL_FRAME_SEC):
            return CollarVerdict.UNAVAILABLE
        if last > self.smoothed_levels[0].size:
            return CollarVerdict.UNAVAILABLE
        reaches = self.reach_of(first, last)
        if reaches is None:
            return CollarVerdict.UNAVAILABLE
        quiet = all(
            np.all(levels[first:last] <= reach)
            for levels, reach in zip(self.smoothed_levels, reaches, strict=True)
        )
        return CollarVerdict.QUIET if quiet else CollarVerdict.ELEVATED
