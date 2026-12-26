"""Chunked frame features and the direction-only pass equal their one-chunk results (#6501)."""

from __future__ import annotations

import math
from dataclasses import fields

import numpy as np
import pytest

from podcast_mcp.engines.debleed_env_lag import fine_envelope, fine_envelope_lag_ms
from podcast_mcp.engines.debleed_envelope import PairBleedCoupling, normalized_frame_envelope
from podcast_mcp.engines.debleed_pair_frames import (
    FrameGrid,
    SharedFrames,
    _band_amplitudes,
    pair_frames,
    track_envelopes,
    track_frames,
)
from podcast_mcp.engines.debleed_samples import SampleView
from podcast_mcp.engines.debleed_similarity import (
    _direction,
    compute_pair_similarity,
    resolve_pair_directions,
)
from podcast_mcp.engines.level_profile import track_profile
from podcast_mcp.util.dsp import db_to_amplitude

SR = 8000
ONE_CHUNK = 10**9
ODD_CHUNKS = (1, 7, 333, 1001)


def _bursts(rng: np.random.Generator, n: int, on: float) -> np.ndarray:
    env = np.zeros(n, np.float32)
    pos = 0
    while pos < n:
        length = int(rng.uniform(0.4, 1.6) * SR)
        if rng.random() < on:
            env[pos : pos + length] = 1
        pos += length
    return env


@pytest.fixture(scope="module")
def pair() -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(21)
    n = 9 * SR + 123
    peer_own = rng.standard_normal(n).astype(np.float32) * 0.1 * _bursts(rng, n, 0.6)
    victim_own = rng.standard_normal(n).astype(np.float32) * 0.1 * _bursts(rng, n, 0.3)
    delayed = np.concatenate([np.zeros(60, np.float32), peer_own[:-60]])
    victim = victim_own + 0.2 * delayed + rng.standard_normal(n).astype(np.float32) * 0.002
    peer = peer_own + rng.standard_normal(n).astype(np.float32) * 0.002
    return victim, peer


def _old_normalized_frame_envelope(samples, sample_rate, profile, hop_sec, win_sec):
    arr = np.asarray(samples, dtype=np.float64).reshape(-1)
    hop = max(1, round(sample_rate * hop_sec))
    win = max(hop, round(sample_rate * win_sec))
    scaled = arr * db_to_amplitude(-profile.live_reference_db)
    n_frames = max(1, math.ceil(scaled.size / hop))
    pad_left = win // 2
    pad_right = max(0, (n_frames - 1) * hop + win - pad_left - scaled.size)
    padded = np.pad(scaled, (pad_left, pad_right), mode="edge")
    frames = np.lib.stride_tricks.sliding_window_view(padded, win)[::hop][:n_frames]
    window = np.hanning(win)
    power = np.einsum("ij,j->i", frames * frames, window / float(np.sum(window)))
    return np.sqrt(np.maximum(power, 0.0))


@pytest.mark.parametrize("chunk", ODD_CHUNKS)
@pytest.mark.parametrize("size", [7, 161, 5003, 9 * SR + 123])
def test_normalized_envelope_matches_the_one_pass_computation(chunk: int, size: int) -> None:
    rng = np.random.default_rng(size)
    samples = rng.standard_normal(size).astype(np.float32) * 0.05
    profile = track_profile(rng.standard_normal(SR * 3).astype(np.float32) * 0.05, SR)
    assert profile.live
    got, _ = normalized_frame_envelope(samples, SR, profile, chunk_frames=chunk)
    want = _old_normalized_frame_envelope(samples, SR, profile, 0.005, 0.020)
    np.testing.assert_array_equal(got, want)


@pytest.mark.parametrize("window", [(0, 40), (10, 13), (95, 301), (1700, 1799)])
def test_band_amplitude_rows_equal_the_same_rows_of_the_whole_signal(
    pair: tuple[np.ndarray, np.ndarray], window: tuple[int, int]
) -> None:
    whole = _band_amplitudes(pair[0], SR, hop_sec=0.005, win_sec=0.02)
    part = _band_amplitudes(
        pair[0], SR, hop_sec=0.005, win_sec=0.02, first_frame=window[0], end_frame=window[1]
    )
    for got, want in zip(part, whole, strict=True):
        np.testing.assert_array_equal(got, want[window[0] : window[1]])


@pytest.mark.parametrize("lag_ms", [0.0, 7.5, -12.0, 40_000.0, -40_000.0, None])
@pytest.mark.parametrize("keep_bands", [True, False])
def test_pair_frames_do_not_depend_on_chunk_size(
    pair: tuple[np.ndarray, np.ndarray], lag_ms: float | None, keep_bands: bool
) -> None:
    victim, peer = pair
    vp, pp = track_profile(victim, SR), track_profile(peer, SR)

    def frames(chunk: int):
        return pair_frames(
            victim,
            peer,
            SR,
            vp,
            pp,
            lag_ms=lag_ms,
            grid=FrameGrid(0.005, 0.02),
            keep_bands=keep_bands,
            chunk_frames=chunk,
        )

    want = frames(ONE_CHUNK)
    assert (want.v_band is not None) is keep_bands
    for chunk in ODD_CHUNKS:
        got = frames(chunk)
        for name in ("v_db", "p_db", "v_mid", "v_hf", "p_mid", "p_hf", "band_corr"):
            np.testing.assert_array_equal(getattr(got, name), getattr(want, name), err_msg=name)
        if keep_bands:
            np.testing.assert_array_equal(got.v_band, want.v_band)
            np.testing.assert_array_equal(got.p_band, want.p_band)
        assert _direction(got, vp, pp, lag_ms=lag_ms, env_lag_ms=0.0) == _direction(
            want, vp, pp, lag_ms=lag_ms, env_lag_ms=0.0
        )


