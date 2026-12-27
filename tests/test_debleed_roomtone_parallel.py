"""Room tone plans victims side by side: the same audio and spans as one at a time (#6689)."""

from __future__ import annotations

import threading
import tracemalloc
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.engines import (
    debleed_env_lag,
    debleed_pair_frames,
    debleed_roomtone,
    debleed_similarity,
)
from podcast_mcp.engines.debleed_env_lag import pair_env_lags
from podcast_mcp.engines.debleed_envelope import PairBleedCoupling
from podcast_mcp.engines.debleed_roomtone import (
    WordTiming,
    apply_off_speaker_room_tone_replacement,
)
from podcast_mcp.engines.debleed_samples import SampleScratch, SampleView
from podcast_mcp.engines.debleed_similarity import compute_pair_similarity
from podcast_mcp.engines.level_profile import track_profile

SR = 16000
IDS = ("t0", "t1", "t2", "t3")
TURN_SEC = 7
BLEED_DELAY_5MS = SR // 200
INCOHERENT = ("t0", "t2")
WORDLESS_PEER = "t3"


def _voice(rng: np.random.Generator, size: int, pitch: float) -> np.ndarray:
    t = np.arange(size) / SR
    tone = sum(np.sin(2 * np.pi * pitch * h * t + rng.uniform(0, 6)) / h for h in range(1, 20))
    syllables = np.clip(np.sin(2 * np.pi * 3.5 * t), 0, 1) ** 0.5
    return (0.08 * tone + 0.02 * rng.standard_normal(size)) * (0.1 + 0.9 * syllables)


def _episode(seconds: int) -> tuple[dict[str, np.ndarray], dict[str, list[WordTiming]]]:
    rng = np.random.default_rng(6689)
    size = seconds * SR
    own = {tid: np.zeros(size) for tid in IDS}
    words: dict[str, list[WordTiming]] = {tid: [] for tid in IDS}
    for turn, start in enumerate(range(0, seconds - TURN_SEC + 1, TURN_SEC)):
        tid = IDS[turn % len(IDS)]
        lo, hi = start * SR, (start + TURN_SEC - 1) * SR
        own[tid][lo:hi] = _voice(rng, hi - lo, 110 + 40 * IDS.index(tid))
        if tid != WORDLESS_PEER:
            words[tid] += [
                WordTiming(start + 0.4 * k, start + 0.4 * k + 0.3)
                for k in range(int((TURN_SEC - 1) / 0.4))
            ]
    tracks = {}
    for tid in IDS:
        mix = own[tid] + 0.0015 * rng.standard_normal(size)
        for other in IDS:
            if other != tid:
                mix[BLEED_DELAY_5MS:] += 0.18 * own[other][:-BLEED_DELAY_5MS]
        tracks[tid] = mix.astype(np.float32)
    return tracks, words


def _couplings() -> dict[tuple[str, str], PairBleedCoupling]:
    return {
        (v, p): PairBleedCoupling(v, p, 5.0, 0.8, 9.0, (v, p) != INCOHERENT)
        for v in IDS
        for p in IDS
        if v != p
    }


def _replace(tracks, words):
    replaced, spans = apply_off_speaker_room_tone_replacement(
        tracks, words, SR, couplings=_couplings()
    )
    return {tid: t[0 : t.size] for tid, t in replaced.items()}, spans


def test_room_tone_on_four_threads_equals_one(monkeypatch: pytest.MonkeyPatch) -> None:
    tracks, words = _episode(56)
    monkeypatch.setattr(debleed_roomtone, "ram_bounded_workers", lambda _items, _bytes: 1)
    serial_audio, serial_spans = _replace(tracks, words)

    planners: set[str] = set()
    searchers: set[str] = set()
    real_plan = debleed_roomtone._plan_victim
    real_lag = debleed_env_lag.fine_envelope_lag_ms

    def plan(*args):
        planners.add(threading.current_thread().name)
        return real_plan(*args)

    def lag(*args):
        searchers.add(threading.current_thread().name)
        return real_lag(*args)

    monkeypatch.setattr(debleed_roomtone, "ram_bounded_workers", lambda items, _bytes: items)
    monkeypatch.setattr(debleed_roomtone, "_plan_victim", plan)
    for module in (debleed_env_lag, debleed_similarity):
        monkeypatch.setattr(module, "fine_envelope_lag_ms", lag)
    audio, spans = _replace(tracks, words)

    assert serial_spans
    assert spans == serial_spans
    assert list(audio) == list(serial_audio)
    for tid in IDS:
        np.testing.assert_array_equal(audio[tid], serial_audio[tid])
    assert threading.current_thread().name not in planners
    assert searchers == {threading.current_thread().name}


