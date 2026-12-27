"""De-bleed memory must not grow with episode length (#6501)."""

from __future__ import annotations

import tracemalloc
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import (
    debleed_env_lag,
    debleed_envelope,
    debleed_hybrid,
    debleed_similarity,
)
from podcast_mcp.engines.debleed_hybrid import HybridDebleedResult, apply_hybrid_debleed
from podcast_mcp.engines.debleed_pipeline import debleed_config_from_defaults
from podcast_mcp.engines.debleed_roomtone import RoomToneTrack
from podcast_mcp.engines.debleed_samples import MutableSamples, SampleScratch, iter_spans
from podcast_mcp.engines.debleed_stage import HybridStage, open_stage, save_stage

RATE = 48000
TRACKS = 2
RAW_BYTES_PER_SAMPLE = 4
GROWTH_SHARE = 0.10


def _fill(scratch: SampleScratch, seconds: int, seed: int) -> dict[str, MutableSamples]:
    """Bursty noise with 15% cross-bleed, written a second at a time so it is never held whole."""
    size = seconds * RATE
    rng = np.random.default_rng(seed)
    tracks = {f"t{i}": scratch.allocate(size, np.float32) for i in range(TRACKS)}
    for lo, hi in iter_spans(size, RATE):
        gate = [float(rng.random() < 0.5) for _ in range(TRACKS)]
        voice = [rng.standard_normal(hi - lo).astype(np.float32) * 0.1 * g for g in gate]
        for i, tid in enumerate(tracks):
            bleed = sum(0.15 * v for j, v in enumerate(voice) if j != i)
            tracks[tid][lo:hi] = (
                voice[i] + bleed + rng.standard_normal(hi - lo).astype(np.float32) * 0.003
            )
    return tracks


def _peak_bytes(tmp_path: Path, seconds: int) -> int:
    cfg = debleed_config_from_defaults(load_defaults())
    with SampleScratch(tmp_path) as scratch:
        tracks = _fill(scratch, seconds, seed=1)
        tracemalloc.start()
        try:
            apply_hybrid_debleed(tracks, RATE, config=cfg, allocate=scratch.allocate)
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()


def _skip_block_processing(monkeypatch: pytest.MonkeyPatch) -> None:
    def identity(_ctx, tracks) -> HybridDebleedResult:
        return HybridDebleedResult(
            tracks=dict(tracks), stage2_regime="spectral_only", couplings={}, spectral_reports=()
        )

    monkeypatch.setattr(debleed_hybrid, "run_hybrid_block", identity)


def test_peak_python_memory_is_flat_in_episode_length(tmp_path: Path, monkeypatch) -> None:
    _skip_block_processing(monkeypatch)
    for module in (debleed_envelope, debleed_similarity):
        monkeypatch.setattr(module, "ram_bounded_workers", lambda _items, _bytes: 1)
    short_sec, long_sec = 60, 240
    short = _peak_bytes(tmp_path, short_sec)
    long = _peak_bytes(tmp_path, long_sec)
    added_samples = (long_sec - short_sec) * RATE * TRACKS
    assert long - short < GROWTH_SHARE * RAW_BYTES_PER_SAMPLE * added_samples, (short, long)


def _largest_item(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seconds: int) -> tuple[int, int]:
    """``(bytes, budget)`` of the largest analysis, after checking each one fits its budget.

    Items run one at a time: how many threads peak together varies by run, what each one holds
    does not.
    """
    budgets: list[int] = []
    items: list[tuple[int, int]] = []

    def four_threads(count: int, bytes_per_worker: int) -> int:
        budgets.append(bytes_per_worker)
        return min(4, count)

    def one_at_a_time(values, fn, *, max_workers):
        results = []
        for value in values:
            tracemalloc.reset_peak()
            before = tracemalloc.get_traced_memory()[0]
            results.append(fn(value))
            items.append((tracemalloc.get_traced_memory()[1] - before, budgets[-1]))
        return results

    for module in (debleed_envelope, debleed_similarity):
        monkeypatch.setattr(module, "ram_bounded_workers", four_threads)
        monkeypatch.setattr(module, "map_in_order", one_at_a_time)
    monkeypatch.setattr(debleed_env_lag, "map_in_order", one_at_a_time)
    _peak_bytes(tmp_path, seconds)

    assert len(budgets) == 2, "couplings and directions each budget their threads"
    assert all(used <= budget for used, budget in items), items
    return max(items)


def test_each_threaded_analysis_fits_the_bytes_budgeted_for_its_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skip_block_processing(monkeypatch)
    short, short_budget = _largest_item(tmp_path, monkeypatch, 60)
    long, long_budget = _largest_item(tmp_path, monkeypatch, 240)

    assert long - short <= long_budget - short_budget, (short, long)


def _stage_peak_bytes(tmp_path: Path, seconds: int) -> int:
    with SampleScratch(tmp_path) as scratch:
        stage = HybridStage(_fill(scratch, seconds, seed=1), {}, "spectral_only")
        tracemalloc.start()
        try:
            save_stage(tmp_path, "k", stage, lambda: None, 0, lambda _arrays: None)
            loaded = open_stage(tmp_path, "k", list(stage.tracks), scratch, lambda: None)
            assert loaded is not None
            for track in loaded.tracks.values():
                toned = RoomToneTrack(track, ((0, track.size),), None, RATE // 25)
                for lo, hi in iter_spans(toned.size, RATE):
                    toned[lo:hi]
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()


def test_storing_opening_and_reading_the_stage_is_flat_in_episode_length(tmp_path: Path) -> None:
    short_sec, long_sec = 60, 240
    short = _stage_peak_bytes(tmp_path, short_sec)
    long = _stage_peak_bytes(tmp_path, long_sec)
    added_samples = (long_sec - short_sec) * RATE * TRACKS
    assert long - short < GROWTH_SHARE * RAW_BYTES_PER_SAMPLE * added_samples, (short, long)