@pytest.mark.parametrize("lag_ms", [0.0, 7.5, -12.0])
@pytest.mark.parametrize("keep_bands", [True, False])
@pytest.mark.parametrize("peer_size", [7 * SR + 55, SR // 100])  # the second is half a window
def test_shared_victim_features_give_the_same_pair_frames(
    pair: tuple[np.ndarray, np.ndarray], lag_ms: float, keep_bands: bool, peer_size: int
) -> None:
    grid = FrameGrid(0.005, 0.02)
    victim, peer = pair[0], pair[1][:peer_size]  # the victim runs past the peer
    profiles = {"v": track_profile(victim, SR), "p": track_profile(pair[1], SR)}
    sources = {"v": victim, "p": peer}  # room tone shares each track whole
    envelopes = track_envelopes(sources, SR, profiles, grid, max_workers=2)
    shared = SharedFrames(envelopes["v"], envelopes["p"], track_frames(sources["v"], SR, grid))

    def frames(given: SharedFrames | None):
        return pair_frames(
            victim,
            peer,
            SR,
            profiles["v"],
            profiles["p"],
            lag_ms=lag_ms,
            grid=grid,
            keep_bands=keep_bands,
            chunk_frames=333,
            shared=given,
        )

    got, want = frames(shared), frames(None)
    for field in fields(want):
        left, right = getattr(got, field.name), getattr(want, field.name)
        if right is None:
            assert left is None, field.name
        else:
            np.testing.assert_array_equal(left, right, err_msg=field.name)


@pytest.mark.parametrize("n_frames", [6000, 6001, 12001])
def test_track_frames_equal_one_band_pass_over_the_whole_track(n_frames: int) -> None:
    hop, win = 40, 160
    samples = np.random.default_rng(n_frames).standard_normal((n_frames - 1) * hop + win)
    samples = samples.astype(np.float32) * 0.1
    want = _band_amplitudes(samples, SR, hop_sec=0.005, win_sec=0.02)
    got = track_frames(samples, SR, FrameGrid(0.005, 0.02))
    assert want[0].shape[0] == n_frames
    for have, expected in zip(got.rows(0, n_frames), want, strict=True):
        np.testing.assert_array_equal(have, expected)


def test_peer_view_reads_zero_where_a_negative_lag_runs_past_the_trimmed_end() -> None:
    peer = np.arange(1, 21, dtype=np.float32)
    trimmed = SampleView(peer, 0, 12)
    np.testing.assert_array_equal(
        SampleView(trimmed, 3, 12)[:], [4, 5, 6, 7, 8, 9, 10, 11, 12, 0, 0, 0]
    )


def test_fine_envelope_is_chunk_independent_and_finds_the_signed_lag(
    pair: tuple[np.ndarray, np.ndarray],
) -> None:
    victim, peer = pair
    want = fine_envelope(victim, SR, chunk_frames=ONE_CHUNK)
    for chunk in ODD_CHUNKS:
        np.testing.assert_array_equal(fine_envelope(victim, SR, chunk_frames=chunk), want)
    peer_env = fine_envelope(peer, SR)
    assert fine_envelope_lag_ms(want, peer_env) > 0
    assert fine_envelope_lag_ms(peer_env, want) < 0
    assert fine_envelope_lag_ms(want[:3], peer_env[:3]) == 0.0
    assert fine_envelope(victim[:10], SR).size == 0


def test_direction_only_pass_agrees_with_the_full_similarity_profile(
    pair: tuple[np.ndarray, np.ndarray],
) -> None:
    victim, peer = pair
    tracks = {"v": victim, "p": peer}
    profiles = {tid: track_profile(arr, SR) for tid, arr in tracks.items()}
    couplings = {
        ("v", "p"): PairBleedCoupling("v", "p", 7.5, 0.5, 9.0, True),
        ("p", "v"): PairBleedCoupling("p", "v", None, 0.0, 0.0, False),
    }
    got = resolve_pair_directions(tracks, SR, profiles, couplings)
    for victim_id, peer_id in couplings:
        lag = couplings[(victim_id, peer_id)].lag_ms
        full = compute_pair_similarity(
            tracks[victim_id],
            tracks[peer_id],
            SR,
            profiles[victim_id],
            profiles[peer_id],
            lag_ms=lag,
        )
        assert got[(victim_id, peer_id)] == full.direction
