"""Candidate D: Hybrid pre-compression spectral de-bleed + RAW-sidechain residual gain control (#5631).

Combines Stage 1 coherent frequency-domain multi-tap spectral cancellation (pure linear
subtraction during simultaneous speech overlap for zero STFT static, plus 2D-smoothed
Ephraim-Malah peer-only post-filtering) with a room-floor-clamped Stage 2 continuous
gain stage driven by pre-Stage-1 RAW sidechains:
- Detecting peer-only vs. own-speech on RAW ``tracks`` prevents Stage 1's nonlinear
  residual spikes from fooling Stage 2 into releasing early, while clamping Stage 2's
  target level to ``victim_profile.room_db`` pulls residual diffuse/Zoom tails cleanly
  down to the natural room floor without pumping or dropouts.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Literal

import numpy as np

from podcast_mcp.engines.debleed_envelope import (
    COMB_FILTER_MAX_LAG_MS,
    DEFAULT_HOP_SEC,
    DEFAULT_WIN_SEC,
    Block,
    PairBleedCoupling,
    apply_windowed_blocks,
    block_starts,
    resolve_pair_couplings,
    resolve_profiles,
)
from podcast_mcp.engines.debleed_expander import (
    LagExpanderConfig,
    apply_lag_compensated_expander,
)
from podcast_mcp.engines.debleed_samples import (
    Allocate,
    MutableSamples,
    Samples,
    copy_float32,
    head,
    in_memory,
)
from podcast_mcp.engines.debleed_similarity import (
    Pair,
    PairDirectionAssessment,
    PairEvidence,
    resolve_block_evidence,
    resolve_pair_directions,
)
from podcast_mcp.engines.debleed_spectral import (
    SpectralDebleedConfig,
    SpectralPairReport,
    apply_spectral_debleed,
)
from podcast_mcp.engines.level_profile import LevelProfile

HybridRegime = Literal[
    "spectral_plus_residual_expander",
    "remote_lag_expander",
    "spectral_only",
]

_DEFAULT_SPECTRAL = SpectralDebleedConfig(
    num_taps=7,
    pre_taps=1,
    ridge_ratio=0.012,
    nlms_step_size=0.08,
    min_verified_reduction_db=2.5,
    block_sec=0.0,
    use_postfilter=True,
    postfilter_peer_only=True,
    postfilter_beta=0.85,
    postfilter_dd_alpha=0.86,
    postfilter_freq_smooth=True,
    postfilter_max_attenuation_db=16.0,
    preserve_room_floor=True,
    power_max_attenuation_db=32.0,
)
_DEFAULT_RESIDUAL_EXPANDER = LagExpanderConfig(
    attack_ms=8.0,
    release_ms=200.0,
    open_lookahead_ms=15.0,
    peer_hold_ms=150.0,
    max_attenuation_db=42.0,
    own_protect_margin_db=6.5,
    soft_knee_db=4.5,
    preserve_room_floor=True,
    block_sec=0.0,
)
_DEFAULT_REMOTE_EXPANDER = LagExpanderConfig(
    attack_ms=8.0,
    release_ms=200.0,
    open_lookahead_ms=15.0,
    peer_hold_ms=160.0,
    max_attenuation_db=42.0,
    own_protect_margin_db=6.5,
    soft_knee_db=4.5,
    preserve_room_floor=True,
    block_sec=0.0,
)


@dataclass(frozen=True)
class HybridDebleedConfig:
    """Configuration for two-stage spectral + room-floor-preserving gain-control de-bleed."""

    spectral: SpectralDebleedConfig = field(default_factory=lambda: _DEFAULT_SPECTRAL)
    residual_expander: LagExpanderConfig = field(default_factory=lambda: _DEFAULT_RESIDUAL_EXPANDER)
    remote_expander: LagExpanderConfig = field(default_factory=lambda: _DEFAULT_REMOTE_EXPANDER)
    high_lag_threshold_ms: float = COMB_FILTER_MAX_LAG_MS
    block_sec: float = 24.0


@dataclass(frozen=True)
class HybridDebleedResult:
    """Output tracks, selected Stage 2 regime, pairwise couplings, and spectral reports."""

    tracks: Mapping[str, MutableSamples]
    stage2_regime: HybridRegime
    couplings: dict[tuple[str, str], PairBleedCoupling]
    spectral_reports: tuple[SpectralPairReport, ...]


def _select_stage2_regime(
    couplings: Mapping[tuple[str, str], PairBleedCoupling],
    spectral_reports: tuple[SpectralPairReport, ...],
    *,
    high_lag_threshold_ms: float,
    pair_directions: Mapping[tuple[str, str], PairDirectionAssessment] | None = None,
) -> HybridRegime:
    """Choose Stage 2 continuous gain control from Stage 1 outcome and acoustic coupling."""
    _ = high_lag_threshold_ms
    if any(r.applied for r in spectral_reports):
        return "spectral_plus_residual_expander"
    coherent_lags = [
        abs(c.lag_ms) for c in couplings.values() if c.coherent and c.lag_ms is not None
    ]
    if not coherent_lags:
        return "spectral_only"
    if pair_directions is not None and not any(d.allow_bleed for d in pair_directions.values()):
        return "spectral_only"
    return "remote_lag_expander"


@dataclass(frozen=True)
class HybridBlockContext:
    """What every block of one run shares. Small and picklable: a worker process gets it once."""

    sample_rate: int
    profiles: Mapping[str, LevelProfile]
    config: HybridDebleedConfig
    pair_lags_ms: Mapping[Pair, float] | None
    directions: Mapping[Pair, PairDirectionAssessment] | None


BlockRunner = Callable[[HybridBlockContext, Iterator[Block]], Iterator[HybridDebleedResult]]


def run_hybrid_block(ctx: HybridBlockContext, tracks: Block) -> HybridDebleedResult:
    """Run one single-pass Stage 1 + Stage 2 hybrid block using global ``LevelProfile``s."""
    sample_rate, prof_map, cfg = ctx.sample_rate, ctx.profiles, ctx.config
    pair_lags_ms, pair_directions = ctx.pair_lags_ms, ctx.directions
    couplings = resolve_pair_couplings(
        tracks,
        sample_rate,
        prof_map,
        min(arr.size for arr in tracks.values()),
        pair_lags_ms=pair_lags_ms,
        max_lag_sec=cfg.spectral.max_lag_sec,
    )
    evidence = resolve_block_evidence(tracks, sample_rate, prof_map, couplings, pair_directions)

    def _evidence_on_grid_of(expander: LagExpanderConfig) -> Mapping[Pair, PairEvidence] | None:
        grid = (expander.hop_sec, expander.win_sec)
        return evidence if grid == (DEFAULT_HOP_SEC, DEFAULT_WIN_SEC) else None

    stage1 = apply_spectral_debleed(
        tracks,
        sample_rate,
        profiles=prof_map,
        pair_lags_ms=pair_lags_ms,
        couplings=couplings,
        pair_directions=pair_directions,
        config=cfg.spectral,
        evidence=evidence,
    )
    regime = _select_stage2_regime(
        stage1.couplings,
        stage1.pair_reports,
        high_lag_threshold_ms=cfg.high_lag_threshold_ms,
        pair_directions=pair_directions,
    )
    if regime == "spectral_plus_residual_expander":
        final_tracks = apply_lag_compensated_expander(
            stage1.tracks,
            sample_rate,
            sidechain_tracks=tracks,
            profiles=prof_map,
            pair_lags_ms=pair_lags_ms,
            couplings=stage1.couplings,
            pair_directions=pair_directions,
            config=cfg.residual_expander,
            evidence=_evidence_on_grid_of(cfg.residual_expander),
            retention_pairs=frozenset(
                (r.victim_id, r.peer_id)
                for r in stage1.pair_reports
                if r.applied
                and r.estimated_reduction_db
                >= cfg.residual_expander.double_talk.retention_min_stage1_db
            ),
        ).tracks
    elif regime == "remote_lag_expander":
        final_tracks = apply_lag_compensated_expander(
            stage1.tracks,
            sample_rate,
            profiles=prof_map,
            pair_lags_ms=pair_lags_ms,
            couplings=stage1.couplings,
            pair_directions=pair_directions,
            config=cfg.remote_expander,
            evidence=_evidence_on_grid_of(cfg.remote_expander),
        ).tracks
    else:
        final_tracks = stage1.tracks
    return HybridDebleedResult(
        tracks=final_tracks,
        stage2_regime=regime,
        couplings=stage1.couplings,
        spectral_reports=stage1.pair_reports,
    )


def hybrid_block_count(total_samples: int, sample_rate: int, config: HybridDebleedConfig) -> int:
    """How many blocks :func:`apply_hybrid_debleed` runs over ``total_samples``."""
    block_len = round(config.block_sec * sample_rate)
    if config.block_sec <= 0.0 or total_samples <= round(block_len * 1.25):
        return 1
    return len(block_starts(total_samples, block_len))


def serial_blocks(
    ctx: HybridBlockContext,
    blocks: Iterator[Block],
    *,
    poll: Callable[[], None] = lambda: None,
) -> Iterator[HybridDebleedResult]:
    """Run each block in this process, in order; ``poll`` runs before each one."""
    for block in blocks:
        poll()
        yield run_hybrid_block(ctx, block)


def apply_hybrid_debleed(
    tracks: Mapping[str, Samples],
    sample_rate: int,
    *,
    profiles: Mapping[str, LevelProfile] | None = None,
    pair_lags_ms: Mapping[tuple[str, str], float] | None = None,
    config: HybridDebleedConfig | None = None,
    allocate: Allocate = in_memory,
    run_blocks: BlockRunner = serial_blocks,
) -> HybridDebleedResult:
    """Apply Stage 1 coherent spectral de-bleed followed by RAW-sidechain Stage 2 cleanup."""
    cfg = config or HybridDebleedConfig()
    track_ids = list(tracks.keys())
    if len(track_ids) < 2 or sample_rate <= 0:
        return HybridDebleedResult(
            tracks={tid: copy_float32(arr, allocate) for tid, arr in tracks.items()},
            stage2_regime="spectral_only",
            couplings={},
            spectral_reports=(),
        )
    total_samples = min(tracks[tid].size for tid in track_ids)
    full = {tid: head(tracks[tid], total_samples) for tid in track_ids}
    prof_map = resolve_profiles(full, sample_rate, profiles)
    global_cpls = resolve_pair_couplings(
        full,
        sample_rate,
        prof_map,
        total_samples,
        pair_lags_ms=pair_lags_ms,
        max_lag_sec=cfg.spectral.max_lag_sec,
        allocate=allocate,
        parallel=True,
    )
    global_dirs = resolve_pair_directions(
        full,
        sample_rate,
        prof_map,
        global_cpls,
        parallel=True,
    )
    ctx = HybridBlockContext(sample_rate, prof_map, cfg, pair_lags_ms, global_dirs)
    if hybrid_block_count(total_samples, sample_rate, cfg) == 1:
        return run_hybrid_block(
            ctx,
            {tid: np.asarray(arr[:total_samples], dtype=np.float32) for tid, arr in full.items()},
        )

    best_couplings: dict[Pair, PairBleedCoupling] = {}
    all_reports: list[SpectralPairReport] = []
    chosen_regime: HybridRegime = "spectral_only"

    def _folded(blocks: Iterator[Block]) -> Iterator[Mapping[str, np.ndarray]]:
        nonlocal chosen_regime
        for res in run_blocks(ctx, blocks):
            if res.stage2_regime != "spectral_only":
                chosen_regime = res.stage2_regime
            for pair, cpl in res.couplings.items():
                prev = best_couplings.get(pair)
                if prev is None or cpl.peak_ncc > prev.peak_ncc:
                    best_couplings[pair] = cpl
            all_reports.extend(res.spectral_reports)
            yield {tid: np.asarray(arr) for tid, arr in res.tracks.items()}

    blended = apply_windowed_blocks(
        tracks, sample_rate, _folded, block_sec=cfg.block_sec, allocate=allocate
    )
    return HybridDebleedResult(
        tracks=blended,
        stage2_regime=chosen_regime,
        couplings=best_couplings,
        spectral_reports=tuple(all_reports),
    )
