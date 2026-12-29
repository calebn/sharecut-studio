"""Where a camera file belongs by its timecode, from files that are in place already (#6033).

Two timecodes can be compared only where one clock made both. Nothing in a file says so: a camera's
clock can be off by a minute, or stand still between two recordings. So a place is sure only where
files that are in place show that the clock is shared and runs on. Otherwise it is one to look at.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction

from podcast_mcp.engines.video_sync import parse_smpte_timecode
from podcast_mcp.util.coded_error import CodedValueError

#: A file starts anywhere in a frame, so two that share a clock can be this many apart.
_AGREE_FRAMES = 2.0
#: Two cameras that one button started agree without a shared clock. So do two files without a
#: pause between them on a clock that stands still in a pause.
_APART_SEC = 1.0
#: From a shorter file the speed of the clock is not known well enough to count on with it.
_SPEED_FROM_SEC = 600.0
_FULL_HOUR = re.compile(r"\d\d:00:00[:;]00\Z")


@dataclass(frozen=True)
class FileClock:
    """What the clock of a camera reads where a file starts, in seconds that really pass."""

    at_sec: float
    #: When it is back at 0.
    day_sec: float
    frame_sec: float
    #: It counts 24 or 30 frames as a second at 23.976 or 29.97, so it is 3.6 s an hour late.
    slow: bool
    #: Someone set it to a full hour for this recording, so it tells no time of day.
    preset: bool

    def later_than(self, other: FileClock) -> float:
        """How much more it reads, over midnight if that is nearer."""
        half = self.day_sec / 2.0
        return (self.at_sec - other.at_sec + half) % self.day_sec - half


def clock_rate(timecode: str, fps: Fraction, track_fps: Fraction | None) -> Fraction | None:
    """The frames a second that *timecode* counts in a file of *fps*, or None if it can't be told.

    Above 30 a camera may count only every second frame. *track_fps* is what the file says of it.
    """
    if track_fps is not None:
        return fps / max(1, round(fps / track_fps))
    if not timecode[-2:].isdecimal():
        return None
    whole, frame = round(fps), int(timecode[-2:])
    certain = whole <= 30 or frame == 0 or (whole <= 60 and 2 * frame >= whole)
    return fps if certain else None


def file_clock(timecode: str, rate: Fraction) -> FileClock | None:
    """The clock behind *timecode*, or None for one that no camera writes at that rate."""
    try:
        at = parse_smpte_timecode(timecode, float(rate))
        last = parse_smpte_timecode(f"23:59:59{timecode[-3]}{round(rate) - 1:02d}", float(rate))
    except CodedValueError:
        return None
    slow = timecode[-3] == ":" and rate.denominator != 1
    frame = float(1 / rate)
    return FileClock(at, last + frame, frame, slow, _FULL_HOUR.match(timecode) is not None)


@dataclass(frozen=True)
class Placed:
    """Where a file starts in the recording, and the seconds of that for one of the camera."""

    start_sec: float
    speed: float


@dataclass(frozen=True)
class ClockedFile:
    camera_id: str
    clock: FileClock
    length_sec: float
    #: None for one that is not in place, or only by a timecode.
    placed: Placed | None = None


@dataclass(frozen=True)
class ClockPlace(Placed):
    #: Other files prove that the clock is shared. Without that the place is worth a look.
    sure: bool


def place_by_clock(file: ClockedFile, others: Sequence[ClockedFile]) -> ClockPlace | None:
    """Where *file* starts by its clock and the *others* of the show, or None if they don't tell.

    Those of its own camera count alone, if some are in place. All that count have to agree.
    """
    preset = {one.camera_id for one in (file, *others) if one.clock.preset}
    if file.camera_id in preset:
        return None
    fit = [
        one for one in others if one.camera_id not in preset and one.clock.slow == file.clock.slow
    ]
    placed = [one for one in fit if one.placed is not None]
    own = [one for one in placed if one.camera_id == file.camera_id]
    count = own or placed
    if not count:
        return None
    near = min(count, key=lambda one: abs(file.clock.later_than(one.clock)))
    if not all(_agree(near, one) for one in count):
        return None
    sure = any(_share_a_clock(one, other) for one in count for other in placed) or (
        len(own) > 1
        and _runs_in_a_pause(own, [file, *(f for f in fit if f.camera_id == file.camera_id)])
    )
    return ClockPlace(_start_by(near, file.clock), _speed(near), sure)


def _speed(one: ClockedFile) -> float:
    if one.placed is None or one.length_sec < _SPEED_FROM_SEC:
        return 1.0
    return one.placed.speed


def _start_by(one: ClockedFile, clock: FileClock) -> float:
    assert one.placed is not None
    return one.placed.start_sec + clock.later_than(one.clock) * _speed(one)


def _agree(one: ClockedFile, other: ClockedFile) -> bool:
    assert other.placed is not None
    off = abs(_start_by(one, other.clock) - other.placed.start_sec)
    return off <= _AGREE_FRAMES * max(one.clock.frame_sec, other.clock.frame_sec)


def _share_a_clock(one: ClockedFile, other: ClockedFile) -> bool:
    """Whether two cameras that began at different moments agree."""
    return (
        one.camera_id != other.camera_id
        and abs(other.clock.later_than(one.clock)) > _APART_SEC
        and _agree(one, other)
    )


def _runs_in_a_pause(own: Sequence[ClockedFile], files: Sequence[ClockedFile]) -> bool:
    """Whether the camera of *files* paused between two of its *own* that are in place.

    They agree, so its clock went on meanwhile. One that stands still leaves no gap.
    """
    zero = own[0].clock
    at = [one.clock.later_than(zero) for one in own]
    end = min(at)
    for start, length in sorted((one.clock.later_than(zero), one.length_sec) for one in files):
        if min(at) <= start <= max(at):
            if start - end > _APART_SEC:
                return True
            end = max(end, start + length)
    return False
