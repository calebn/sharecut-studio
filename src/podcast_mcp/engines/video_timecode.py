"""Where a camera file belongs by its timecode, from files that are in place already (#6033).

Two timecodes can be compared only where one clock made both, and nothing in a file says so: a
camera's clock can be off by a minute, or stand still between two recordings. So a place that is
worked out here is only ever a proposal, for a person to take.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction

from podcast_mcp.engines.video_sync import parse_smpte_timecode
from podcast_mcp.util.coded_error import CodedValueError

#: The files of one take follow each other, give or take the frames that are rounded.
_OVERLAP_SEC = 0.5
#: From a shorter file the speed of the clock is not known well enough to count on with it.
_SPEED_FROM_SEC = 600.0
_FULL_HOUR = re.compile(r"\d\d:00:00[:;]00\Z")


@dataclass(frozen=True)
class FileClock:
    """What the clock of a camera reads where a file starts, in seconds that really pass."""

    at_sec: float
    #: When it is back at 0.
    day_sec: float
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
    return FileClock(at, last + float(1 / rate), slow, _FULL_HOUR.match(timecode) is not None)


@dataclass(frozen=True)
class Placed:
    """Where a file starts in the recording, and the seconds of that for one of the camera."""

    start_sec: float
    speed: float


@dataclass(frozen=True)
class ClockedFile:
    camera_id: str
    #: None for one whose timecode can't be read, or that has none.
    clock: FileClock | None
    #: Of the recording, with the pauses in it, for a file that is in place.
    length_sec: float
    #: None for one that the show doesn't use yet.
    placed: Placed | None = None


def place_by_clock(file: ClockedFile, others: Sequence[ClockedFile]) -> Placed | None:
    """Where *file* starts by its clock and that of the file in place that is nearest in time.

    One of its own camera, if there is any. None if no clock can be compared, or if the camera
    would have two files at once there. Then the other file gets no place by its clock either.
    """
    place = _by_nearest(file, others)
    if place is None:
        return None
    for one in others:
        if one.camera_id != file.camera_id:
            continue
        there = one.placed or _by_nearest(one, [file, *(it for it in others if it is not one)])
        if there is not None and _overlap(place, file, there, one) > _OVERLAP_SEC:
            return None
    return place


def _by_nearest(file: ClockedFile, others: Sequence[ClockedFile]) -> Placed | None:
    preset = {one.camera_id for one in (file, *others) if one.clock and one.clock.preset}
    if file.clock is None or file.camera_id in preset:
        return None
    own = [one for one in others if one.camera_id == file.camera_id]
    near = _nearest(file.clock, own) or _nearest(
        file.clock, [one for one in others if one.camera_id not in preset]
    )
    return near.place_of(file.clock) if near is not None else None


@dataclass(frozen=True)
class _Reference:
    clock: FileClock
    placed: Placed

    def place_of(self, clock: FileClock) -> Placed:
        speed = self.placed.speed
        return Placed(self.placed.start_sec + clock.later_than(self.clock) * speed, speed)


def _nearest(clock: FileClock, files: Sequence[ClockedFile]) -> _Reference | None:
    found = [
        _Reference(
            one.clock,
            one.placed if one.length_sec >= _SPEED_FROM_SEC else Placed(one.placed.start_sec, 1.0),
        )
        for one in files
        if one.clock and one.placed and one.clock.slow == clock.slow
    ]
    return min(found, key=lambda one: abs(clock.later_than(one.clock)), default=None)


def _overlap(here: Placed, file: ClockedFile, there: Placed, other: ClockedFile) -> float:
    ends = here.start_sec + file.length_sec, there.start_sec + other.length_sec
    return min(ends) - max(here.start_sec, there.start_sec)
