"""Where a camera file belongs by its timecode: the clocks of two files, compared (#6033)."""

from __future__ import annotations

from fractions import Fraction

import pytest

from podcast_mcp.engines.video_timecode import (
    ClockedFile,
    ClockPlace,
    Placed,
    clock_rate,
    file_clock,
    place_by_clock,
)

NTSC = Fraction(1000, 1001)
#: Not to the second: a clock at a full hour was set to it.
NOON = 12 * 3600.0 + 7.0


def label(sec: float, rate: Fraction, *, drop: bool = False) -> str:
    """What a clock that was at 0 *sec* real seconds ago shows, at *rate* frames a second."""
    whole = round(rate)
    frames = int(sec * rate + Fraction(1, 1000))
    if drop:
        skip = whole // 15
        tens, rest = divmod(frames, 600 * whole - 9 * skip)
        frames += 9 * skip * tens
        if rest >= 60 * whole:
            frames += skip * (1 + (rest - 60 * whole) // (60 * whole - skip))
    seconds, frame = divmod(frames, whole)
    minutes, second = divmod(seconds % 86400, 60)
    hour, minute = divmod(minutes, 60)
    return f"{hour:02d}:{minute:02d}:{second:02d}{';' if drop else ':'}{frame:02d}"


def _file(
    camera: str,
    clock_sec: float,
    start: float | None = None,
    length: float = 60.0,
    *,
    rate: Fraction = Fraction(25),
    drop: bool = False,
    speed: float = 1.0,
) -> ClockedFile:
    clock = file_clock(label(clock_sec, rate, drop=drop), rate)
    assert clock is not None
    placed = None if start is None else Placed(start, speed)
    return ClockedFile(camera, clock, length, placed)


def _place(silent: ClockedFile, *others: ClockedFile) -> ClockPlace | None:
    return place_by_clock(silent, others)


@pytest.mark.parametrize(
    ("rate", "drop"),
    [
        (Fraction(24) * NTSC, False),
        (Fraction(24), False),
        (Fraction(25), False),
        (Fraction(30) * NTSC, True),
        (Fraction(30) * NTSC, False),
        (Fraction(50), False),
        (Fraction(60) * NTSC, True),
    ],
)
@pytest.mark.parametrize("zero", [NOON, 86400.0 - 25.0], ids=["noon", "midnight"])
def test_a_silent_file_lands_within_a_frame(rate: Fraction, drop: bool, zero: float) -> None:
    """Two cameras in place agree, and a third starts 41.3 s and an hour into the recording."""
    day = 86400.0 if drop or rate.denominator == 1 else 86486.4
    zero += day - 86400.0 if zero > NOON else 0.0

    def at(camera: str, start: float, placed: bool = True) -> ClockedFile:
        sec = (zero + start) % (86399.9136 if drop else day)
        return _file(camera, sec, start if placed else None, rate=rate, drop=drop)

    others = [at("a", 2.0), at("b", 17.6)]
    for start in (41.3, 3600.0):
        place = _place(at("c", start, placed=False), *others)
        assert place is not None and place.sure
        assert place.start_sec == pytest.approx(start, abs=float(1 / rate) + 0.004)


def test_drop_frame_labels_do_not_drift_from_the_clock() -> None:
    rate = Fraction(30) * NTSC
    assert label(3600.0, rate, drop=True) == "01:00:00;00"
    dropped, kept = file_clock("10:00:00;00", rate), file_clock("10:00:00:00", rate)
    assert dropped is not None and kept is not None
    assert dropped.at_sec == pytest.approx(36000.0, abs=0.05)
    assert kept.at_sec == pytest.approx(36036.0)  # 3.6 s an hour late
    assert (dropped.slow, kept.slow) == (False, True)


def test_a_rate_that_cannot_be_told_is_not_guessed() -> None:
    fifty = Fraction(50)
    assert clock_rate("10:00:00:12", Fraction(25), None) == 25
    assert clock_rate("10:00:00:12", fifty, None) is None  # 0.24 s or 0.48 s
    assert clock_rate("10:00:00:12", fifty, Fraction(25)) == 25
    assert clock_rate("10:00:00:12", fifty, fifty) == 50
    assert clock_rate("10:00:00:31", fifty, None) == 50
    assert clock_rate("10:00:00:00", fifty, None) == 50
    # Some cameras write the rate of their clock rounded.
    assert clock_rate("10:00:00;12", Fraction(60) * NTSC, Fraction(30)) == Fraction(30) * NTSC
    assert file_clock("10:00:00:31", Fraction(25)) is None
    assert file_clock("morning", Fraction(25)) is None


def test_one_other_camera_gives_a_place_to_look_at() -> None:
    place = _place(_file("c", NOON + 40.0), _file("a", NOON + 10.0, 10.0))
    assert place is not None and not place.sure
    assert place.start_sec == pytest.approx(40.0)
    # Several files of it prove that its clock runs on, and nothing of this camera.
    more = [_file("a", NOON + 10.0, 10.0), _file("a", NOON + 300.0, 300.0)]
    place = _place(_file("c", NOON + 40.0), *more)
    assert place is not None and not place.sure


def test_two_cameras_that_one_button_started_prove_nothing() -> None:
    pair = [_file("a", 600.0, 10.0), _file("b", 600.04, 10.0)]
    place = _place(_file("c", 640.0), *pair)
    assert place is not None and not place.sure


def test_clocks_that_disagree_place_nothing() -> None:
    silent = _file("c", NOON + 40.0)
    assert _place(silent, _file("a", NOON + 10.0, 10.0), _file("b", NOON + 20.0, 20.2)) is None
    # The two that agree say nothing of a clock that someone else set.
    agree = [_file("a", NOON + 10.0, 10.0), _file("b", NOON + 25.0, 25.0)]
    assert _place(silent, *agree, _file("d", NOON + 90.0, 60.0)) is None


def test_its_own_camera_counts_more_than_the_others() -> None:
    own = _file("c", 500.0, 20.0)
    others = [_file("a", NOON + 10.0, 10.0), _file("b", NOON + 25.0, 25.0)]
    place = _place(_file("c", 700.0), own, *others)
    assert place is not None and not place.sure
    assert place.start_sec == pytest.approx(220.0)
    agrees = _place(_file("c", NOON + 700.0), _file("c", NOON + 500.0, 500.0), *others)
    assert agrees is not None and agrees.sure


def test_a_pause_that_the_clock_went_on_in_proves_it() -> None:
    first, later = _file("c", 1000.0, 0.0), _file("c", 1300.0, 300.0)
    place = _place(_file("c", 1600.0), first, later)
    assert place is not None and place.sure


def test_parts_of_one_take_do_not_prove_that_the_clock_runs_in_a_pause() -> None:
    """The one between them is not in place. It is what fills the time, and no pause."""
    parts = [_file("c", 1000.0, 0.0), _file("c", 1060.0), _file("c", 1120.0, 120.0)]
    place = _place(_file("c", 1180.0), *parts)
    assert place is not None and not place.sure


def test_a_clock_that_counts_only_while_recording_places_nothing() -> None:
    # Its second file started 100 s after the first one ended, and the clock says at once.
    own = [_file("c", 1000.0, 0.0), _file("c", 1060.0, 160.0)]
    assert _place(_file("c", 1120.0), *own) is None
    # It says nothing of another camera either.
    assert _place(_file("d", 1010.0), *own) is None


def test_a_clock_set_to_a_full_hour_tells_nothing() -> None:
    others = [_file("a", 3610.0, 10.0), _file("b", 3625.0, 25.0)]
    first = _file("c", 3600.0)
    assert _place(first, *others) is None
    assert _place(_file("c", 3660.0), first, *others) is None
    assert _place(_file("d", 3640.0), _file("a", 3600.0, 0.0)) is None


def test_clocks_that_count_at_another_speed_are_not_compared() -> None:
    film = Fraction(24) * NTSC
    others = [_file("a", NOON + 10.0, 10.0), _file("b", NOON + 25.0, 25.0)]
    assert _place(_file("c", NOON + 40.0, rate=film), *others) is None


def test_the_speed_of_a_long_file_goes_along() -> None:
    """The recorder runs 40 parts in a million faster than the camera's clock."""
    speed = 1.0 + 40e-6
    long = _file("a", NOON, 0.0, 1800.0, speed=speed)
    place = _place(_file("c", NOON + 7200.0), long)
    assert place is not None
    assert place.start_sec == pytest.approx(7200.0 * speed, abs=0.001)
    assert place.speed == speed
    short = _file("a", NOON, 0.0, 60.0, speed=speed)  # not known well from a minute
    place = _place(_file("c", NOON + 7200.0), short)
    assert place is not None and place.start_sec == pytest.approx(7200.0, abs=0.001)
