"""Candidate C: Adaptive frequency-domain multi-tap Wiener / NLMS spectral de-bleed (#5631).

Estimates the complex acoustic transfer path from lag-aligned peer tracks into each
victim track strictly on double-talk-free (peer-only) frames, then coherently subtracts
bleed across peer-only and simultaneous-overlap frames while smoothly protecting
victim-only speech on two-way room recordings.

During simultaneous speech overlap, processing uses pure linear complex multi-tap
subtraction (zero bin-by-bin nonlinear gating) to eliminate STFT musical noise / static.
On confirmed peer-only frames, an optional Ephraim-Malah decision-directed 2D
time-frequency smoothed post-filter gently cleans diffuse reverb tails down to the
victim's natural room-floor spectrum.

Every double-talk threshold and regularization term scales with each track's
``LevelProfile`` or local signal power, keeping processing gain-invariant under J1
(-12/-24 dB) recording level shifts.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache, partial
from itertools import pairwise

import numpy as np

from podcast_mcp.engines import debleed_kernels
from podcast_mcp.engines.debleed_envelope import (
    DEBLEED_MAX_LAG_SEC,
    PairBleedCoupling,
    apply_windowed_blocks,
    envelope_to_db,
    resolve_pair_couplings,
    resolve_profiles,
    shift_samples,
    smooth_attack_release,
)
from podcast_mcp.engines.debleed_similarity import (
    PairDirectionAssessment,
    PairEvidence,
    apply_power_domain_stft_debleed,
    resample_frame_curve,
    resolve_block_evidence,
    resolve_pair_directions,
)
from podcast_mcp.engines.level_profile import VOICE_FLOOR_UNDER_SPEECH_DB, LevelProfile
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, db_to_amplitude

_NUM_GUARD = 1e-12
_STFT_FLOOR_RATIO = 1e-8
_FREQ_SMOOTH_KERNEL = np.array([0.2, 0.6, 0.2], dtype=np.float64)
_COV_BINS = 32


@dataclass(frozen=True)
class SpectralDebleedConfig:
    """Configuration for adaptive frequency-domain multi-tap spectral de-bleed."""

    num_taps: int = 7
    pre_taps: int = 1
    ridge_ratio: float = 0.012
    nlms_step_size: float = 0.08
    block_sec: float = 24.0
    double_talk_margin_db: float = 2.5
    min_adapt_frames: int = 10
    min_verified_reduction_db: float = 1.0
    max_subtraction_ratio: float = 1.25
    use_postfilter: bool = True
    postfilter_peer_only: bool = True
    postfilter_beta: float = 0.85
    postfilter_dd_alpha: float = 0.86
    postfilter_freq_smooth: bool = True
    postfilter_max_attenuation_db: float = 14.0
    preserve_room_floor: bool = True
    max_lag_sec: float = DEBLEED_MAX_LAG_SEC
    enable_power_fallback: bool = True
    power_max_attenuation_db: float = 28.0
    power_over_subtraction: float = 1.15


@dataclass(frozen=True)
class SpectralPairReport:
    """Measured adaptation statistics for one ``(victim, peer)`` spectral cancellation pass."""

    victim_id: str
    peer_id: str
    lag_ms: float | None
    adapt_frames: int
    estimated_reduction_db: float
    applied: bool


@dataclass(frozen=True)
class SpectralDebleedResult:
    """Output tracks, discovered couplings, and per-pair spectral cancellation reports."""

    tracks: dict[str, np.ndarray]
    couplings: dict[tuple[str, str], PairBleedCoupling]
    pair_reports: tuple[SpectralPairReport, ...]


def _stft_params(sample_rate: int) -> tuple[int, int]:
    """Select power-of-two STFT size (~21-32 ms) and 75%-overlap hop for COLA synthesis."""
    if sample_rate >= 32000:
        n_fft = 1024
    elif sample_rate >= 12000:
        n_fft = 512
    else:
        n_fft = 256
    return n_fft, n_fft // 4


def _stft(samples: np.ndarray, n_fft: int, hop: int) -> tuple[np.ndarray, int]:
    """Periodic-Hann STFT returning complex matrix ``(n_frames, n_bins)`` and padded length."""
    arr = np.asarray(samples, dtype=np.float64).reshape(-1)
    pad_edge = n_fft // 2
    padded = np.pad(
        arr, (pad_edge, pad_edge), mode="reflect" if arr.size > pad_edge else "constant"
    )
    n_frames = 1 + max(0, math.ceil((padded.size - n_fft) / hop))
    total_padded = (n_frames - 1) * hop + n_fft
    if total_padded > padded.size:
        padded = np.pad(padded, (0, total_padded - padded.size), mode="constant")
    window = np.hanning(n_fft + 1)[:-1]
    frames = np.lib.stride_tricks.sliding_window_view(padded, n_fft)[::hop][:n_frames]
    spec = np.fft.rfft(frames * window[None, :], axis=1)
    return spec, total_padded


def _istft(spec: np.ndarray, n_fft: int, hop: int, total_padded: int, out_len: int) -> np.ndarray:
    """Exact COLA inverse STFT matching :func:`_stft`."""
    window = np.hanning(n_fft + 1)[:-1]
    time_frames = np.fft.irfft(spec, n=n_fft, axis=1) * window[None, :]
    win_sq = window * window
    out = np.zeros(total_padded, dtype=np.float64)
    norm = np.zeros(total_padded, dtype=np.float64)
    for idx in range(time_frames.shape[0]):
        start = idx * hop
        out[start : start + n_fft] += time_frames[idx]
        norm[start : start + n_fft] += win_sq
    pad_edge = n_fft // 2
    valid = norm > _NUM_GUARD
    out[valid] /= norm[valid]
    return out[pad_edge : pad_edge + out_len]


@dataclass(frozen=True)
class _TapHistory:
    """Multi-tap STFT regressors ``x[t, f, k] = spec_x[t - (k - pre_taps), f]``, zero outside.

    ``newest_first`` is ``(columns, n_bins)``, latest frame first, so the taps of a frame are
    consecutive rows of it and need no ``(n_frames, n_bins, num_taps)`` tensor.
    """

    newest_first: np.ndarray
    n_frames: int
    num_taps: int

    @classmethod
    def of(cls, spec_x: np.ndarray, num_taps: int, pre_taps: int) -> _TapHistory:
        n_frames, n_bins = spec_x.shape
        after = max(pre_taps, 0)
        before = max(num_taps - 1 - pre_taps, 0)
        rows = np.zeros((after + n_frames + before, n_bins), dtype=np.complex128)
        rows[after : after + n_frames] = spec_x[::-1]
        return cls(rows[after - pre_taps :], n_frames, num_taps)

    def start(self, frame: int) -> int:
        """Row of tap 0 of ``frame``; its taps are the ``num_taps`` rows from there."""
        return self.n_frames - 1 - frame

    def frames(self, mask: np.ndarray) -> np.ndarray:
        """The regressors of the frames in ``mask``, as a contiguous ``(t, f, k)`` copy."""
        windows = np.lib.stride_tricks.sliding_window_view(self.newest_first, self.num_taps, axis=0)
        return np.ascontiguousarray(windows[self.n_frames - 1 - np.flatnonzero(mask)])

    def power(self) -> np.ndarray:
        """``sum(abs(x) ** 2)`` over the taps, per frame and bin."""
        tap_power = np.abs(self.newest_first) ** 2
        total = np.zeros((self.n_frames, tap_power.shape[1]), dtype=np.float64)
        for k in range(self.num_taps):
            total += tap_power[k : k + self.n_frames]
        return np.ascontiguousarray(total[::-1])


def _frame_activity_masks(
    spec_y: np.ndarray,
    spec_x: np.ndarray,
    n_fft: int,
    hop_sec: float,
    victim_profile: LevelProfile,
    peer_profile: LevelProfile,
    *,
    double_talk_margin_db: float,
    sim_bleed_prob: np.ndarray | None = None,
    allow_high_level_copy: bool = False,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return ``(adapt_mask, apply_weight, peer_only_weight, peer_active)`` J1-invariant."""
    # Parseval RMS per STFT frame (windowed Hann power correction = sqrt(8/3)) normalized by each
    # track's global live_reference_db so sparse blocks share the exact episode speech reference.
    norm_scale = math.sqrt(max(n_fft, 1) * 0.375)
    y_rms = np.sqrt(np.mean(np.abs(spec_y) ** 2, axis=1)) / norm_scale
    x_rms = np.sqrt(np.mean(np.abs(spec_x) ** 2, axis=1)) / norm_scale
    y_norm = y_rms * db_to_amplitude(-victim_profile.live_reference_db)
    x_norm = x_rms * db_to_amplitude(-peer_profile.live_reference_db)
    y_rel = envelope_to_db(y_norm)
    x_rel = envelope_to_db(x_norm)

    if not np.any(x_rel > float(DIGITAL_SILENCE_DB) + 1.0) or not np.any(
        y_rel > float(DIGITAL_SILENCE_DB) + 1.0
    ):
        n_f = spec_y.shape[0]
        zeros = np.zeros(n_f, dtype=np.float64)
        return np.zeros(n_f, dtype=bool), zeros, zeros.copy(), np.zeros(n_f, dtype=bool)
    peer_floor_offset_db = (
        peer_profile.voice_floor_db - peer_profile.live_reference_db
        if math.isfinite(peer_profile.voice_floor_db)
        else -VOICE_FLOOR_UNDER_SPEECH_DB
    )
    peer_active = x_rel >= peer_floor_offset_db
    strict_peer_only = peer_active & (x_rel >= y_rel + double_talk_margin_db)
    if sim_bleed_prob is not None and (
        allow_high_level_copy or int(np.count_nonzero(strict_peer_only)) < 10
    ):
        sim_peer_only = peer_active & (sim_bleed_prob >= 0.72)
        if allow_high_level_copy:
            strict_peer_only = strict_peer_only | sim_peer_only
        else:
            strict_peer_only = strict_peer_only | (sim_peer_only & (y_rel <= x_rel + 6.0))
    victim_dominant = (y_rel >= peer_floor_offset_db) & (y_rel >= x_rel + double_talk_margin_db)
    if int(np.count_nonzero(strict_peer_only)) < 10 and int(np.count_nonzero(victim_dominant)) < 5:
        adapt_mask = peer_active
    else:
        adapt_mask = strict_peer_only

    # Smooth two-way shield: 0.0 when victim clearly dominates peer, 1.0 on peer-only + overlap.
    victim_lead_db = y_rel - x_rel
    z_shield = np.clip((victim_lead_db - double_talk_margin_db) / 2.0, -20.0, 20.0)
    not_victim_only = 1.0 / (1.0 + np.exp(2.0 * z_shield))
    if sim_bleed_prob is not None and allow_high_level_copy:
        not_victim_only = np.maximum(not_victim_only, sim_bleed_prob)
    z_peer = np.clip((x_rel - peer_floor_offset_db) / 3.0, -20.0, 20.0)
    peer_soft = 1.0 / (1.0 + np.exp(-2.0 * z_peer))
    apply_weight = smooth_attack_release(
        not_victim_only * peer_soft, hop_sec, attack_ms=12.0, release_ms=15.0
    )
    peer_only_weight = smooth_attack_release(
        adapt_mask.astype(np.float64), hop_sec, attack_ms=18.0, release_ms=45.0
    )
    return (
        adapt_mask,
        np.clip(apply_weight, 0.0, 1.0),
        np.clip(peer_only_weight, 0.0, 1.0),
        peer_active,
    )


