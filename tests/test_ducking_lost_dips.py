"""A dip point that was dragged holds the music down only while its dip is there."""

from __future__ import annotations

import pytest

from podcast_mcp.engines.ducking import (
    GENERATED_PREFIX,
    USER_PREFIX,
    DuckingParams,
    EnvPoint,
    base_value,
    plan_envelope,
)
from podcast_mcp.engines.music_mix import compose_music_envelope
from podcast_mcp.models.pending_ops import ENVELOPE_POINTS_MAX

PARAMS = DuckingParams(depth_db=-12.0)
DURATION = 60.0
SPEECH = [(5.0, 8.0), (20.0, 25.0), (50.0, 55.0)]


def _duck(spans: list[tuple[float, float]], points: list[EnvPoint], depth: float = -12.0):
    params = DuckingParams(depth_db=depth)
    return plan_envelope(spans, points, params, DURATION, 10_000).points


def _dragged(points: list[EnvPoint], at: float, to: float) -> list[EnvPoint]:
    """The generated point at *at* pulled down to *to*, as Studio saves it."""
    return [p._replace(value=to) if abs(p.time - at) < 0.01 else p for p in points]


def _level(points: list[EnvPoint], time: float) -> float:
    return base_value([p.time for p in points], points, time)


def test_the_point_goes_with_the_speech_that_was_cut() -> None:
    points = _dragged(_duck(SPEECH, []), 20.0, 0.05)
    again = _duck(SPEECH, points)
    assert _level(again, 20.0) == 0.05
    assert any(p.id.startswith(USER_PREFIX) for p in again)

    left = _duck([SPEECH[0], SPEECH[2]], again)
    assert [_level(left, at) for at in (12.0, 16.0, 20.0, 22.0, 30.0, 45.0)] == [1.0] * 6
    assert left == _duck([SPEECH[0], SPEECH[2]], [])


def test_the_point_goes_when_ducking_is_removed() -> None:
    mine = EnvPoint("mine", 30.0, 0.7)
    points = _dragged(_duck(SPEECH, [mine]), 5.0, 0.2)
    assert _duck(SPEECH, points, depth=0.0) == [mine]


@pytest.mark.parametrize(
    ("spans", "depth", "voices"), [([], -12.0, True), (SPEECH, 0.0, True), (SPEECH, -12.0, False)]
)
def test_the_mix_takes_the_point_away_too(
    spans: list[tuple[float, float]], depth: float, voices: bool
) -> None:
    def mix(points: list[EnvPoint], spans=SPEECH, depth=-12.0, voices=True) -> list[EnvPoint]:
        return compose_music_envelope(
            points, DURATION, 0.0, 0.0, speech_spans=spans, duck_db=depth, has_dialogue=voices
        )[0]

    dragged = _dragged(mix([]), 20.0, 0.05)
    assert _level(mix(dragged), 20.0) == 0.05
    for points in (dragged, mix(dragged)):
        left = mix(points, spans, depth, voices)
        assert [_level(left, at) for at in (10.0, 20.0, 30.0, 50.0)] == [1.0] * 4


@pytest.mark.parametrize("earlier", [0.5, 2.5])
def test_a_point_pulled_a_little_off_its_dip_still_shapes_it(earlier: float) -> None:
    points = _duck(SPEECH, [])
    onset = min(p.time for p in points if p.time > 10.0)
    pulled = [p._replace(time=onset - earlier) if p.time == onset else p for p in points]
    again = _duck(SPEECH, pulled)
    assert any(p.time == onset - earlier and not p.id.startswith(GENERATED_PREFIX) for p in again)


@pytest.mark.parametrize("spans", [[], [SPEECH[0]]])
def test_the_point_waits_for_a_voice_that_is_only_muted(spans: list[tuple[float, float]]) -> None:
    def mix(points: list[EnvPoint], spans, keep_lost: bool) -> list[EnvPoint]:
        return compose_music_envelope(
            points,
            DURATION,
            0.0,
            0.0,
            speech_spans=spans,
            duck_db=-12.0,
            has_dialogue=bool(spans),
            keep_lost=keep_lost,
        )[0]

    dragged = _dragged(mix([], SPEECH, False), 20.0, 0.05)
    again = mix(mix(dragged, spans, True), SPEECH, False)
    assert _level(again, 20.0) == 0.05


def test_a_full_envelope_is_left_as_it_is() -> None:
    mine = [EnvPoint(f"p{n}", n * DURATION / ENVELOPE_POINTS_MAX, 0.8) for n in range(10_000)]
    points = compose_music_envelope(
        mine, DURATION, 0.0, 0.0, speech_spans=[], duck_db=-12.0, has_dialogue=True
    )[0]
    assert set(mine[10:-10]) <= set(points)
