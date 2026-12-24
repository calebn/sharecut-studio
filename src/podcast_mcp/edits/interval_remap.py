from __future__ import annotations

from dataclasses import dataclass

_EPS = 1e-9


def _earlier(time: float, by: float) -> float:
    """``time`` moved earlier. Rounding can put it a hair before 0, and such a time can't be saved."""
    return max(time - by, 0.0)


def span_back_home(at: float, start: float, end: float | None) -> tuple[float, float | None]:
    """Offsets from a seam as times, for a seam at ``at``. Never before 0, as in ``_earlier``."""
    return _earlier(at, -start), None if end is None else _earlier(at, -end)


@dataclass(frozen=True)
class RemappedInterval:
    start: float
    end: float | None


def remap_interval_for_cut(
    start: float,
    end: float | None,
    cut_start: float,
    cut_end: float,
) -> RemappedInterval | None:
    if cut_end <= cut_start:
        return RemappedInterval(start=start, end=end)

    delta = cut_end - cut_start
    if end is None:
        span_end = start
        if span_end <= cut_start + _EPS:
            return RemappedInterval(start=start, end=end)
        if start >= cut_end - _EPS:
            return RemappedInterval(start=_earlier(start, delta), end=None)
        return None

    span_end = end
    if span_end <= cut_start + _EPS:
        return RemappedInterval(start=start, end=end)

    if start >= cut_end - _EPS:
        return RemappedInterval(start=_earlier(start, delta), end=end - delta)

    if start >= cut_start - _EPS and span_end <= cut_end + _EPS:
        return None

    new_start = start if start < cut_start else cut_start
    new_end = cut_start if end <= cut_end else end - delta
    if new_end <= new_start + _EPS:
        return None
    return RemappedInterval(start=new_start, end=new_end)


def _after_close(value: float, at_time: float, duration_sec: float) -> float:
    cut_start = at_time + duration_sec
    if value <= cut_start + _EPS:
        return value
    if value >= at_time - _EPS:
        return _earlier(value, -duration_sec)
    return cut_start


def start_after_insert(start: float, at_time: float, duration_sec: float) -> float:
    if duration_sec < 0:
        return _after_close(start, at_time, duration_sec)
    return start + duration_sec if start >= at_time - _EPS else start


def end_after_insert(start: float, end: float, at_time: float, duration_sec: float) -> float:
    if duration_sec < 0:
        return _after_close(end, at_time, duration_sec)
    moved = start >= at_time - _EPS or end > at_time + _EPS
    return end + duration_sec if moved else end


def moved_by_segment(time: float, start: float, end: float, insert_at: float) -> float:
    """Where ``time`` lands when ``[start, end)`` moves to ``insert_at`` on the timeline without it."""
    if start - _EPS <= time < end - _EPS:
        return max(0.0, time + insert_at - start)
    left = _earlier(time, end - start) if time >= end - _EPS else time
    return start_after_insert(left, insert_at, end - start)


def remap_interval_for_replace(
    start: float,
    end: float | None,
    from_sec: float,
    to_sec: float,
    new_length: float,
) -> RemappedInterval:
    delta = new_length - (to_sec - from_sec)
    if end is None or end <= start:
        if start <= from_sec + _EPS:
            return RemappedInterval(start=start, end=end)
        if start >= to_sec - _EPS:
            return RemappedInterval(start=start + delta, end=end)
        return RemappedInterval(start=from_sec, end=end)
    if end <= from_sec + _EPS:
        return RemappedInterval(start=start, end=end)
    if start >= to_sec - _EPS:
        return RemappedInterval(start=start + delta, end=end + delta)
    if start < from_sec - _EPS:
        return RemappedInterval(start=start, end=end + delta if end >= to_sec - _EPS else from_sec)
    if end >= to_sec - _EPS:
        if start <= from_sec + _EPS:
            return RemappedInterval(start=from_sec, end=end + delta)
        if end <= to_sec + _EPS:
            return RemappedInterval(start=from_sec, end=from_sec + new_length)
        return RemappedInterval(start=from_sec + new_length, end=end + delta)
    return RemappedInterval(start=from_sec, end=None)
