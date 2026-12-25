from __future__ import annotations

import threading
import tracemalloc
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.engines import bleed_echo, debleed_env_lag, debleed_envelope, debleed_similarity
from podcast_mcp.engines.debleed_envelope import (
    PairBleedCoupling,
    resolve_pair_couplings,
)
from podcast_mcp.engines.debleed_samples import SampleScratch
from podcast_mcp.engines.debleed_similarity import resolve_pair_directions
from podcast_mcp.engines.level_profile import track_profile

SR = 8000


def _episode(n_tracks: int, seconds: float) -> dict[str, np.ndarray]:
    rng = np.random.default_rng(6689)
    n = int(seconds * SR)
    own = []
    for _ in range(n_tracks):
        gate = np.repeat(rng.random(n // SR + 1) < 0.4, SR)[:n]
        own.append((rng.standard_normal(n) * 0.1 * gate).astype(np.float32))
    tracks = {}
    for i in range(n_tracks):
        mix = own[i] + (rng.standard_normal(n) * 0.001).astype(np.float32)
        for j in range(n_tracks):
            if j != i:
                delay = 24 * (i + j)
                mix[delay:] += 0.15 * own[j][:-delay]
        tracks[f"t{i}"] = mix
    return tracks


def _couplings(tracks):
    return {
        (v, p): PairBleedCoupling(v, p, 3.0 * i, 0.5, 9.0, True)
        for i, (v, p) in enumerate((v, p) for v in tracks for p in tracks if v != p)
    }


def _record_threads(monkeypatch, module, name: str) -> set[str]:
    monkeypatch.setattr(module, "ram_bounded_workers", lambda items, _bytes: min(4, items))
    seen: set[str] = set()
    real = getattr(module, name)

    def recording(*args, **kwargs):
        seen.add(threading.current_thread().name)
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, recording)
    return seen


@pytest.mark.parametrize("n_tracks", [2, 4])
def test_threaded_directions_equal_serial(
    n_tracks: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    arrays = _episode(n_tracks, 12.0)
    if n_tracks == 4:
        arrays["t3"] = np.zeros_like(arrays["t3"])
    with SampleScratch(tmp_path) as scratch:
        tracks = {}
        for tid, arr in arrays.items():
            tracks[tid] = scratch.allocate(arr.size, np.float32)
            tracks[tid][0 : arr.size] = arr
        profiles = {tid: track_profile(arr, SR) for tid, arr in arrays.items()}
        couplings = _couplings(tracks)
        serial = resolve_pair_directions(tracks, SR, profiles, couplings)
        workers = _record_threads(monkeypatch, debleed_similarity, "pair_frames")
        searchers: set[str] = set()
        real_lag = debleed_env_lag.fine_envelope_lag_ms

        def lag(*args):
            searchers.add(threading.current_thread().name)
            return real_lag(*args)

        monkeypatch.setattr(debleed_env_lag, "fine_envelope_lag_ms", lag)
        threaded = resolve_pair_directions(tracks, SR, profiles, couplings, parallel=True)

    assert list(threaded.items()) == list(serial.items())
    assert threading.current_thread().name not in workers
    assert searchers == {threading.current_thread().name}


@pytest.mark.parametrize(
    ("n_tracks", "seconds"), [(2, 12.0), (4, 12.0), (2, 140.0)], ids=["two", "four", "long"]
)
def test_threaded_couplings_equal_serial(
    n_tracks: int, seconds: float, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    arrays = _episode(n_tracks, seconds)
    preset = {("t0", "t1"): 4.5} if n_tracks == 4 else {}
    if n_tracks == 4:
        arrays["t3"] = np.zeros_like(arrays["t3"])
    total = min(arr.size for arr in arrays.values())
    if seconds > 100:
        assert total > 1 << 20
    with SampleScratch(tmp_path) as scratch:
        tracks = {}
        for tid, arr in arrays.items():
            tracks[tid] = scratch.allocate(arr.size, np.float32)
            tracks[tid][0 : arr.size] = arr
        profiles = {tid: track_profile(arr, SR) for tid, arr in arrays.items()}

        def resolve(**kwargs):
            return resolve_pair_couplings(
                tracks,
                SR,
                profiles,
                total,
                pair_lags_ms=preset,
                allocate=scratch.allocate,
                **kwargs,
            )

        serial = resolve()
        workers = _record_threads(monkeypatch, debleed_envelope, "_coupling_from_decimated")
        threaded = resolve(parallel=True)

    assert list(threaded.items()) == list(serial.items())
    assert threading.current_thread().name not in workers
    for pair, lag_ms in preset.items():
        assert threaded[pair].lag_ms == lag_ms


def _echo_peak_and_bound(
    seconds: float, workers: int, monkeypatch: pytest.MonkeyPatch
) -> tuple[int, int]:
    """Traced peak of the echo pair scan, and the bytes it budgets for each worker."""
    audio = _episode(2, seconds)
    cfg = bleed_echo.EchoConfig()
    levels = bleed_echo._track_levels(audio, bleed_echo._frame_samples(cfg, SR))
    bounds: list[int] = []

    def chosen(items: int, bytes_per_worker: int) -> int:
        bounds.append(bytes_per_worker)
        return workers

    monkeypatch.setattr(bleed_echo, "ram_bounded_workers", chosen)
    tracemalloc.start()
    try:
        bleed_echo._profile_pairs(
            audio, {tid: -20.0 for tid in audio}, sample_rate=SR, t0=0.0, cfg=cfg, levels=levels
        )
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return peak, bounds[0]


@pytest.mark.parametrize("workers", [1, 2])
def test_echo_memory_grows_no_faster_than_each_workers_budget(
    workers: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    short_peak, short_bound = _echo_peak_and_bound(300.0, workers, monkeypatch)
    long_peak, long_bound = _echo_peak_and_bound(1500.0, workers, monkeypatch)

    assert long_peak - short_peak <= workers * (long_bound - short_bound)
    assert long_peak <= workers * long_bound
