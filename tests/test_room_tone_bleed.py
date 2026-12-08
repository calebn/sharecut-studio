from __future__ import annotations

import numpy as np

from podcast_mcp.engines.room_tone_bleed import (
    BLEED_ENVELOPE_CORRELATION,
    LONG_WINDOW_BAR,
    bleed_bar,
    envelope_correlations,
    follows,
)


def test_a_long_window_is_held_to_a_lower_bar_than_a_short_one() -> None:
    assert bleed_bar(0) == bleed_bar(25) == BLEED_ENVELOPE_CORRELATION
    assert bleed_bar(100) == 0.3
    assert bleed_bar(10_000) == bleed_bar(400) == LONG_WINDOW_BAR < bleed_bar(200) < bleed_bar(100)


def test_less_its_running_mean_a_slow_swell_correlates_with_nothing() -> None:
    rng = np.random.default_rng(3600)
    swell = 3.0 * np.sin(2.0 * np.pi * 0.2 * np.arange(400) * 0.01)
    own, peer = swell + rng.normal(0, 1, 400), swell + rng.normal(0, 1, 400)

    raw, steady = envelope_correlations(own, peer)
    assert raw > 0.5
    assert abs(steady) < bleed_bar(400)


def test_a_peer_cut_short_is_held_to_the_bar_of_the_frames_it_covers() -> None:
    rng = np.random.default_rng(3600)
    taken = [follows(rng.normal(0, 1, 800), rng.normal(0, 1, 30)) for _ in range(500)]

    assert np.mean(taken) < 0.03


def test_too_few_frames_follow_nothing() -> None:
    assert not follows(np.zeros(0), np.arange(10.0))
    assert not follows(np.arange(5.0), np.arange(5.0))
    assert follows(np.arange(8.0), np.arange(8.0))


def test_a_window_under_the_running_mean_is_compared_as_it_is() -> None:
    rng = np.random.default_rng(3600)
    own, peer = rng.normal(0, 1, 40), rng.normal(0, 1, 40)

    raw, steady = envelope_correlations(own, peer)
    assert raw == steady
    assert BLEED_ENVELOPE_CORRELATION > bleed_bar(40) > 0.4
