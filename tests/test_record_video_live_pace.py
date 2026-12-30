"""Guest video waits between reads while a take runs (#6521)."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from podcast_mcp.services.media import DownloadCancelled
from podcast_mcp.services.record.video_live_pace import SLICE_SEC, Pacer, watching


class Time:
    def __init__(self) -> None:
        self.now = 50.0
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def pacer(
    time: Time,
    rate: Callable[[], float | None],
    *,
    cancel: Callable[[], bool] = lambda: False,
    took: Callable[[int], None] | None = None,
) -> Pacer:
    return Pacer(rate, cancel=cancel, took=took, clock=time.clock, sleep=time.sleep)


def test_reads_come_in_at_the_rate_and_the_time_a_read_took_counts() -> None:
    time = Time()
    pace = pacer(time, lambda: 1000.0)
    started = time.now
    for _ in range(10):
        time.now += 0.25  # the read itself
        pace(500)
    assert time.now - started == pytest.approx(5.0)
    assert sum(time.slept) == pytest.approx(2.5)


def test_idle_time_is_not_saved_up() -> None:
    time = Time()
    pace = pacer(time, lambda: 1000.0)
    time.now += 3600
    pace(500)
    pace(500)
    assert sum(time.slept) == pytest.approx(0.5)


def test_without_a_limit_nothing_waits_and_what_was_read_is_counted() -> None:
    time = Time()
    counted: list[int] = []
    pace = pacer(time, lambda: None, took=counted.append)
    pace(10**9)
    pace(7)
    assert (time.slept, counted) == ([], [10**9, 7])


def test_a_rate_of_nothing_holds_the_read_until_it_opens_again() -> None:
    time = Time()
    opens = time.now + 10
    pace = pacer(time, lambda: 0.0 if time.now < opens else 1000.0)
    pace(100)
    assert time.now == pytest.approx(opens, abs=SLICE_SEC)
    assert max(time.slept) == SLICE_SEC


def test_a_wait_is_cut_short_by_a_cancel_and_a_read_that_need_not_wait_is_not() -> None:
    time = Time()
    pacer(time, lambda: None, cancel=lambda: True)(100)
    with pytest.raises(DownloadCancelled):
        pacer(time, lambda: 0.0, cancel=lambda: True)(100)
    assert time.slept == []


def test_the_check_runs_after_each_so_many_bytes() -> None:
    seen: list[int] = []
    read: list[int] = []
    pace = watching(read.append, lambda: seen.append(sum(read)), every=100)
    for _ in range(7):
        pace(40)
    assert (seen, len(read)) == ([120, 240], 7)
