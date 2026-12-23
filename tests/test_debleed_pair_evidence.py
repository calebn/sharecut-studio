"""One analysis per track pair and block, shared by both de-bleed stages (#6590)."""

from __future__ import annotations

import dataclasses

import numpy as np
import pytest

from podcast_mcp.engines import debleed_hybrid, debleed_pair_frames, debleed_similarity
from podcast_mcp.engines.debleed_envelope import resolve_pair_couplings, resolve_profiles
from podcast_mcp.engines.debleed_expander import apply_lag_compensated_expander
from podcast_mcp.engines.debleed_hybrid import HybridBlockContext, HybridDebleedConfig
from podcast_mcp.engines.debleed_similarity import (
    PairDirectionAssessment,
    compute_pair_similarity,
    resolve_block_evidence,
)
from podcast_mcp.engines.debleed_spectral import apply_spectral_debleed

SR = 16000
SECONDS = 8
DELAY_MS = {("a", "b"): 11, ("b", "a"): 3}


def _two_speakers_bleeding() -> dict[str, np.ndarray]:
    rng = np.random.default_rng(5)
    n = SECONDS * SR
    voice = {}
    for tid, (lo, hi) in {"a": (0, 5), "b": (4, 8)}.items():
        env = np.zeros(n, np.float32)
        for start in range(lo, hi):
            env[start * SR : start * SR + SR * 3 // 4] = 1.0
        voice[tid] = rng.standard_normal(n).astype(np.float32) * 0.1 * env
    out = {}
    for tid, peer in (("a", "b"), ("b", "a")):
        delay = DELAY_MS[(tid, peer)] * SR // 1000
        bleed = np.concatenate((np.zeros(delay, np.float32), voice[peer][:-delay]))
        floor = rng.standard_normal(n).astype(np.float32) * 0.002
        out[tid] = voice[tid] + 0.15 * bleed + floor
    return out


def _config(regime: str) -> HybridDebleedConfig:
    cfg = HybridDebleedConfig()
    if regime == "remote_lag_expander":
        spectral = dataclasses.replace(
            cfg.spectral, min_verified_reduction_db=1000.0, enable_power_fallback=False
        )
        cfg = dataclasses.replace(cfg, spectral=spectral)
    return cfg


def _stages_resolving_their_own(
    tracks: dict[str, np.ndarray], cfg: HybridDebleedConfig, regime: str
) -> dict[str, np.ndarray]:
    stage1 = apply_spectral_debleed(tracks, SR, config=cfg.spectral)
    if regime == "remote_lag_expander":
        assert not any(r.applied for r in stage1.pair_reports)
        return apply_lag_compensated_expander(
            stage1.tracks, SR, couplings=stage1.couplings, config=cfg.remote_expander
        ).tracks
    applied = [r for r in stage1.pair_reports if r.applied]
    assert applied
    threshold = cfg.residual_expander.double_talk.retention_min_stage1_db
    return apply_lag_compensated_expander(
        stage1.tracks,
        SR,
        sidechain_tracks=tracks,
        couplings=stage1.couplings,
        config=cfg.residual_expander,
        retention_pairs=frozenset(
            (r.victim_id, r.peer_id) for r in applied if r.estimated_reduction_db >= threshold
        ),
    ).tracks


def _run_block(tracks: dict[str, np.ndarray], cfg: HybridDebleedConfig):
    profiles = resolve_profiles(tracks, SR)
    ctx = HybridBlockContext(SR, profiles, cfg, None, None)
    return debleed_hybrid.run_hybrid_block(ctx, tracks)


@pytest.mark.parametrize("regime", ["spectral_plus_residual_expander", "remote_lag_expander"])
def test_shared_evidence_gives_the_samples_of_separate_analysis(regime: str) -> None:
    tracks = _two_speakers_bleeding()
    cfg = _config(regime)
    result = _run_block(tracks, cfg)
    assert result.stage2_regime == regime
    expected = _stages_resolving_their_own(tracks, cfg, regime)
    for tid in tracks:
        assert not np.array_equal(result.tracks[tid], tracks[tid])
        np.testing.assert_array_equal(result.tracks[tid], expected[tid])


def test_expander_on_another_frame_grid_resolves_its_own_evidence() -> None:
    tracks = _two_speakers_bleeding()
    base = HybridDebleedConfig()
    coarse = dataclasses.replace(base.residual_expander, hop_sec=0.01)
    cfg = dataclasses.replace(base, residual_expander=coarse)
    expected = _stages_resolving_their_own(tracks, cfg, "spectral_plus_residual_expander")
    result = _run_block(tracks, cfg)
    for tid in tracks:
        np.testing.assert_array_equal(result.tracks[tid], expected[tid])


def _directions_blocking_bleed_into_a(
    tracks: dict[str, np.ndarray],
) -> dict[tuple[str, str], PairDirectionAssessment]:
    profiles = resolve_profiles(tracks, SR)
    couplings = resolve_pair_couplings(tracks, SR, profiles, SECONDS * SR)
    own = resolve_block_evidence(tracks, SR, profiles, couplings, None)
    directions = {pair: ev.direction for pair, ev in own.items()}
    directions[("a", "b")] = dataclasses.replace(directions[("a", "b")], allow_bleed=False)
    return directions


@pytest.mark.parametrize("regime", ["spectral_plus_residual_expander", "remote_lag_expander"])
def test_a_block_obeys_the_episode_direction_over_its_own(regime: str) -> None:
    tracks = _two_speakers_bleeding()
    profiles = resolve_profiles(tracks, SR)
    directions = _directions_blocking_bleed_into_a(tracks)
    ctx = HybridBlockContext(SR, profiles, _config(regime), None, directions)
    result = debleed_hybrid.run_hybrid_block(ctx, tracks)
    assert result.stage2_regime == regime
    np.testing.assert_array_equal(result.tracks["a"], tracks["a"])
    assert not np.array_equal(result.tracks["b"], tracks["b"])


def test_the_expander_obeys_a_given_direction_over_its_own() -> None:
    tracks = _two_speakers_bleeding()
    result = apply_lag_compensated_expander(
        tracks,
        SR,
        pair_directions=_directions_blocking_bleed_into_a(tracks),
        config=HybridDebleedConfig().remote_expander,
    )
    np.testing.assert_array_equal(result.tracks["a"], tracks["a"])
    assert not np.array_equal(result.tracks["b"], tracks["b"])


def test_a_block_analyses_each_pair_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def spy(victim, peer, *args, **kwargs):
        calls.append(1)
        return compute_pair_similarity(victim, peer, *args, **kwargs)

    monkeypatch.setattr(debleed_similarity, "compute_pair_similarity", spy)
    _run_block(_two_speakers_bleeding(), HybridDebleedConfig())
    assert len(calls) == 2


def test_evidence_holds_only_pairs_whose_direction_allows_bleed() -> None:
    tracks = _two_speakers_bleeding()
    profiles = resolve_profiles(tracks, SR)
    couplings = resolve_pair_couplings(tracks, SR, profiles, SECONDS * SR)
    own = resolve_block_evidence(tracks, SR, profiles, couplings, None)
    assert set(own) == {("a", "b"), ("b", "a")}
    blocked = dataclasses.replace(own[("a", "b")].direction, allow_bleed=False)
    given = resolve_block_evidence(tracks, SR, profiles, couplings, {("a", "b"): blocked})
    assert set(given) == {("b", "a")}

    stage1 = apply_spectral_debleed(
        tracks, SR, couplings=couplings, pair_directions={("a", "b"): blocked}
    )
    skipped = [r for r in stage1.pair_reports if (r.victim_id, r.peer_id) == ("a", "b")]
    assert [(r.applied, r.adapt_frames) for r in skipped] == [(False, 0)]
    np.testing.assert_array_equal(stage1.tracks["a"], tracks["a"])


def test_a_given_direction_skips_the_lag_search(monkeypatch: pytest.MonkeyPatch) -> None:
    tracks = _two_speakers_bleeding()
    profiles = resolve_profiles(tracks, SR)
    couplings = resolve_pair_couplings(tracks, SR, profiles, SECONDS * SR)
    own = resolve_block_evidence(tracks, SR, profiles, couplings, None)

    def no_search(*_args, **_kwargs):
        raise AssertionError("fine envelope computed for a pair with a known direction")

    monkeypatch.setattr(debleed_similarity, "_fine_envelope", no_search)
    directions = {pair: ev.direction for pair, ev in own.items()}
    given = resolve_block_evidence(tracks, SR, profiles, couplings, directions)
    assert set(given) == set(own)
    for pair, ev in own.items():
        assert given[pair].direction == ev.direction
        np.testing.assert_array_equal(given[pair].sim_bleed_prob, ev.sim_bleed_prob)
        np.testing.assert_array_equal(given[pair].own_speech_prob, ev.own_speech_prob)
        np.testing.assert_array_equal(given[pair].uncorr_ratio, ev.uncorr_ratio)


def test_evidence_equals_analysing_each_pair_alone_at_its_own_lag() -> None:
    tracks = _two_speakers_bleeding()
    tracks["c"] = 0.9 * np.roll(tracks["a"], 80)
    profiles = resolve_profiles(tracks, SR)
    lags = {("a", "b"): 11.0, ("b", "a"): 3.0, ("a", "c"): -5.0, ("c", "a"): 5.0}
    lags |= {("b", "c"): -2.0, ("c", "b"): 3.0}
    couplings = resolve_pair_couplings(tracks, SR, profiles, SECONDS * SR, pair_lags_ms=lags)
    evidence = resolve_block_evidence(tracks, SR, profiles, couplings, None)
    assert evidence
    for (victim, peer), got in evidence.items():
        alone = compute_pair_similarity(
            tracks[victim],
            tracks[peer],
            SR,
            profiles[victim],
            profiles[peer],
            lag_ms=lags[(victim, peer)],
        )
        assert got.direction == alone.direction
        np.testing.assert_array_equal(got.sim_bleed_prob, alone.sim_bleed_prob)
        np.testing.assert_array_equal(got.own_speech_prob, alone.own_speech_prob)
        np.testing.assert_array_equal(got.uncorr_ratio, alone.uncorr_ratio)


def test_bands_are_computed_once_per_track_and_lag(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    real = debleed_pair_frames._band_amplitudes

    def spy(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(debleed_pair_frames, "_band_amplitudes", spy)
    tracks = _two_speakers_bleeding()
    profiles = resolve_profiles(tracks, SR)
    for lags, distinct in (
        ({("a", "b"): 0.0, ("b", "a"): 0.0}, 2),
        ({("a", "b"): 11.0, ("b", "a"): 3.0}, 4),
    ):
        calls.clear()
        couplings = resolve_pair_couplings(tracks, SR, profiles, SECONDS * SR, pair_lags_ms=lags)
        resolve_block_evidence(tracks, SR, profiles, couplings, None)
        assert len(calls) == distinct
