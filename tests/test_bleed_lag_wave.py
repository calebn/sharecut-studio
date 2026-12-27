"""Waveforms tell a copy's lag in a live room, where its level cannot (#5589)."""

from __future__ import annotations

import numpy as np

import bleed_helpers as bh
from podcast_mcp.engines.bleed_lag_path import Blocks, Evidence, solve_path
from podcast_mcp.engines.bleed_lag_wave import CHUNK_NATS, wave_fits, whitened
from podcast_mcp.engines.bleed_latency import HOP_SEC, LatencySettings

HOP = round(HOP_SEC * bh.RATE)
REACH = 30


def test_whitening_levels_every_frequency_and_leaves_silence_silent() -> None:
    noise = np.random.default_rng(4).standard_normal(4 * bh.RATE)
    dark = np.convolve(noise, np.ones(16) / 16, "same")
    dark[bh.RATE : 2 * bh.RATE] = 0.0
    flat = whitened(dark, sample_rate=bh.RATE)
    assert flat.dtype == np.int8 and flat.size == dark.size
    assert not flat[bh.RATE + 1024 : 2 * bh.RATE - 1024].any()
    spectrum = np.abs(np.fft.rfft(flat[2 * bh.RATE :].astype(float)))
    hertz = np.fft.rfftfreq(2 * bh.RATE, 1 / bh.RATE)
    low, high = (
        np.sqrt(np.mean(spectrum[(hertz > a) & (hertz < b)] ** 2))
        for a, b in ((300, 450), (3200, 3800))
    )
    assert 0.5 < high / low < 2.0
    assert spectrum[hertz < 100].max() < 0.2 * low


def test_every_second_of_a_reverberant_copy_votes_for_its_lag() -> None:
    rng = np.random.default_rng(5)
    voice = rng.standard_normal(8 * bh.RATE)
    tail = rng.standard_normal(bh.RATE // 2) * 10 ** (-3 * np.arange(bh.RATE // 2) / (bh.RATE // 2))
    path = 0.7 * tail / np.linalg.norm(tail)
    path[0] += 1.0
    late = 12
    copy = np.convolve(voice, path)[: voice.size] + rng.standard_normal(voice.size)
    lane = np.concatenate([np.zeros(late * HOP), voice[: -late * HOP]])
    frames = lane.size // HOP
    blocks = Blocks(np.array([0, frames // 2, frames]), np.zeros((2, 2), dtype=int))
    shape = (2, 2 * REACH + 1)
    levels = Evidence(np.zeros(shape), np.ones(shape), 0)
    every = np.ones(frames, dtype=bool)
    found = wave_fits(
        whitened(lane, sample_rate=bh.RATE),
        whitened(copy, sample_rate=bh.RATE),
        blocks,
        levels,
        lane_open=every,
        use=every,
    )
    assert (found.fit.argmin(axis=1) - REACH).tolist() == [late, late]
    # Three of the four seconds of each half agree at least, and none says more than its share.
    assert (found.fit.min(axis=1) < -3 * CHUNK_NATS).all()
    assert (found.fit.min(axis=1) >= -4 * CHUNK_NATS).all()


def test_a_copy_that_shifts_by_less_than_a_step_is_not_reached_by_a_detour() -> None:
    """A talker who leans away moves the copy 15 ms: no step, nor two through a quiet block."""
    count, reach = 60, 40
    firsts = np.arange(count) * 1000
    blocks = Blocks.of(firsts, firsts + 799, count * 1000)
    fit = np.zeros((blocks.count, 2 * reach + 1))
    # Each block's own best lag scatters 10 ms either side of where the copy sits.
    half = blocks.count // 2
    for first, stop, at in ((0, half, 0), (half + 1, blocks.count, 3)):
        fit[np.arange(first, stop), reach + at + np.where(np.arange(first, stop) % 2, 2, -2)] = -5.0
    path = solve_path(Evidence(fit, np.full(fit.shape, 20.0), 0), blocks, LatencySettings())
    assert not path.steps