def test_each_track_is_analyzed_once_however_many_peers_it_has(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracks, words = _episode(56)
    victim_rows: list[int] = []
    envelopes: list[int] = []
    real_bands = debleed_pair_frames._band_amplitudes
    real_envelope = debleed_pair_frames.normalized_frame_envelope

    def bands(samples, *args, **kwargs):
        out = real_bands(samples, *args, **kwargs)
        if not isinstance(samples, SampleView):
            victim_rows.append(out[0].shape[0])
        return out

    def envelope(*args, **kwargs):
        envelopes.append(1)
        return real_envelope(*args, **kwargs)

    monkeypatch.setattr(debleed_pair_frames, "_band_amplitudes", bands)
    monkeypatch.setattr(debleed_pair_frames, "normalized_frame_envelope", envelope)
    _replace(tracks, words)

    hop, win = SR // 200, SR // 50
    frame_count = 1 + (tracks["t0"].size - win) // hop
    assert sum(victim_rows) == len(IDS) * frame_count
    assert len(envelopes) == len(IDS)


def test_room_tone_compares_the_raw_tracks_not_the_edited_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw, words = _episode(28)
    edited = {tid: np.roll(arr, SR) for tid, arr in raw.items()}
    profiles = {tid: track_profile(arr, SR) for tid, arr in raw.items()}
    ids_by_profile = {id(profile): tid for tid, profile in profiles.items()}
    compared = {}

    def similarity(victim, peer, rate, v_prof, p_prof, **kwargs):
        out = compute_pair_similarity(victim, peer, rate, v_prof, p_prof, **kwargs)
        compared[ids_by_profile[id(v_prof)], ids_by_profile[id(p_prof)]] = out
        return out

    monkeypatch.setattr(debleed_roomtone, "compute_pair_similarity", similarity)
    apply_off_speaker_room_tone_replacement(
        edited, words, SR, raw_tracks=raw, profiles=profiles, couplings=_couplings()
    )

    assert compared
    for (victim, peer), got in compared.items():
        want = compute_pair_similarity(
            raw[victim], raw[peer], SR, profiles[victim], profiles[peer], lag_ms=5.0
        )
        assert got.direction == want.direction
        for curve in ("band_corr", "uncorr_ratio", "sim_bleed_prob", "own_speech_prob"):
            np.testing.assert_array_equal(getattr(got, curve), getattr(want, curve), err_msg=curve)


def test_a_given_envelope_lag_gives_the_same_similarity() -> None:
    episode, _ = _episode(28)
    first_turn_only = {tid: arr[: TURN_SEC * SR] for tid, arr in episode.items()}
    pairs = [("t0", "t1"), ("t1", "t0"), ("t2", "t0")]
    lags = pair_env_lags(first_turn_only, SR, pairs, max_workers=3)
    profiles = {tid: track_profile(arr, SR) for tid, arr in first_turn_only.items()}
    assert any(lags.values())
    for victim, peer in pairs:
        args = (
            first_turn_only[victim],
            first_turn_only[peer],
            SR,
            profiles[victim],
            profiles[peer],
        )
        want = compute_pair_similarity(*args, lag_ms=5.0)
        got = compute_pair_similarity(*args, lag_ms=5.0, env_lag_ms=lags[victim, peer])
        assert got.direction == want.direction
        for curve in ("band_corr", "uncorr_ratio", "sim_bleed_prob", "own_speech_prob"):
            np.testing.assert_array_equal(getattr(got, curve), getattr(want, curve))


def _largest_plan_and_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seconds: int
) -> tuple[int, int]:
    budgets: list[int] = []
    peaks: list[int] = []

    def four_threads(count: int, bytes_per_worker: int) -> int:
        budgets.append(bytes_per_worker)
        return min(4, count)

    def one_at_a_time(values, fn, *, max_workers):
        results = []
        for value in values:
            tracemalloc.reset_peak()
            before = tracemalloc.get_traced_memory()[0]
            results.append(fn(value))
            peaks.append(tracemalloc.get_traced_memory()[1] - before)
        return results

    monkeypatch.setattr(debleed_roomtone, "ram_bounded_workers", four_threads)
    monkeypatch.setattr(debleed_roomtone, "map_in_order", one_at_a_time)
    arrays, words = _episode(seconds)
    with SampleScratch(tmp_path) as scratch:
        tracks = {}
        for tid, arr in arrays.items():
            tracks[tid] = scratch.allocate(arr.size, np.float32)
            tracks[tid][0 : arr.size] = arr
        tracemalloc.start()
        try:
            apply_off_speaker_room_tone_replacement(tracks, words, SR, couplings=_couplings())
        finally:
            tracemalloc.stop()
    assert len(budgets) == 1
    assert len(peaks) == len(IDS)
    return max(peaks), budgets[0]


def test_each_victim_plan_fits_the_bytes_budgeted_for_its_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Both lengths fill two 30 s feature chunks, so only the whole-track arrays differ.
    short, short_budget = _largest_plan_and_budget(tmp_path, monkeypatch, 84)
    long, long_budget = _largest_plan_and_budget(tmp_path, monkeypatch, 224)

    assert long <= long_budget, (long, long_budget)
    assert long - short <= long_budget - short_budget, (short, long)


def test_no_lag_is_searched_for_a_peer_with_no_usable_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracks, words = _episode(28)
    words["t1"] = [WordTiming(w.start, w.end, suppressed=True) for w in words["t1"]]
    searched: list[tuple[str, str]] = []

    def lags(tracks, sample_rate, pairs, *, max_workers):
        searched.extend(pairs)
        return pair_env_lags(tracks, sample_rate, pairs, max_workers=max_workers)

    monkeypatch.setattr(debleed_roomtone, "pair_env_lags", lags)
    _replace(tracks, words)

    assert set(searched) == {
        (v, p) for v, p in _couplings() if p in ("t0", "t2") and (v, p) != INCOHERENT
    }
