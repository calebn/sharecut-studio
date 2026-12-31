"""Where the files of a recorder are in a take, pauses included (#6040).

A page says where a file starts on the take's clock, which stands still in a pause. A page that
was offline missed the pause: its recorder and its clock went on through it. What it says of that
recorder's later files is then ahead by the pause, while a recorder it starts once it is back has
the true clock. Seconds since Start with the pauses in them say it right for all: a file runs on
in them as it was recorded, and a camera and a microphone are as far apart in them as in the room.
"""

from __future__ import annotations

from collections.abc import Iterable

from podcast_mcp.engines.video_segment_landing import SEGMENT_OVERLAP_MAX_SEC
from podcast_mcp.services.record.landing_math import OVERRUN_TOLERANCE_SEC
from podcast_mcp.services.record.state import (
    FinishedPause,
    TakeState,
    finished_pauses,
)

#: A page's clock can read this little before a pause when it starts to record right after it. A file
#: cut from the recorder of the last one starts as close to that one's end.
_ROUNDING_SEC = 0.05
#: What a camera's start can be off by: its first picture takes up to a second, and the page's clock
#: is as late as the network was.
_CAMERA_EARLY_SEC = 2.0
#: A page that hears of a pause goes on for less than this, so a longer part of one was missed.
_HEARD_LATE_SEC = 3.0

_FOR_EVER_MS = 2**62


def _pauses(take: TakeState) -> list[FinishedPause]:
    return finished_pauses(take, before_wall_ms=_FOR_EVER_MS)


def _since_start(pauses: list[FinishedPause], start_sec: float) -> float:
    latest = (start_sec + _ROUNDING_SEC) * 1000
    return start_sec + sum(p.length_ms for p in pauses if p.at_ms <= latest) / 1000


def take_sec(take: TakeState, start_sec: float) -> float:
    """Seconds since Start, pauses included, of *start_sec* on the take's clock."""
    return _since_start(_pauses(take), start_sec)


def _spans(pauses: list[FinishedPause]) -> list[tuple[float, float]]:
    """The finished pauses, in seconds since Start."""
    spans: list[tuple[float, float]] = []
    before_ms = 0
    for pause in pauses:
        start_ms = pause.at_ms + before_ms
        before_ms += pause.length_ms
        spans.append((start_ms / 1000, (start_ms + pause.length_ms) / 1000))
    return spans


def possible_starts(take: TakeState, start_sec: float) -> list[float]:
    """Every place since Start that ``starts_in_take`` can give a file a page says starts at
    *start_sec*, whatever that page says of its other files: with each count of the pauses
    before it."""
    latest = (start_sec + _ROUNDING_SEC) * 1000
    starts = [start_sec]
    for pause in _pauses(take):
        if pause.at_ms <= latest:
            starts.append(starts[-1] + pause.length_ms / 1000)
    return starts


def beyond_a_new_pause(start_sec: float, clock_ms: int) -> bool:
    """Whether no pause from *clock_ms* of the take's clock on can move a file that starts at
    *start_sec*. A pause still open is one of them."""
    return (start_sec + _ROUNDING_SEC) * 1000 < clock_ms


def clock_sec(take: TakeState, at_sec: float) -> float:
    """The take's clock at *at_sec* since Start. It goes on in a pause that never ended."""
    return at_sec - sum(max(0.0, min(end, at_sec) - start) for start, end in _spans(_pauses(take)))


def _missed_a_pause(spans: list[tuple[float, float]], start_sec: float, end_sec: float) -> bool:
    return any(
        start_sec < start < end_sec and (end <= end_sec or end_sec - start > _HEARD_LATE_SEC)
        for start, end in spans
    )


def starts_in_take(
    take: TakeState, files: Iterable[tuple[float, float]], *, apart: bool = False
) -> list[float]:
    """When each file of a page began, in seconds since Start.

    *files* is what the page says of one person's camera or microphone, in order: where a file
    starts on the take's clock and how long it is. A camera that is started again at once can say
    a start from before its last file ended. With *apart* it starts at that end, since landing
    takes no overlap past a quarter of a second.
    """
    starts: list[float] = []
    begun = begun_at = free_at = 0.0
    ended: float | None = None
    pauses = _pauses(take)
    spans = _spans(pauses)
    for start, length in files:
        same_clock = (
            ended is not None
            and abs(start - ended) <= _ROUNDING_SEC
            and _missed_a_pause(spans, begun_at, begun_at + ended - begun)
        )
        if not same_clock:
            begun, begun_at = start, _since_start(pauses, start)
            if apart and SEGMENT_OVERLAP_MAX_SEC < free_at - begun_at <= _CAMERA_EARLY_SEC:
                begun_at = free_at
        starts.append(begun_at + (start - begun))
        ended = start + length
        free_at = starts[-1] + length
    return starts


def shown_length(take: TakeState | None, start_sec: float, length_sec: float) -> float:
    """How much of a file from *start_sec* since Start is shown: up to a pause or Stop it ran past.

    A pause in the middle stays in, as in the person's sound, whose clips leave it out.
    """
    if take is None:
        return length_sec
    end = start_sec + length_sec
    begun_ms = take.session_start_wall_ms
    if take.stopped_wall_ms is not None:
        stopped = (take.stopped_wall_ms - begun_ms) / 1000
        if end - stopped > OVERRUN_TOLERANCE_SEC:
            end = stopped
    for pause in take.pauses:
        paused = (pause.pause_wall_ms - begun_ms) / 1000
        resumed = pause.resume_wall_ms
        if paused < end and (resumed is None or end <= (resumed - begun_ms) / 1000):
            end = paused
    left_out = start_sec + length_sec - end
    return length_sec - left_out if left_out < length_sec else length_sec


__all__ = [
    "beyond_a_new_pause",
    "clock_sec",
    "possible_starts",
    "shown_length",
    "starts_in_take",
    "take_sec",
]
