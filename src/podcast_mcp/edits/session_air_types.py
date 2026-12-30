"""Value types for :mod:`podcast_mcp.edits.session_air`."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import NamedTuple

import numpy as np

from podcast_mcp.edits.room_model import Sound
from podcast_mcp.edits.sound_window import BandStats
from podcast_mcp.engines.level_profile import LEVEL_FRAME_SEC


class PauseAirSkip(Enum):
    """Why a pause trim has no span to give."""

    NO_AIR = "no_air"
    NO_ROOM = "no_room"


class SessionSound(NamedTuple):
    """A sound on the session clock, guard frames included."""

    lo: float
    hi: float
    removable: bool


@dataclass(frozen=True)
class PauseActivity:
    """One actual recording's content at its current lane placement."""

    track_id: str
    source_id: str | None
    media: Path | None
    lo: float
    hi: float


@dataclass(frozen=True)
class GeometricPause:
    """Geometric pause policy with independent kept-voice protection, without room proof."""

    activity: tuple[PauseActivity, ...]


@dataclass(frozen=True)
class MeasuredPause:
    """Placed content observed from kept voices and the same recording's two-band room."""

    activity: tuple[PauseActivity, ...]


class _Reading:
    """One recording's speech level, room and sounds, over the whole recording."""

    def __init__(
        self,
        speech_db: float | None,
        sounds: list[Sound],
        bands: tuple[BandStats, ...],
    ) -> None:
        self.speech_db = speech_db
        self.bands = bands
        self._lo = np.array([s.lo for s in sounds], dtype=np.float64) * LEVEL_FRAME_SEC
        self._hi = np.array([s.hi for s in sounds], dtype=np.float64) * LEVEL_FRAME_SEC
        self._removable = [s.removable for s in sounds]

    def between(self, lo_sec: float, hi_sec: float) -> list[tuple[float, float, bool]]:
        """The sounds touching ``[lo_sec, hi_sec)`` of the recording's own seconds, as seconds."""
        first = int(np.searchsorted(self._hi, lo_sec, side="right"))
        last = int(np.searchsorted(self._lo, hi_sec, side="left"))
        return [
            (float(self._lo[i]), float(self._hi[i]), self._removable[i]) for i in range(first, last)
        ]
