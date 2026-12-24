"""De-bleed memory must not grow with episode length (#6501)."""

from __future__ import annotations

import tracemalloc
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import debleed_envelope, debleed_hybrid, debleed_similarity
from podcast_mcp.engines.debleed_hybrid import HybridDebleedResult, apply_hybrid_debleed
from podcast_mcp.engines.debleed_pipeline import debleed_config_from_defaults
from podcast_mcp.engines.debleed_samples import MutableSamples, SampleScratch, iter_spans
from podcast_mcp.engines.debleed_stage import HybridStage, load_stage, save_stage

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


def test_threaded_analysis_memory_grows_within_the_workers_budgets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """How many pairs overlap varies by run, so the limit is what the threads budgeted for."""
    _skip_block_processing(monkeypatch)
    budgets: list[int] = []

    def four_threads(items: int, bytes_per_worker: int) -> int:
        workers = min(4, items)
        budgets.append(workers * bytes_per_worker)
        return workers

    for module in (debleed_envelope, debleed_similarity):
        monkeypatch.setattr(module, "ram_bounded_workers", four_threads)
    short = _peak_bytes(tmp_path, 60)
    short_budgets = budgets.copy()
    budgets.clear()
    long = _peak_bytes(tmp_path, 240)

    # Couplings then directions: the stages run one after the other, so the larger one counts.
    assert len(budgets) == len(short_budgets) == 2
    allowed = max(b - a for a, b in zip(short_budgets, budgets, strict=True))
    assert long - short <= allowed, (short, long, allowed)


def _stage_peak_bytes(tmp_path: Path, seconds: int) -> int:
    with SampleScratch(tmp_path) as scratch:
        stage = HybridStage(_fill(scratch, seconds, seed=1), {}, "spectral_only")
        tracemalloc.start()
        try:
            save_stage(tmp_path, "k", stage, lambda: None)
            loaded = load_stage(
                tmp_path, "k", list(stage.tracks), seconds * RATE, scratch.allocate, lambda: None
            )
            assert loaded is not None
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()


def test_storing_and_loading_the_stage_is_flat_in_episode_length(tmp_path: Path) -> None:
    short_sec, long_sec = 60, 240
    short = _stage_peak_bytes(tmp_path, short_sec)
    long = _stage_peak_bytes(tmp_path, long_sec)
    added_samples = (long_sec - short_sec) * RATE * TRACKS
    assert long - short < GROWTH_SHARE * RAW_BYTES_PER_SAMPLE * added_samples, (short, long)
