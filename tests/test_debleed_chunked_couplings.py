"""Chunked lag sums, one decimation per track and lazy masks equal the one-FFT path (#6501)."""

from __future__ import annotations

import numpy as np
import pytest

from podcast_mcp.engines import bleed_echo, debleed_envelope
from podcast_mcp.engines.bleed_echo import (
    _lag_sums,
    measure_local_bleed_echo,
    overlap_normalized_ncc,
)
from podcast_mcp.engines.debleed_envelope import (
    downsample_for_coupling,
    estimate_pair_coupling,
    resolve_pair_couplings,
)
from podcast_mcp.engines.debleed_samples import FrameRepeat, SampleView
from podcast_mcp.engines.level_profile import track_profile

SR = 8000
CHUNK = 4096


def _bursts(rng: np.random.Generator, n: int, on: float) -> np.ndarray:
    env = np.zeros(n, np.float32)
    pos = 0
    while pos < n:
        length = int(rng.uniform(0.2, 0.8) * SR)
        if rng.random() < on:
            env[pos : pos + length] = 1
        pos += length
    return env


def _pair(n: int, seed: int = 5) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    peer = rng.standard_normal(n).astype(np.float32) * 0.1 * _bursts(rng, n, 0.6)
    own = rng.standard_normal(n).astype(np.float32) * 0.1 * _bursts(rng, n, 0.3)
    delayed = np.concatenate([np.zeros(37, np.float32), peer[:-37]])
    victim = own + 0.3 * delayed + rng.standard_normal(n).astype(np.float32) * 0.002
    return victim, peer + rng.standard_normal(n).astype(np.float32) * 0.002


def _both(monkeypatch: pytest.MonkeyPatch, call):
    one = call()
    monkeypatch.setattr(bleed_echo, "LAG_SUM_CHUNK", CHUNK)
    return one, call()


@pytest.mark.parametrize("n", [CHUNK + 1, 3 * CHUNK, 7 * CHUNK + 1234])
@pytest.mark.parametrize("signed", [False, True])
def test_chunked_scores_match_one_fft(monkeypatch, n, signed):
    victim, peer = _pair(n)
    one, chunked = _both(
        monkeypatch,
        lambda: overlap_normalized_ncc(victim, peer, SR, max_lag_sec=0.05, signed=signed),
    )
    assert np.array_equal(one[0], chunked[0])
    assert np.max(np.abs(one[1] - chunked[1])) < 1e-12
    assert int(np.argmax(one[1])) == int(np.argmax(chunked[1]))


def test_chunked_window_sums_are_exact(monkeypatch):
    victim, peer = _pair(5 * CHUNK + 77)
    mask = FrameRepeat(np.arange(300) % 3 == 0, 70, victim.size)
    lags = np.arange(-400, 401, dtype=np.int64)
    one, chunked = _both(monkeypatch, lambda: _lag_sums(victim, peer, mask, victim.size, lags))
    for a, b in zip(one[3:], chunked[3:], strict=True):
        assert np.array_equal(a, b)
    for a, b in zip(one[:3], chunked[:3], strict=True):
        assert np.max(np.abs(a - b)) < 1e-9 * max(1.0, float(np.max(np.abs(a))))