def _covariance_by_tap_pair(x_p: np.ndarray) -> np.ndarray:
    """Per-bin tap covariance of ``x_p`` ``(t, f, k)``, from the upper triangle of tap pairs."""
    n_bins, n_taps = x_p.shape[1:]
    cov = np.empty((n_bins, n_taps, n_taps), dtype=np.complex128)
    edges = [*range(0, n_bins, _COV_BINS), n_bins]
    # einsum sums a lone bin in another order past 8192 frames, so no block holds just one.
    if len(edges) > 2 and edges[-1] - edges[-2] == 1:
        del edges[-2]
    for lo, hi in pairwise(edges):
        x = np.ascontiguousarray(x_p[:, lo:hi].transpose(2, 0, 1))
        x_conj = np.conj(x)
        block = cov[lo:hi]
        for i in range(n_taps):
            for j in range(i, n_taps):
                np.einsum("tf,tf->f", x_conj[i], x[j], out=block[:, i, j])
                if j > i:
                    # einsum sums up from +0.0, so the mirrored half never holds -0.0 either.
                    block[:, j, i] = np.conj(block[:, i, j]) + 0.0
    return cov


def _full_covariance(x_p: np.ndarray) -> np.ndarray:
    return np.einsum("tfi,tfj->fij", np.conj(x_p), x_p)


