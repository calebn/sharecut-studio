"""How much later a copy of a recording has the same sound (#6041)."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
import pytest
from tests.test_video_sound_sync import RATE, ArraySound, speech

from podcast_mcp.engines.copy_sound import copy_distance
from podcast_mcp.engines.video_sync import FloatArray

RECORDING = speech(240.0, seed=1)
_RNG = np.random.default_rng(3)


def noise(seconds: float, level: float = 0.02) -> FloatArray:
    return _RNG.standard_normal(round(seconds * RATE)) * level * float(np.std(RECORDING))


def part(start: float, end: float) -> FloatArray:
    return RECORDING[round(start * RATE) : round(end * RATE)]


def gated() -> FloatArray:
    """Louder, without its low end, and silent where the recording is quiet."""
    size = RECORDING.size
    spectrum = np.fft.rfft(RECORDING)
    spectrum[np.fft.rfftfreq(size, 1.0 / RATE) < 300.0] = 0.0
    loud = np.convolve(np.abs(RECORDING), np.ones(800) / 800, mode="same")
    return 3.0 * np.fft.irfft(spectrum, size) * (loud > 0.5 * np.median(loud))


def bars(seconds: float, every: float) -> FloatArray:
    """Music that comes back to the sample."""
    bar = speech(every, seed=9)
    return np.tile(bar, round(seconds / every) + 1)[: round(seconds * RATE)]


@pytest.mark.parametrize(
    ("copy", "later"),
    [
        pytest.param(lambda: RECORDING, 0.0, id="the same"),
        pytest.param(gated, 0.0, id="cleaned"),
        pytest.param(lambda: -0.2 * RECORDING + noise(240.0), 0.0, id="quiet, upside down"),
        pytest.param(lambda: part(0.3, 240.0), -0.3, id="front cut"),
        pytest.param(lambda: np.concatenate([np.zeros(9600), RECORDING]), 0.6, id="silence first"),
        pytest.param(lambda: np.concatenate([part(5.0, 240.0), noise(5.0)]), -5.0, id="moved"),
        pytest.param(lambda: np.concatenate([noise(0.0254), RECORDING]), 0.0254, id="encoder"),
    ],
)
def test_a_copy_has_one_distance(copy: Callable[[], FloatArray], later: float) -> None:
    found = copy_distance(ArraySound(RECORDING), ArraySound(copy()))
    assert found == pytest.approx(later, abs=0.0005)
    assert later != 0.0 or found == 0.0


@pytest.mark.parametrize(
    "other",
    [
        pytest.param(lambda: speech(240.0, seed=2), id="another sound"),
        pytest.param(lambda: np.zeros(RECORDING.size), id="silence"),
        pytest.param(
            lambda: np.concatenate([part(0, 100), part(100.2, 240), noise(0.2)]), id="a pause out"
        ),
        pytest.param(
            lambda: np.concatenate([part(0, 90), noise(0.3), part(90, 150), part(150.3, 240)]),
            id="moved in the middle only",
        ),
        pytest.param(
            lambda: np.concatenate([part(0, 90), speech(60.0, seed=4), part(150, 240)]),
            id="other words in the middle",
        ),
        pytest.param(
            lambda: np.interp(
                np.arange(RECORDING.size) * 1.0001, np.arange(RECORDING.size), RECORDING
            ),
            id="a clock that runs fast",
        ),
        pytest.param(lambda: np.concatenate([part(0, 120), np.zeros(120 * RATE)]), id="half"),
    ],
)
def test_what_is_no_copy_has_none(other: Callable[[], FloatArray]) -> None:
    assert copy_distance(ArraySound(RECORDING), ArraySound(other())) is None


@pytest.mark.parametrize(("every", "cut"), [(0.5, 0.0), (2.0, 0.3), (16.0, 0.3)])
def test_music_that_comes_back_tells_no_distance(every: float, cut: float) -> None:
    loop = bars(120.0, every)
    assert copy_distance(ArraySound(loop), ArraySound(loop[round(cut * RATE) :])) is None


@pytest.mark.parametrize("louder", [2.0, 10.0, 40.0])
def test_the_same_loud_jingles_do_not_hide_other_talk(louder: float) -> None:
    jingle = louder * speech(12.0, seed=7)

    def show(talk: int) -> ArraySound:
        said = speech(280.0, seed=talk)
        half = 140 * RATE
        return ArraySound(np.concatenate([jingle, said[:half], jingle, said[half:], jingle]))

    assert copy_distance(show(5), show(6)) is None
    assert copy_distance(show(5), show(5)) == 0.0


def test_music_at_the_start_leaves_the_rest_to_tell() -> None:
    show = np.concatenate([bars(20.0, 2.0), part(0, 180), bars(10.0, 2.0)])
    cut = show[round(0.4 * RATE) :]
    assert copy_distance(ArraySound(show), ArraySound(cut)) == pytest.approx(-0.4, abs=0.0005)


def test_someone_who_says_nothing_for_long_is_still_found() -> None:
    quiet = RECORDING.copy()
    for start in (0, 100, 200):
        quiet[start * RATE : (start + 18) * RATE] = 0.0
    found = copy_distance(ArraySound(quiet), ArraySound(quiet[4800:]))
    assert found == pytest.approx(-0.3, abs=0.0005)


def test_a_short_file_is_compared_too() -> None:
    assert copy_distance(ArraySound(part(0, 12)), ArraySound(part(0.3, 12))) == pytest.approx(
        -0.3, abs=0.0005
    )
    assert copy_distance(ArraySound(part(0, 4)), ArraySound(part(0, 4))) is None


def test_a_comparison_can_be_stopped() -> None:
    def stop() -> None:
        raise TimeoutError

    with pytest.raises(TimeoutError):
        copy_distance(ArraySound(RECORDING), ArraySound(RECORDING), stop)
