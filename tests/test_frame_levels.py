"""Query-anchored frame levels: which window a time falls in, and that a repeated read is kept."""

from __future__ import annotations

import numpy as np

from podcast_mcp.engines.pcm_cache import TrackRmsCache

RATE = 16000


def _cache() -> TrackRmsCache:
    samples = np.random.default_rng(3).normal(0.0, 0.05, RATE * 2).astype(np.float32)
    return TrackRmsCache(samples=samples, sample_rate=RATE)


def test_a_time_within_a_sample_of_a_window_start_is_in_that_window() -> None:
    frames = _cache().frame_levels(0.5, 0.4, 0.9, frame_sec=0.02, hop_sec=0.001)
    for k in (1, 7, 40):
        start = frames.time(k)
        assert frames.index(start) == k
        assert frames.index(start - 0.2 / RATE) == k
        assert frames.index(start + 0.2 / RATE) == k
        assert frames.index(start + 0.6 * frames.hop_sec) == k
        assert frames.index(start - 0.6 * frames.hop_sec) == k - 1


def test_the_same_read_twice_is_one_read() -> None:
    cache = _cache()
    first = cache.frame_levels(0.5, 0.4, 0.9, frame_sec=0.02, hop_sec=0.001)
    again = cache.frame_levels(0.5, 0.4, 0.9, frame_sec=0.02, hop_sec=0.001)
    other = cache.frame_levels(0.5, 0.4, 0.9, frame_sec=0.02, hop_sec=0.01)
    assert again is first
    assert other is not first