@cache
def _tap_pairs_match_einsum() -> bool:
    """False where this numpy build's einsum fuses multiply-add, so the halves are not mirrors."""
    parts = np.random.default_rng(0).standard_normal((2, 64, _COV_BINS + 1, 3))
    probe = parts[0] + 1j * parts[1]
    return _covariance_by_tap_pair(probe).tobytes() == _full_covariance(probe).tobytes()


def _normal_equations_numpy(x_p: np.ndarray, y_p: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Per-bin tap covariance and cross-correlation of ``x_p`` ``(t, f, k)`` with ``y_p``."""
    cov = _covariance_by_tap_pair(x_p) if _tap_pairs_match_einsum() else _full_covariance(x_p)
    return cov, np.einsum("tfi,tf->fi", np.conj(x_p), y_p)


_normal_equations = debleed_kernels.select_normal_equations(
    _normal_equations_numpy, debleed_kernels.load_extension()
)


def _solve_multitap_wiener(
    taps: _TapHistory,
    spec_y: np.ndarray,
    adapt_mask: np.ndarray,
    *,
    ridge_ratio: float,
) -> np.ndarray:
    """Solve regularized per-bin complex Wiener filter ``H`` of shape ``(n_bins, num_taps)``."""
    x_p = taps.frames(adapt_mask)
    y_p = spec_y[adapt_mask]
    n_taps = taps.num_taps
    cov, rhs = _normal_equations(x_p, y_p)
    mean_diag = np.real(np.trace(cov, axis1=1, axis2=2)) / max(n_taps, 1)
    floor_guard = _STFT_FLOOR_RATIO * max(float(np.max(mean_diag)), _NUM_GUARD)
    reg = np.maximum(ridge_ratio * mean_diag, floor_guard)
    eye = np.eye(n_taps, dtype=np.complex128)[None, :, :]
    cov_reg = cov + reg[:, None, None] * eye
    return np.linalg.solve(cov_reg, rhs[:, :, None])[:, :, 0]


def _sum_taps(products: np.ndarray, out: np.ndarray) -> None:
    """Sum ``(num_taps, n_bins)`` into ``out`` and use ``products`` as scratch.

    The order is that of ``np.add.reduce`` over up to 64 adjacent complex values (four running
    sums, then the rest one by one). Another order would change the output bytes.
    """
    n_taps = products.shape[0]
    paired = n_taps - n_taps % 4
    if paired:
        for k in range(4, paired):
            products[k % 4] += products[k]
        np.add(products[0], products[1], out=out)
        products[2] += products[3]
        out += products[2]
    else:
        out[:] = 0.0
    for k in range(paired, n_taps):
        out += products[k]
    out += 0.0  # as np.add.reduce, never -0.0


def _predict_with_nlms_tracking(
    taps: _TapHistory,
    spec_y: np.ndarray,
    h_init: np.ndarray,
    adapt_mask: np.ndarray,
    *,
    step_size: float,
    ridge_ratio: float,
) -> np.ndarray:
    """Predict bleed spectrogram using ``h_init`` with double-talk-gated NLMS tracking.

    ``step_size`` 0 keeps ``h_init`` for every frame.
    """
    n_taps = taps.num_taps
    h = np.ascontiguousarray(h_init.T).copy()
    pred = np.empty(spec_y.shape, dtype=np.complex128)
    power = taps.power()
    denom = power + np.maximum(ridge_ratio * np.mean(power, axis=0), _NUM_GUARD)
    history = taps.newest_first
    history_conj = np.conj(history)
    products = np.empty_like(h)
    adapts = adapt_mask & (step_size > 0.0)
    for t in range(taps.n_frames):
        now = slice(taps.start(t), taps.start(t) + n_taps)
        np.multiply(h, history[now], out=products)
        _sum_taps(products, pred[t])
        if adapts[t]:
            step = step_size * (spec_y[t] - pred[t]) / denom[t]
            np.multiply(step, history_conj[now], out=products)
            h += products
    return pred


def _gain_recursion_numpy(
    noise_pow: np.ndarray,
    inst_term: np.ndarray,
    res_pow: np.ndarray,
    alpha: float,
    min_gain: float,
    smooth: bool,
    weights: np.ndarray,
) -> np.ndarray:
    """Decision-directed Wiener gain ``(t, f)``: each frame reads the one before it."""
    n_frames, n_bins = res_pow.shape
    k_lo, k_mid, k_hi = weights
    gain_tf = np.ones((n_frames, n_bins), dtype=np.float64)
    edged = np.empty(n_bins + 2, dtype=np.float64)
    raw_gain = edged[1:-1]
    prev_clean_pow = res_pow[0].copy()
    for t in range(n_frames):
        xi = alpha * (prev_clean_pow / noise_pow[t]) + inst_term[t]
        np.divide(xi, 1.0 + xi, out=raw_gain)
        np.minimum(np.maximum(raw_gain, min_gain, out=raw_gain), 1.0, out=raw_gain)
        g_t = raw_gain
        if smooth:
            edged[0], edged[-1] = edged[1], edged[-2]
            g_t = k_lo * edged[:-2] + k_mid * raw_gain + k_hi * edged[2:]
        gain_tf[t] = g_t
        prev_clean_pow = (g_t * g_t) * res_pow[t]
    return gain_tf


_gain_recursion = debleed_kernels.select_gain_recursion(
    _gain_recursion_numpy, debleed_kernels.load_extension()
)


def _smoothed_postfilter_gain(
    spec_y: np.ndarray,
    residual: np.ndarray,
    pred_capped: np.ndarray,
    apply_weight: np.ndarray,
    peer_only_weight: np.ndarray,
    cfg: SpectralDebleedConfig,
) -> np.ndarray:
    """Ephraim-Malah decision-directed 2D-smoothed Wiener gain, bypassed on overlap by default."""
    n_bins = residual.shape[1]
    res_pow = np.abs(residual) ** 2
    bleed_pow = np.abs(pred_capped) ** 2
    min_gain = db_to_amplitude(-abs(cfg.postfilter_max_attenuation_db))
    alpha = float(np.clip(cfg.postfilter_dd_alpha, 0.0, 0.98))
    beta = max(cfg.postfilter_beta, 0.0)

    # Decision-directed temporal recursion eliminates frame-to-frame musical noise.
    noise_pow = np.maximum(beta * bleed_pow, _NUM_GUARD)
    inst_term = (1.0 - alpha) * np.maximum(res_pow / noise_pow, 0.0)
    smooth = cfg.postfilter_freq_smooth and n_bins >= 3
    gain_tf = _gain_recursion(
        noise_pow, inst_term, res_pow, alpha, min_gain, smooth, _FREQ_SMOOTH_KERNEL
    )

    if cfg.preserve_room_floor:
        floor_pow = np.percentile(np.abs(spec_y) ** 2, 10.0, axis=0)[None, :]
        floor_gain = np.clip(np.sqrt(floor_pow / np.maximum(res_pow, _NUM_GUARD)), 0.0, 1.0)
        gain_tf = np.maximum(gain_tf, floor_gain)

    # Bypass nonlinear post-filter during simultaneous overlap (pure linear subtraction only!)
    # so double-talk never exhibits STFT static/musical noise.
    gate_w = peer_only_weight if cfg.postfilter_peer_only else apply_weight
    return 1.0 - gate_w[:, None] * (1.0 - gain_tf)


def _cancel_single_peer(
    spec_y: np.ndarray,
    spec_x: np.ndarray,
    n_fft: int,
    hop_sec: float,
    victim_profile: LevelProfile,
    peer_profile: LevelProfile,
    cfg: SpectralDebleedConfig,
    *,
    sim_bleed_prob: np.ndarray | None = None,
    allow_high_level_copy: bool = False,
    waveform_coherent: bool = True,
) -> tuple[np.ndarray, int, float, bool]:
    """Run complex multi-tap Wiener/NLMS with phase-invariant power-domain fallback."""
    adapt_mask, apply_weight, peer_only_weight, peer_active = _frame_activity_masks(
        spec_y,
        spec_x,
        n_fft,
        hop_sec,
        victim_profile,
        peer_profile,
        double_talk_margin_db=cfg.double_talk_margin_db,
        sim_bleed_prob=sim_bleed_prob,
        allow_high_level_copy=allow_high_level_copy,
    )
    n_adapt = int(np.count_nonzero(adapt_mask))
    if waveform_coherent and n_adapt >= cfg.min_adapt_frames:
        taps = _TapHistory.of(spec_x, cfg.num_taps, cfg.pre_taps)
        h_wiener = _solve_multitap_wiener(taps, spec_y, adapt_mask, ridge_ratio=cfg.ridge_ratio)
        pred = _predict_with_nlms_tracking(
            taps,
            spec_y,
            h_wiener,
            adapt_mask,
            step_size=cfg.nlms_step_size,
            ridge_ratio=cfg.ridge_ratio,
        )
        pred_weighted = pred * apply_weight[:, None]
        y_mag = np.abs(spec_y)
        b_mag = np.abs(pred_weighted)
        cap_scale = np.minimum(
            1.0, (cfg.max_subtraction_ratio * y_mag) / np.maximum(b_mag, _NUM_GUARD)
        )
        pred_capped = pred_weighted * cap_scale
        residual = spec_y - pred_capped

        before_p = float(np.mean(np.abs(spec_y[adapt_mask]) ** 2))
        after_p = float(np.mean(np.abs(residual[adapt_mask]) ** 2))
        reduction_db = (
            10.0 * math.log10(max(before_p, _NUM_GUARD) / max(after_p, _NUM_GUARD))
            if before_p > _NUM_GUARD
            else 0.0
        )
        if reduction_db >= cfg.min_verified_reduction_db:
            if cfg.use_postfilter:
                eff_gain = _smoothed_postfilter_gain(
                    spec_y, residual, pred_capped, apply_weight, peer_only_weight, cfg
                )
                residual = residual * eff_gain
                after_post = float(np.mean(np.abs(residual[adapt_mask]) ** 2))
                reduction_db = 10.0 * math.log10(
                    max(before_p, _NUM_GUARD) / max(after_post, _NUM_GUARD)
                )
            return residual, n_adapt, reduction_db, True

    if cfg.enable_power_fallback and sim_bleed_prob is not None:
        return apply_power_domain_stft_debleed(
            spec_y,
            spec_x,
            sim_bleed_prob,
            peer_active,
            max_attenuation_db=cfg.power_max_attenuation_db,
            dd_alpha=cfg.postfilter_dd_alpha,
            over_subtraction=cfg.power_over_subtraction,
            preserve_room_floor=cfg.preserve_room_floor,
        )
    return spec_y, n_adapt, 0.0, False


def _apply_spectral_block(
    tracks: Mapping[str, np.ndarray],
    sample_rate: int,
    prof_map: Mapping[str, LevelProfile],
    cfg: SpectralDebleedConfig,
    *,
    pair_lags_ms: Mapping[tuple[str, str], float] | None = None,
    couplings: Mapping[tuple[str, str], PairBleedCoupling] | None = None,
    pair_directions: Mapping[tuple[str, str], PairDirectionAssessment] | None = None,
    evidence: Mapping[tuple[str, str], PairEvidence] | None = None,
) -> SpectralDebleedResult:
    """Run one single-pass spectral de-bleed block using pre-resolved global ``LevelProfile``s."""
    track_ids = list(tracks.keys())
    total_samples = min(np.asarray(tracks[tid]).size for tid in track_ids)
    resolved_couplings = resolve_pair_couplings(
        tracks,
        sample_rate,
        prof_map,
        total_samples,
        pair_lags_ms=pair_lags_ms,
        couplings=couplings,
        max_lag_sec=cfg.max_lag_sec,
    )
    if evidence is None:
        evidence = resolve_block_evidence(
            {tid: tracks[tid][:total_samples] for tid in track_ids},
            sample_rate,
            prof_map,
            resolved_couplings,
            pair_directions,
        )
    n_fft, hop = _stft_params(sample_rate)
    hop_sec = hop / sample_rate
    raw_specs: dict[str, tuple[np.ndarray, int]] = {
        tid: _stft(tracks[tid][:total_samples], n_fft, hop) for tid in track_ids
    }
    out_tracks: dict[str, np.ndarray] = {}
    reports: list[SpectralPairReport] = []
    for victim_id in track_ids:
        arr = np.asarray(tracks[victim_id][:total_samples], dtype=np.float32)
        if not prof_map[victim_id].live:
            out_tracks[victim_id] = arr.copy()
            continue
        cur_spec, total_padded = raw_specs[victim_id]
        cur_spec = cur_spec.copy()
        any_applied = False
        peers = sorted(
            (pid for pid in track_ids if pid != victim_id and prof_map[pid].live),
            key=lambda pid: resolved_couplings[(victim_id, pid)].peak_ncc,
            reverse=True,
        )
        for peer_id in peers:
            coupling = resolved_couplings[(victim_id, peer_id)]
            can_run_power = cfg.enable_power_fallback and coupling.coherent
            if not coupling.waveform_coherent and not can_run_power:
                reports.append(
                    SpectralPairReport(victim_id, peer_id, coupling.lag_ms, 0, 0.0, False)
                )
                continue
            lag_ms = coupling.lag_ms if coupling.lag_ms is not None else 0.0
            pair_evidence = evidence.get((victim_id, peer_id))
            if pair_evidence is None:
                reports.append(SpectralPairReport(victim_id, peer_id, lag_ms, 0, 0.0, False))
                continue
            lag_samples = round((lag_ms / 1000.0) * sample_rate)
            if lag_samples == 0:
                peer_spec = raw_specs[peer_id][0]
            else:
                shifted_peer = shift_samples(
                    np.asarray(tracks[peer_id][:total_samples], dtype=np.float64), lag_samples
                )
                peer_spec, _ = _stft(shifted_peer, n_fft, hop)
            n_frames = min(cur_spec.shape[0], peer_spec.shape[0])
            sim_stft = resample_frame_curve(pair_evidence.sim_bleed_prob, n_frames)
            updated_spec, n_adapt, red_db, applied = _cancel_single_peer(
                cur_spec[:n_frames],
                peer_spec[:n_frames],
                n_fft,
                hop_sec,
                prof_map[victim_id],
                prof_map[peer_id],
                cfg,
                sim_bleed_prob=sim_stft,
                allow_high_level_copy=pair_evidence.direction.allow_high_level_copy,
                waveform_coherent=coupling.waveform_coherent,
            )
            if applied:
                cur_spec[:n_frames] = updated_spec
                any_applied = True
            reports.append(SpectralPairReport(victim_id, peer_id, lag_ms, n_adapt, red_db, applied))
        if any_applied:
            reconstructed = _istft(cur_spec, n_fft, hop, total_padded, total_samples)
            out_tracks[victim_id] = reconstructed.astype(np.float32)
        else:
            out_tracks[victim_id] = arr.copy()
    return SpectralDebleedResult(
        tracks=out_tracks, couplings=resolved_couplings, pair_reports=tuple(reports)
    )


def apply_spectral_debleed(
    tracks: Mapping[str, np.ndarray],
    sample_rate: int,
    *,
    profiles: Mapping[str, LevelProfile] | None = None,
    pair_lags_ms: Mapping[tuple[str, str], float] | None = None,
    couplings: Mapping[tuple[str, str], PairBleedCoupling] | None = None,
    pair_directions: Mapping[tuple[str, str], PairDirectionAssessment] | None = None,
    config: SpectralDebleedConfig | None = None,
    evidence: Mapping[tuple[str, str], PairEvidence] | None = None,
) -> SpectralDebleedResult:
    """Apply adaptive frequency-domain multi-tap spectral de-bleed across ``tracks``.

    ``evidence`` is ``resolve_block_evidence`` of these tracks and ``couplings``; with it the
    tracks run as one block. ``None`` resolves it here.
    """
    cfg = config or SpectralDebleedConfig()
    track_ids = list(tracks.keys())
    if len(track_ids) < 2 or sample_rate <= 0:
        return SpectralDebleedResult(
            tracks={tid: np.asarray(arr, dtype=np.float32).copy() for tid, arr in tracks.items()},
            couplings={},
            pair_reports=(),
        )
    total_samples = min(np.asarray(tracks[tid]).size for tid in track_ids)
    if total_samples <= 0:
        return SpectralDebleedResult(
            tracks={tid: np.zeros(0, dtype=np.float32) for tid in track_ids},
            couplings={},
            pair_reports=(),
        )

    prof_map = resolve_profiles(tracks, sample_rate, profiles)
    block_len = round(cfg.block_sec * sample_rate)
    if (
        cfg.block_sec <= 0.0
        or total_samples <= round(block_len * 1.25)
        or couplings is not None
        or evidence is not None
    ):
        return _apply_spectral_block(
            tracks,
            sample_rate,
            prof_map,
            cfg,
            pair_lags_ms=pair_lags_ms,
            couplings=couplings,
            pair_directions=pair_directions,
            evidence=evidence,
        )

    global_dirs = pair_directions
    if global_dirs is None:
        global_cpls = resolve_pair_couplings(
            tracks,
            sample_rate,
            prof_map,
            total_samples,
            pair_lags_ms=pair_lags_ms,
            max_lag_sec=cfg.max_lag_sec,
        )
        global_dirs = resolve_pair_directions(
            tracks,
            sample_rate,
            prof_map,
            global_cpls,
        )

    best_couplings: dict[tuple[str, str], PairBleedCoupling] = {}
    all_reports: list[SpectralPairReport] = []

    def _run_block(sub: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
        res = _apply_spectral_block(
            sub,
            sample_rate,
            prof_map,
            cfg,
            pair_lags_ms=pair_lags_ms,
            pair_directions=global_dirs,
        )
        for pair, cpl in res.couplings.items():
            prev = best_couplings.get(pair)
            if prev is None or cpl.peak_ncc > prev.peak_ncc:
                best_couplings[pair] = cpl
        all_reports.extend(res.pair_reports)
        return res.tracks

    blended = apply_windowed_blocks(
        tracks, sample_rate, partial(map, _run_block), block_sec=cfg.block_sec
    )
    return SpectralDebleedResult(
        tracks=blended,
        couplings=best_couplings,
        pair_reports=tuple(all_reports),
    )
