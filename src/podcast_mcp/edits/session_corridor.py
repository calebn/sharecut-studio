"""The original audio between two kept words, read against the room's reach (#1449)."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

import numpy as np

from podcast_mcp.edits.room_model import SMOOTH_SEC
from podcast_mcp.engines.level_profile import LEVEL_FRAME_SEC
from podcast_mcp.models.transcript import Transcript

# The slack an edge gets: one step of the 1 ms grid and a margin for the arithmetic.
SOUND_EDGE_TOL_SEC = 0.0011
PROPOSAL_COLLAR_MARGIN_DB = 0.025


def archived_spans(transcript: Transcript | None) -> list[tuple[float, float]]:
    """Where the words a cut took out of the transcript still sound in the recording."""
    kept = [] if transcript is None else [a.word for a in transcript.archived_words]
    return [(float(w.start), float(w.end)) for w in kept if not w.suppressed and w.end > w.start]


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

    def collar(self, lo: float, hi: float, *, proposing: bool = False) -> CollarVerdict:
        """Whether the audio from ``lo`` to ``hi`` stays under the room's reach in every band.

        A proposal needs it :data:`PROPOSAL_COLLAR_MARGIN_DB` under: an approved cut elsewhere
        moves the room line by a few hundredths of a dB, and a trim the proposal credited with
        a quiet collar must still read quiet when it is approved.
        """
        if not math.isfinite(lo) or not math.isfinite(hi):
            return CollarVerdict.UNAVAILABLE
        slack = SOUND_EDGE_TOL_SEC / LEVEL_FRAME_SEC
        first = math.ceil((lo - self.anchor_sec) / LEVEL_FRAME_SEC - slack)
        last = math.floor((hi - self.anchor_sec) / LEVEL_FRAME_SEC + slack)
        if first < 0 or last - first < round(SMOOTH_SEC / LEVEL_FRAME_SEC):
            return CollarVerdict.UNAVAILABLE
        if last > self.smoothed_levels[0].size:
            return CollarVerdict.UNAVAILABLE
        reaches = self.reach_of(first, last)
        if reaches is None:
            return CollarVerdict.UNAVAILABLE
        margin = PROPOSAL_COLLAR_MARGIN_DB if proposing else 0.0
        quiet = all(
            np.all(levels[first:last] <= reach - margin)
            for levels, reach in zip(self.smoothed_levels, reaches, strict=True)
        )
        return CollarVerdict.QUIET if quiet else CollarVerdict.ELEVATED