def test_masked_and_silent_peer_half(monkeypatch):
    n = 6 * CHUNK + 5
    victim, peer = _pair(n)
    peer[: n // 2] = 0.0
    mask = FrameRepeat(np.random.default_rng(1).random(n // 50 + 1) > 0.4, 50, n)
    one, chunked = _both(
        monkeypatch, lambda: overlap_normalized_ncc(victim, peer, SR, max_lag_sec=0.05, mask=mask)
    )
    assert np.max(np.abs(one[1] - chunked[1])) < 1e-12
    assert int(np.argmax(one[1])) == int(np.argmax(chunked[1]))
    assert np.any(one[1] > 0.0)


def test_lag_longer_than_chunk_still_wraps_nowhere(monkeypatch):
    n = 3 * CHUNK
    victim, peer = _pair(n)
    one, chunked = _both(
        monkeypatch, lambda: overlap_normalized_ncc(victim, peer, SR, max_lag_sec=0.75)
    )
    assert one[1].size > CHUNK
    assert np.max(np.abs(one[1] - chunked[1])) < 1e-12


def test_measure_local_bleed_echo_agrees(monkeypatch):
    n = 5 * CHUNK + 9
    victim, peer = _pair(n)
    mask = FrameRepeat(np.arange(n // 40 + 1) % 4 != 0, 40, n)
    one, chunked = _both(
        monkeypatch, lambda: measure_local_bleed_echo(victim, peer, SR, max_lag_sec=0.05, mask=mask)
    )
    assert chunked.lag_ms == one.lag_ms
    assert chunked.measured_samples == one.measured_samples
    assert chunked.peak_ncc == pytest.approx(one.peak_ncc, abs=1e-12)
    assert chunked.z_score == pytest.approx(one.z_score, abs=1e-9)


@pytest.mark.parametrize("hop", [1, 7, 160])
def test_frame_repeat_equals_repeat_and_pad(hop):
    rng = np.random.default_rng(hop)
    for _ in range(40):
        frames = rng.random(int(rng.integers(1, 60))) > 0.5
        size = int(rng.integers(1, 80 * hop))
        old = np.repeat(frames.astype(np.float64), hop)[:size]
        old = np.pad(old, (0, size - old.size), constant_values=0.0)
        view = FrameRepeat(frames, hop, size)
        a, b = sorted(int(x) for x in rng.integers(0, size + 1, 2))
        assert np.array_equal(view[a:b], old[a:b])
        assert np.array_equal(view[:size], old)


@pytest.mark.parametrize("rate", [48000, 44100, 16000, 8000, 4000])
@pytest.mark.parametrize("extra", [0, 1, 3, 5])
def test_decimation_chunks_equal_one_pass(monkeypatch, rate, extra):
    rng = np.random.default_rng(rate + extra)
    factor = max(1, round(rate / 8000)) if rate > 8000 else 1
    samples = rng.standard_normal(factor * 1000 + extra).astype(np.float32)
    one, one_rate = downsample_for_coupling(samples, rate)
    monkeypatch.setattr(debleed_envelope, "DECIMATE_BLOCKS", 64)
    chunked, chunked_rate = downsample_for_coupling(samples, rate)
    assert chunked_rate == one_rate
    assert chunked.dtype == one.dtype
    assert np.array_equal(chunked, one)
    expected = (
        samples[: (samples.size // factor) * factor].reshape(-1, factor).mean(axis=1)
        if factor > 1
        else samples
    )
    assert np.array_equal(one, expected)


def test_decimation_remainder_never_a_single_row(monkeypatch):
    monkeypatch.setattr(debleed_envelope, "DECIMATE_BLOCKS", 100)
    rng = np.random.default_rng(3)
    for blocks in (100, 101, 201, 299):
        samples = rng.standard_normal(6 * blocks).astype(np.float32)
        got, _ = downsample_for_coupling(samples, 48000)
        assert np.array_equal(got, samples.reshape(-1, 6).mean(axis=1))


def test_resolve_pair_couplings_decimates_once_per_track(monkeypatch):
    n = 20 * SR
    victim, peer = _pair(n)
    third = np.roll(victim, 11) * 0.5
    tracks = {"a": victim, "b": peer, "c": third}
    profiles = {tid: track_profile(arr, SR) for tid, arr in tracks.items()}
    seen: list[int] = []
    real = debleed_envelope.downsample_for_coupling

    def counting(samples, rate, **kwargs):
        seen.append(samples.size)
        return real(samples, rate, **kwargs)

    monkeypatch.setattr(debleed_envelope, "downsample_for_coupling", counting)
    resolved = resolve_pair_couplings(tracks, SR, profiles, n)
    assert len(seen) == 3
    assert set(resolved) == {(v, p) for v in tracks for p in tracks if v != p}
    monkeypatch.setattr(debleed_envelope, "downsample_for_coupling", real)
    for (v, p), cpl in resolved.items():
        assert cpl == estimate_pair_coupling(
            tracks[v], tracks[p], SR, profiles[v], profiles[p], victim_id=v, peer_id=p
        )


def test_coupling_unchanged_when_lag_sums_chunk(monkeypatch):
    n = 14 * SR
    victim, peer = _pair(n)
    pv, pp = track_profile(victim, SR), track_profile(peer, SR)
    one, chunked = _both(monkeypatch, lambda: estimate_pair_coupling(victim, peer, SR, pv, pp))
    assert one.waveform_coherent
    assert chunked.lag_ms == one.lag_ms
    assert chunked.coherent == one.coherent
    assert chunked.peak_ncc == pytest.approx(one.peak_ncc, abs=1e-12)


def test_coupling_reads_a_view_like_an_array():
    n = 12 * SR
    victim, peer = _pair(n)
    pv, pp = track_profile(victim, SR), track_profile(peer, SR)
    padded = np.concatenate([np.zeros(90, np.float32), peer])
    view = SampleView(padded, 90, n)
    assert estimate_pair_coupling(victim, view, SR, pv, pp) == estimate_pair_coupling(
        victim, peer, SR, pv, pp
    )
