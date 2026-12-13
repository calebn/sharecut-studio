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

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Literal

import numpy as np

from podcast_mcp.engines.debleed_doubletalk import DoubleTalkConfig
from podcast_mcp.engines.debleed_envelope import (
    COMB_FILTER_MAX_LAG_MS,
    PairBleedCoupling,
    apply_windowed_blocks,
    resolve_pair_couplings,
    resolve_profiles,
)
from podcast_mcp.engines.debleed_expander import (
    LagExpanderConfig,
    apply_lag_compensated_expander,
)
from podcast_mcp.engines.debleed_similarity import (
    PairDirectionAssessment,
    SimilarityOptions,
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

    tracks: dict[str, np.ndarray]
    stage2_regime: HybridRegime
    couplings: dict[tuple[str, str], PairBleedCoupling]
    spectral_reports: tuple[SpectralPairReport, ...]


def refined_hybrid_config() -> HybridDebleedConfig:
    """Variant 1 (``dsp_refined``): #5695 pre-compression DSP refinements for owner evaluation.

    Adds adaptive local AGC-ratio tracking ``R(t)``, two-timescale (60/200 ms) similarity
    with surge-proof double-talk guarding, power-domain & per-band overlap own-speech
    protection, wideband modulation cue for laughter/breathy bleed, and log-envelope
    coupling for quiet codec bleed under heavy crosstalk.
    """
    refined_dt = DoubleTalkConfig(
        retention_engage_percentile=20.0,
        retention_mid_gain_db=-3.5,
        retention_span_db=1.5,
        on_threshold=0.55,
        off_threshold=0.30,
        min_run_ms=120.0,
    )
    return HybridDebleedConfig(
        spectral=replace(
            _DEFAULT_SPECTRAL,
            two_timescale_agc=True,
            overlap_power_protect=True,
            broadband_mod_cue=True,
            log_envelope_coupling=True,
            fast_agc_track=True,
        ),
        residual_expander=replace(
            _DEFAULT_RESIDUAL_EXPANDER,
            two_timescale_agc=True,
            overlap_power_protect=True,
            broadband_mod_cue=True,
            log_envelope_coupling=True,
            adaptive_local_ratio=True,
            double_talk=refined_dt,
        ),
        remote_expander=replace(
            _DEFAULT_REMOTE_EXPANDER,
            two_timescale_agc=True,
            overlap_power_protect=True,
            broadband_mod_cue=True,
            log_envelope_coupling=True,
            adaptive_local_ratio=True,
            double_talk=refined_dt,
        ),
    )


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


def _apply_hybrid_block(
    tracks: Mapping[str, np.ndarray],
    sample_rate: int,
    prof_map: Mapping[str, LevelProfile],
    cfg: HybridDebleedConfig,
    *,
    pair_lags_ms: Mapping[tuple[str, str], float] | None = None,
    pair_directions: Mapping[tuple[str, str], PairDirectionAssessment] | None = None,
) -> HybridDebleedResult:
    """Run one single-pass Stage 1 + Stage 2 hybrid block using global ``LevelProfile``s."""
    stage1 = apply_spectral_debleed(
        tracks,
        sample_rate,
        profiles=prof_map,
        pair_lags_ms=pair_lags_ms,
        pair_directions=pair_directions,
        config=cfg.spectral,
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
        ).tracks
    else:
        final_tracks = stage1.tracks
    return HybridDebleedResult(
        tracks=final_tracks,
        stage2_regime=regime,
        couplings=stage1.couplings,
        spectral_reports=stage1.pair_reports,
    )


def apply_hybrid_debleed(
    tracks: Mapping[str, np.ndarray],
    sample_rate: int,
    *,
    profiles: Mapping[str, LevelProfile] | None = None,
    pair_lags_ms: Mapping[tuple[str, str], float] | None = None,
    config: HybridDebleedConfig | None = None,
) -> HybridDebleedResult:
    """Apply Stage 1 coherent spectral de-bleed followed by RAW-sidechain Stage 2 cleanup."""
    cfg = config or HybridDebleedConfig()
    track_ids = list(tracks.keys())
    if len(track_ids) < 2 or sample_rate <= 0:
        return HybridDebleedResult(
            tracks={tid: np.asarray(arr, dtype=np.float32).copy() for tid, arr in tracks.items()},
            stage2_regime="spectral_only",
            couplings={},
            spectral_reports=(),
        )
    total_samples = min(np.asarray(tracks[tid]).size for tid in track_ids)
    prof_map = resolve_profiles(tracks, sample_rate, profiles)
    global_dirs: dict[tuple[str, str], PairDirectionAssessment] | None = None
    if (
        cfg.spectral.use_similarity_mask
        or cfg.spectral.enable_power_fallback
        or cfg.residual_expander.use_similarity_own_protect
    ):
        global_cpls = resolve_pair_couplings(
            tracks,
            sample_rate,
            prof_map,
            total_samples,
            pair_lags_ms=pair_lags_ms,
            max_lag_sec=cfg.spectral.max_lag_sec,
            log_envelope=cfg.spectral.log_envelope_coupling
            or cfg.residual_expander.log_envelope_coupling,
        )
        global_dirs = resolve_pair_directions(
            tracks,
            sample_rate,
            prof_map,
            global_cpls,
            options=SimilarityOptions(
                two_timescale_agc=cfg.spectral.two_timescale_agc
                or cfg.residual_expander.two_timescale_agc,
                overlap_power_protect=cfg.spectral.overlap_power_protect
                or cfg.residual_expander.overlap_power_protect,
                broadband_mod_cue=cfg.spectral.broadband_mod_cue
                or cfg.residual_expander.broadband_mod_cue,
            ),
        )
    block_len = round(cfg.block_sec * sample_rate)
    if cfg.block_sec <= 0.0 or total_samples <= round(block_len * 1.25):
        return _apply_hybrid_block(
            tracks,
            sample_rate,
            prof_map,
            cfg,
            pair_lags_ms=pair_lags_ms,
            pair_directions=global_dirs,
        )

    best_couplings: dict[tuple[str, str], PairBleedCoupling] = {}
    all_reports: list[SpectralPairReport] = []
    chosen_regime: HybridRegime = "spectral_only"

    def _run_block(sub: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
        nonlocal chosen_regime
        res = _apply_hybrid_block(
            sub,
            sample_rate,
            prof_map,
            cfg,
            pair_lags_ms=pair_lags_ms,
            pair_directions=global_dirs,
        )
        if res.stage2_regime != "spectral_only":
            chosen_regime = res.stage2_regime
        for pair, cpl in res.couplings.items():
            prev = best_couplings.get(pair)
            if prev is None or cpl.peak_ncc > prev.peak_ncc:
                best_couplings[pair] = cpl
        all_reports.extend(res.spectral_reports)
        return res.tracks

    blended = apply_windowed_blocks(tracks, sample_rate, _run_block, block_sec=cfg.block_sec)
    return HybridDebleedResult(
        tracks=blended,
        stage2_regime=chosen_regime,
        couplings=best_couplings,
        spectral_reports=tuple(all_reports),
    )
