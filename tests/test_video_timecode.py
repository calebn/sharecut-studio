"""Where a camera file belongs by its timecode: the clocks of two files, compared (#6033)."""

from __future__ import annotations

from fractions import Fraction

import pytest

from podcast_mcp.engines.video_timecode import (
    ClockedFile,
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


def _place(silent: ClockedFile, *others: ClockedFile) -> Placed | None:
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
    """Beside two cameras in place, one starts 41.3 s and an hour into the recording."""
    day = 86400.0 if drop or rate.denominator == 1 else 86486.4
    zero += day - 86400.0 if zero > NOON else 0.0

    def at(camera: str, start: float, placed: bool = True) -> ClockedFile:
        sec = (zero + start) % (86399.9136 if drop else day)
        return _file(camera, sec, start if placed else None, rate=rate, drop=drop)

    others = [at("a", 2.0), at("b", 17.6)]
    for start in (41.3, 3600.0):
        place = _place(at("c", start, placed=False), *others)
        assert place is not None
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


def test_the_file_in_place_that_is_nearest_in_time_tells() -> None:
    """Clocks drift apart, and this one was 0.2 s further off by the end of the day."""
    others = [_file("a", NOON + 10.0, 10.0), _file("b", NOON + 9000.0, 9000.2)]
    place = _place(_file("c", NOON + 8000.0), *others)
    assert place is not None and place.start_sec == pytest.approx(8000.2)
    place = _place(_file("c", NOON + 100.0), *others)
    assert place is not None and place.start_sec == pytest.approx(100.0)


def test_its_own_camera_counts_more_than_the_others() -> None:
    others = [_file("a", NOON + 10.0, 10.0), _file("b", NOON + 25.0, 25.0)]
    place = _place(_file("c", 700.0), _file("c", 500.0, 20.0), *others)
    assert place is not None and place.start_sec == pytest.approx(220.0)


def test_two_files_of_a_camera_are_never_at_once() -> None:
    sound = _file("a", NOON + 10.0, 10.0)
    # The one that is in place is there already.
    own = _file("c", NOON + 100.0, 100.0)
    assert _place(_file("c", NOON + 130.0), own, sound) is None
    # So is one without a timecode, which the clocks can't tell of.
    assert _place(_file("c", NOON + 130.0), ClockedFile("c", None, 60.0, own.placed), sound) is None
    # Two of the same clock time can't both be right, and nobody knows which one is.
    assert _place(_file("c", NOON + 130.0), _file("c", NOON + 130.0), sound) is None
    # One right after the other is how a camera splits a take.
    place = _place(_file("c", NOON + 160.0), own, _file("c", NOON + 220.0), sound)
    assert place is not None and place.start_sec == pytest.approx(160.0)
    assert _place(_file("c", NOON + 130.0), _file("d", NOON + 130.0), sound) is not None


def test_each_file_of_a_camera_goes_by_the_clock_nearest_to_it() -> None:
    """Two clocks 15 s apart would put them over each other, so neither gets a place."""
    others = [_file("a", NOON, 0.0, 20.0), _file("b", NOON + 85.0, 70.0, 20.0)]
    one, two = (_file("c", NOON + sec, length=20.0) for sec in (30.0, 51.0))
    assert _place(one, two, *others) is None
    assert _place(two, one, *others) is None
    assert _place(one, *others) is not None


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
    assert _place(ClockedFile("c", None, 60.0), *others) is None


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
