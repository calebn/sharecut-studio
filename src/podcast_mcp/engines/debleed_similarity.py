"""Phase-invariant sub-band spectral similarity and pairwise directionality (#5631).

Provides gain-invariant, codec/phase-invariant bleed detection and directionality
assessment for multitrack de-bleed:

- Sub-band speech envelope correlation & AGC-normalized uncorrelated residual energy
  ratio (24 log-spaced speech bands from 120 Hz to 6.5 kHz) so broadband Zoom AGC jumps
  (±6 dB) and 0 dB normalized combined-call recordings still register as peer bleed
  while genuine uncorrelated victim speech smoothly opens ``own_protect``.
- Anti-symmetric pairwise directionality guard combining solo-speech superset asymmetry,
  high-frequency bandwidth rolloff (6-16 kHz vs 0.3-3 kHz), and causal lag so a clean
  local mic paired with a combined call recording is never attenuated.
- Phase-invariant power-domain STFT Wiener/MMSE transfer filter (``|H(f)|^2``) for
  lossy codec / head-movement bleed where complex phase subtraction abstains.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np

from podcast_mcp.engines.debleed_envelope import (
    DEFAULT_HOP_SEC,
    DEFAULT_WIN_SEC,
    PairBleedCoupling,
    envelope_to_db,
    normalized_frame_envelope,
    shift_frames,
    shift_samples,
    smooth_attack_release,
)
from podcast_mcp.engines.level_profile import VOICE_FLOOR_UNDER_SPEECH_DB, LevelProfile
from podcast_mcp.util.dsp import db_to_amplitude

_NUM_GUARD = 1e-12
_POWER_FLOOR_RATIO = 1e-8
_N_SPEECH_BANDS = 24
_SPEECH_LOW_HZ = 120.0
_SPEECH_HIGH_HZ = 6500.0
_MID_LOW_HZ = 300.0
_MID_HIGH_HZ = 3000.0
_HF_LOW_HZ = 6000.0
_HF_HIGH_HZ = 16000.0
_CLASSIC_BLEED_MAX_RATIO_DB = -3.5
_SOLO_SPEECH_UNDER_REF_DB = 14.0
_SOLO_LEAD_DB = 10.0
_ASYM_ALLOW_HIGH_LEVEL = 0.40
_ASYM_BLOCK_REVERSE = -0.60
_HF_TERM_CLIP = 2.0
_SIGMOID_CLIP = 20.0
_OWN_ALPHA_MIN = 0.25
_OWN_ALPHA_MAX = 4.0
_OWN_AGC_WINDOW_SEC = 0.6
_OWN_FLOOR_MULT = 2.0
_OWN_SMOOTH_SEC = 0.05
_OWN_RATIO_MID = 0.45
_OWN_RATIO_SPAN = 0.08
_FREQ_SMOOTH_KERNEL = np.array([0.2, 0.6, 0.2], dtype=np.float64)


@dataclass(frozen=True)
class PairDirectionAssessment:
    """Anti-symmetric directionality verdict for an ordered ``(victim, peer)`` pair."""

    allow_bleed: bool
    allow_high_level_copy: bool
    asym_score: float
    solo_asym: float
    hf_rolloff_db: float
    median_ratio_db: float | None


@dataclass(frozen=True)
class SimilarityOptions:
    """Opt-in #5695 Phase 1 similarity refinements (all disabled by default)."""

    two_timescale_agc: bool = False
    overlap_power_protect: bool = False
    broadband_mod_cue: bool = False


@dataclass(frozen=True)
class PairSimilarityProfile:
    """Frame-aligned sub-band spectral similarity and directionality for one pair."""

    direction: PairDirectionAssessment
    band_corr: np.ndarray
    uncorr_ratio: np.ndarray
    sim_bleed_prob: np.ndarray
    own_speech_prob: np.ndarray
    hop_sec: float


def _band_amplitudes(
    samples: np.ndarray,
    sample_rate: int,
    *,
    hop_sec: float,
    win_sec: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return ``(band_amp, mid_pow, hf_pow, frame_rms)`` on a uniform 10 ms grid."""
    arr = np.asarray(samples, dtype=np.float64).reshape(-1)
    hop = max(1, round(sample_rate * hop_sec))
    win = max(hop, round(sample_rate * win_sec))
    n_fft = 1
    while n_fft < win:
        n_fft <<= 1
    n_fft = max(n_fft, 512)
    if arr.size < win:
        arr = np.pad(arr, (0, win - arr.size), mode="constant")
    n_frames = 1 + max(0, (arr.size - win) // hop)
    frames = np.lib.stride_tricks.sliding_window_view(arr, win)[::hop][:n_frames]
    window = np.hanning(win + 1)[:-1]
    spec_pow = np.abs(np.fft.rfft(frames * window[None, :], n=n_fft, axis=1)) ** 2
    freqs = np.fft.rfftfreq(n_fft, 1.0 / max(sample_rate, 1))
    nyq = 0.45 * sample_rate
    hi_hz = min(_SPEECH_HIGH_HZ, nyq)
    lo_hz = min(_SPEECH_LOW_HZ, hi_hz * 0.5)
    edges = np.geomspace(max(lo_hz, 40.0), max(hi_hz, 200.0), _N_SPEECH_BANDS + 1)
    band_list: list[np.ndarray] = []
    for i in range(_N_SPEECH_BANDS):
        mask = (freqs >= edges[i]) & (freqs < edges[i + 1])
        if not np.any(mask):
            nearest = int(np.argmin(np.abs(freqs - 0.5 * (edges[i] + edges[i + 1]))))
            band_list.append(np.sqrt(np.maximum(spec_pow[:, nearest], 0.0)))
        else:
            band_list.append(np.sqrt(np.maximum(np.mean(spec_pow[:, mask], axis=1), 0.0)))
    band_amp = np.stack(band_list, axis=1)
    mid_mask = (freqs >= _MID_LOW_HZ) & (freqs <= min(_MID_HIGH_HZ, nyq))
    hf_mask = (freqs >= min(_HF_LOW_HZ, nyq * 0.7)) & (freqs <= min(_HF_HIGH_HZ, nyq))
    mid_pow = np.mean(spec_pow[:, mid_mask], axis=1) if np.any(mid_mask) else np.zeros(n_frames)
    hf_pow = np.mean(spec_pow[:, hf_mask], axis=1) if np.any(hf_mask) else np.zeros(n_frames)
    frame_rms = np.sqrt(np.mean(frames * frames, axis=1))
    return band_amp, mid_pow, hf_pow, frame_rms


def _local_band_correlation(
    v_band: np.ndarray,
    p_band: np.ndarray,
    *,
    window_frames: int = 17,
) -> np.ndarray:
    """Compute energy-weighted sliding-window sub-band envelope correlation per frame."""
    n_frames, n_bands = v_band.shape
    if n_frames == 0 or n_bands == 0:
        return np.zeros(n_frames, dtype=np.float64)
    w = min(max(5, window_frames | 1), max(5, n_frames | 1))
    pad = w // 2
    vp = np.pad(v_band, ((pad, pad), (0, 0)), mode="edge")
    pp = np.pad(p_band, ((pad, pad), (0, 0)), mode="edge")
    v_win = np.lib.stride_tricks.sliding_window_view(vp, w, axis=0)[:n_frames]
    p_win = np.lib.stride_tricks.sliding_window_view(pp, w, axis=0)[:n_frames]
    # v_win, p_win shape: (n_frames, n_bands, w)
    v_c = v_win - np.mean(v_win, axis=2, keepdims=True)
    p_c = p_win - np.mean(p_win, axis=2, keepdims=True)
    num = np.sum(v_c * p_c, axis=2)
    v_var = np.sum(v_c * v_c, axis=2)
    p_var = np.sum(p_c * p_c, axis=2)
    denom = np.sqrt(np.maximum(v_var * p_var, 0.0)) + _NUM_GUARD
    corr_fb = np.clip(num / denom, -1.0, 1.0)
    # Weight bands by local peer modulation energy so quiet/noise bands never dilute speech.
    weights = p_var
    w_sum = np.sum(weights, axis=1)
    active = w_sum > _NUM_GUARD
    out = np.zeros(n_frames, dtype=np.float64)
    out[active] = np.sum(corr_fb[active] * weights[active], axis=1) / w_sum[active]
    return np.clip(out, -1.0, 1.0)


def _agc_uncorrelated_ratio(
    v_band: np.ndarray,
    p_band: np.ndarray,
    band_corr: np.ndarray,
    peer_active: np.ndarray,
    *,
    alpha_min: float = 0.25,
    alpha_max: float = 4.0,
) -> np.ndarray:
    """Compute AGC-invariant uncorrelated victim spectral energy ratio in ``[0, 1]``."""
    n_frames = v_band.shape[0]
    if n_frames == 0:
        return np.ones(0, dtype=np.float64)
    fit_mask = peer_active & (band_corr >= 0.65)
    if int(np.count_nonzero(fit_mask)) < 6:
        fit_mask = peer_active & (band_corr >= 0.45)
    if int(np.count_nonzero(fit_mask)) < 4:
        return np.ones(n_frames, dtype=np.float64)
    # Per-band static transfer shape G_b (ratio of RMS amplitude across correlated frames).
    vp_dot = np.sum(v_band[fit_mask] * p_band[fit_mask], axis=0)
    pp_dot = np.sum(p_band[fit_mask] * p_band[fit_mask], axis=0) + _NUM_GUARD
    g_band = np.maximum(vp_dot / pp_dot, 0.0)
    pred = p_band * g_band[None, :]
    # Per-frame broadband AGC scalar alpha(t) absorbs ±12..16 dB Zoom AGC gain pumping while
    # preserving spectral-shape mismatches from genuine uncorrelated victim speech.
    v_pow = np.sum(v_band * v_band, axis=1)
    pred_pow = np.sum(pred * pred, axis=1)
    alpha = np.sum(v_band * pred, axis=1) / np.maximum(pred_pow, _NUM_GUARD)
    alpha = np.clip(alpha, alpha_min, alpha_max)
    excess = np.maximum(v_band - alpha[:, None] * pred, 0.0)
    excess_pow = np.sum(excess * excess, axis=1)
    ratio = np.ones(n_frames, dtype=np.float64)
    live = v_pow > _NUM_GUARD
    ratio[live] = np.clip(excess_pow[live] / v_pow[live], 0.0, 1.0)
    return ratio


def _wideband_envelope_corr(
    v_db: np.ndarray,
    p_db: np.ndarray,
    *,
    window_frames: int = 13,
) -> np.ndarray:
    """Compute sliding Pearson correlation of wideband log envelopes for unvoiced burst bleed."""
    n_frames = min(v_db.size, p_db.size)
    if n_frames == 0:
        return np.zeros(0, dtype=np.float64)
    w = min(max(5, window_frames | 1), max(5, n_frames | 1))
    pad = w // 2
    vp = np.pad(np.asarray(v_db[:n_frames], dtype=np.float64), (pad, pad), mode="edge")
    pp = np.pad(np.asarray(p_db[:n_frames], dtype=np.float64), (pad, pad), mode="edge")
    v_win = np.lib.stride_tricks.sliding_window_view(vp, w)[:n_frames]
    p_win = np.lib.stride_tricks.sliding_window_view(pp, w)[:n_frames]
    v_c = v_win - np.mean(v_win, axis=1, keepdims=True)
    p_c = p_win - np.mean(p_win, axis=1, keepdims=True)
    num = np.sum(v_c * p_c, axis=1)
    denom = (
        np.sqrt(np.maximum(np.sum(v_c * v_c, axis=1) * np.sum(p_c * p_c, axis=1), 0.0)) + _NUM_GUARD
    )
    return np.clip(num / denom, 0.0, 1.0)


def _moving_mean(values: np.ndarray, frames: int) -> np.ndarray:
    """Centered moving mean over ``frames`` (edges average what they have)."""
    if frames <= 1 or values.size == 0:
        return values.astype(np.float64, copy=True)
    csum = np.cumsum(np.r_[0.0, values.astype(np.float64)])
    idx = np.arange(values.size)
    lo = np.maximum(idx - frames // 2, 0)
    hi = np.minimum(idx + frames - frames // 2, values.size)
    return (csum[hi] - csum[lo]) / np.maximum(hi - lo, 1)


def _own_speech_prob(
    v_band: np.ndarray,
    p_band: np.ndarray,
    band_corr: np.ndarray,
    peer_active: np.ndarray,
    hop_sec: float,
    *,
    overlap_power_protect: bool = False,
    surge_guard: bool = False,
    uncorr_ratio: np.ndarray | None = None,
) -> np.ndarray:
    """Probability that the victim speaks over the peer's bleed (double-talk), per frame.

    Predicts the bleed spectrum from the peer's bands through a static per-band transfer
    and a slow (~0.6 s) broadband AGC gain, then measures how much victim energy sits
    above that prediction and the victim's own band floor. Unlike ``uncorr_ratio`` it
    does not refit the gain every frame, which absorbed the victim's own words during
    crosstalk (#5695). Smoothed over ~50 ms because words last longer than codec noise.
    """
    n_frames = v_band.shape[0]
    if n_frames == 0:
        return np.zeros(0, dtype=np.float64)
    fit_mask = peer_active & (band_corr >= 0.65)
    if int(np.count_nonzero(fit_mask)) < 6:
        fit_mask = peer_active & (band_corr >= (0.72 if overlap_power_protect else 0.45))
    if int(np.count_nonzero(fit_mask)) < 4:
        return np.zeros(n_frames, dtype=np.float64)
    vp_dot = np.sum(v_band[fit_mask] * p_band[fit_mask], axis=0)
    pp_dot = np.sum(p_band[fit_mask] * p_band[fit_mask], axis=0) + _NUM_GUARD
    pred = p_band * np.maximum(vp_dot / pp_dot, 0.0)[None, :]
    frame_alpha = np.sum(v_band * pred, axis=1) / np.maximum(
        np.sum(pred * pred, axis=1), _NUM_GUARD
    )
    if overlap_power_protect:
        # Median log-alpha filled at non-fit frames prevents double-talk frames from dragging
        # expected peer gain below actual bleed during continuous overlap (#5695).
        fill_log = float(np.median(np.log(np.clip(frame_alpha[fit_mask], 0.1, 10.0))))
        log_alpha = np.where(fit_mask, np.log(np.clip(frame_alpha, 0.1, 10.0)), fill_log)
        slow_win = max(5, round(_OWN_AGC_WINDOW_SEC / max(hop_sec, _NUM_GUARD)) | 1)
        pad = slow_win // 2
        padded = np.pad(log_alpha, (pad, pad), mode="edge")
        slow_log = np.median(
            np.lib.stride_tricks.sliding_window_view(padded, slow_win)[:n_frames], axis=1
        )
    else:
        log_alpha = np.where(
            fit_mask, np.log(np.clip(frame_alpha, _OWN_ALPHA_MIN, _OWN_ALPHA_MAX)), 0.0
        )
        slow_frames = max(1, round(_OWN_AGC_WINDOW_SEC / max(hop_sec, _NUM_GUARD)))
        weight = _moving_mean(fit_mask.astype(np.float64), slow_frames)
        slow_log = np.where(
            weight > 0.0, _moving_mean(log_alpha, slow_frames) / np.maximum(weight, _NUM_GUARD), 0.0
        )
    floor = np.percentile(v_band, 10.0, axis=0) * _OWN_FLOOR_MULT
    expected = np.maximum(pred * np.exp(slow_log)[:, None], floor[None, :])
    v_pow = np.sum(v_band * v_band, axis=1)
    if overlap_power_protect:
        # Uncorrelated additions add in power (V^2 ~= S^2 + B^2), whereas amplitude subtraction
        # (sqrt(2)-1)^2/2 ~= 0.085 under-detects 0 dB simultaneous overlap (#5695).
        v_pow_band = v_band * v_band
        exp_pow_band = expected * expected
        uncorr_pow = np.maximum(v_pow_band - exp_pow_band, 0.0)
        power_ratio = np.where(
            v_pow > _NUM_GUARD, np.sum(uncorr_pow, axis=1) / np.maximum(v_pow, _NUM_GUARD), 0.0
        )
        distinct_band = np.where(
            v_pow > _NUM_GUARD,
            np.sum(np.where(v_pow_band > 2.25 * exp_pow_band, uncorr_pow, 0.0), axis=1)
            / np.maximum(v_pow, _NUM_GUARD),
            0.0,
        )
        ratio = np.maximum(power_ratio, distinct_band)
        # When >=80% of speech bands correlate cleanly with the peer, EQ/room coloration
        # still mirrors peer speech rather than simultaneous uncorrelated victim speech.
        z_hi_bc = np.clip((band_corr - 0.80) / 0.05, -_SIGMOID_CLIP, _SIGMOID_CLIP)
        ratio = ratio * (1.0 - 0.85 / (1.0 + np.exp(-2.0 * z_hi_bc)))
        if surge_guard and uncorr_ratio is not None:
            # Pure Zoom AGC surges scale all peer bands proportionally (low spectral-shape
            # mismatch uncorr_ratio <= 0.16), even at step edges where band_corr dips to ~0.55.
            z_sc = np.clip((band_corr - 0.50) / 0.08, -_SIGMOID_CLIP, _SIGMOID_CLIP)
            surge_corr = 1.0 / (1.0 + np.exp(-2.0 * z_sc))
            z_ss = np.clip((uncorr_ratio - 0.16) / 0.04, -_SIGMOID_CLIP, _SIGMOID_CLIP)
            surge_shape = 1.0 / (1.0 + np.exp(2.0 * z_ss))
            ratio = ratio * (1.0 - 0.95 * surge_corr * surge_shape)
        smooth = _moving_mean(ratio, max(1, round(_OWN_SMOOTH_SEC / max(hop_sec, _NUM_GUARD))))
        z = np.clip((smooth - 0.45) / 0.08, -_SIGMOID_CLIP, _SIGMOID_CLIP)
        return np.where(peer_active, 1.0 / (1.0 + np.exp(-2.0 * z)), 0.0)

    excess = np.maximum(v_band - expected, 0.0)
    ratio = np.where(
        v_pow > _NUM_GUARD, np.sum(excess * excess, axis=1) / np.maximum(v_pow, _NUM_GUARD), 0.0
    )
    smooth = _moving_mean(ratio, max(1, round(_OWN_SMOOTH_SEC / max(hop_sec, _NUM_GUARD))))
    z = np.clip((smooth - _OWN_RATIO_MID) / _OWN_RATIO_SPAN, -_SIGMOID_CLIP, _SIGMOID_CLIP)
    return np.where(peer_active, 1.0 / (1.0 + np.exp(-2.0 * z)), 0.0)


def _fine_envelope_lag_ms(
    victim: np.ndarray,
    peer: np.ndarray,
    sample_rate: int,
    *,
    max_lag_ms: float = 150.0,
) -> float:
    """Return signed 2 ms-grid envelope lag (positive = peer leads victim)."""
    hop = max(1, round(0.002 * sample_rate))
    win = max(hop, round(0.016 * sample_rate))
    n = min(victim.size, peer.size)
    if n < win + hop * 4:
        return 0.0
    nf = (n - win) // hop + 1
    v_f = np.lib.stride_tricks.sliding_window_view(victim[:n].astype(np.float64), win)[::hop][:nf]
    p_f = np.lib.stride_tricks.sliding_window_view(peer[:n].astype(np.float64), win)[::hop][:nf]
    ve = np.sqrt(np.mean(v_f * v_f, axis=1))
    pe = np.sqrt(np.mean(p_f * p_f, axis=1))
    ve = ve - np.mean(ve)
    pe = pe - np.mean(pe)
    denom = float(np.linalg.norm(ve) * np.linalg.norm(pe))
    if denom <= _NUM_GUARD:
        return 0.0
    ve /= np.linalg.norm(ve)
    pe /= np.linalg.norm(pe)
    max_s = min(round(max_lag_ms / 2.0), nf // 4)
    best_s = 0
    best_r = -1.0
    for s in range(-max_s, max_s + 1):
        r = float(np.dot(ve[s:], pe[: nf - s])) if s >= 0 else float(np.dot(ve[: nf + s], pe[-s:]))
        if r > best_r:
            best_r = r
            best_s = s
    if best_r < 0.25:
        return 0.0
    return float(best_s * 2.0)


def _correlated_hf_stats(
    victim_db: np.ndarray,
    peer_db: np.ndarray,
    v_mid_pow: np.ndarray,
    v_hf_pow: np.ndarray,
    p_mid_pow: np.ndarray,
    p_hf_pow: np.ndarray,
    corr_active: np.ndarray,
) -> tuple[float | None, float]:
    """Return ``(median_ratio_db, hf_rolloff_db)`` over correlated speech frames."""
    if int(np.count_nonzero(corr_active)) < 6:
        return None, 0.0
    median_ratio_db = float(np.median(victim_db[corr_active] - peer_db[corr_active]))
    v_hf_ratio = v_hf_pow[corr_active] / np.maximum(v_mid_pow[corr_active], _NUM_GUARD)
    p_hf_ratio = p_hf_pow[corr_active] / np.maximum(p_mid_pow[corr_active], _NUM_GUARD)
    v_hf_db = 10.0 * math.log10(max(float(np.median(v_hf_ratio)), _POWER_FLOOR_RATIO))
    p_hf_db = 10.0 * math.log10(max(float(np.median(p_hf_ratio)), _POWER_FLOOR_RATIO))
    # Positive when peer has MORE HF fidelity than victim (victim is rolled-off bleed/codec).
    return median_ratio_db, p_hf_db - v_hf_db


def assess_pair_direction(
    victim_db: np.ndarray,
    peer_db: np.ndarray,
    band_corr: np.ndarray,
    victim_profile: LevelProfile,
    peer_profile: LevelProfile,
    *,
    median_ratio_db: float | None,
    hf_rolloff_db: float,
    lag_ms: float | None,
    env_lag_ms: float,
) -> PairDirectionAssessment:
    """Determine anti-symmetrically whether ``peer -> victim`` is a valid bleed/copy direction."""
    if not victim_profile.live or not peer_profile.live:
        return PairDirectionAssessment(False, False, 0.0, 0.0, 0.0, None)
    p_floor = (
        peer_profile.voice_floor_db - peer_profile.live_reference_db
        if math.isfinite(peer_profile.voice_floor_db)
        else -VOICE_FLOOR_UNDER_SPEECH_DB
    )

    # Loud uncorrelated solo-speech superset check: combined track contains S_v absent from P.
    v_solo = int(
        np.count_nonzero(
            (victim_db >= -_SOLO_SPEECH_UNDER_REF_DB)
            & (victim_db - peer_db >= _SOLO_LEAD_DB)
            & (band_corr < 0.50)
        )
    )
    p_solo = int(
        np.count_nonzero(
            (peer_db >= -_SOLO_SPEECH_UNDER_REF_DB)
            & (peer_db - victim_db >= _SOLO_LEAD_DB)
            & (band_corr < 0.50)
        )
    )
    solo_asym = (v_solo - p_solo) / float(max(v_solo + p_solo, 20))

    effective_lag = env_lag_ms if abs(env_lag_ms) >= 1.5 else (lag_ms or 0.0)
    lag_term = math.copysign(0.5, effective_lag) if abs(effective_lag) >= 1.0 else 0.0
    hf_term = float(np.clip(hf_rolloff_db / 6.0, -_HF_TERM_CLIP, _HF_TERM_CLIP))
    asym_score = 1.5 * solo_asym + hf_term + lag_term

    # Also check classic peer-dominant lower-level bleed (handles symmetric two-way room bleed
    # where each mic carries -8..-20 dB bleed during the other speaker's solo turns).
    peer_dom = (peer_db >= p_floor + 3.0) & (peer_db >= victim_db + 2.0)
    peer_dom_ratio = (
        float(np.median(victim_db[peer_dom] - peer_db[peer_dom]))
        if int(np.count_nonzero(peer_dom)) >= 8
        else None
    )
    is_classic_low_bleed = (
        median_ratio_db is not None and median_ratio_db <= _CLASSIC_BLEED_MAX_RATIO_DB
    ) or (peer_dom_ratio is not None and peer_dom_ratio <= _CLASSIC_BLEED_MAX_RATIO_DB)

    allow_high_level_copy = (not is_classic_low_bleed) and asym_score >= _ASYM_ALLOW_HIGH_LEVEL
    # Block the reverse direction when victim is strongly cleaner than peer (clean local mic
    # paired with a combined call recording or heavy codec/speaker bleed copy).
    if asym_score <= _ASYM_BLOCK_REVERSE and (
        median_ratio_db is None or median_ratio_db > _CLASSIC_BLEED_MAX_RATIO_DB
    ):
        return PairDirectionAssessment(
            allow_bleed=False,
            allow_high_level_copy=False,
            asym_score=asym_score,
            solo_asym=solo_asym,
            hf_rolloff_db=hf_rolloff_db,
            median_ratio_db=median_ratio_db,
        )
    allow_bleed = is_classic_low_bleed or allow_high_level_copy
    return PairDirectionAssessment(
        allow_bleed=allow_bleed,
        allow_high_level_copy=allow_high_level_copy,
        asym_score=asym_score,
        solo_asym=solo_asym,
        hf_rolloff_db=hf_rolloff_db,
        median_ratio_db=median_ratio_db,
    )


def _sim_bleed_probability(
    band_corr: np.ndarray,
    v_db: np.ndarray,
    p_db: np.ndarray,
    uncorr_ratio: np.ndarray,
    peer_active: np.ndarray,
    hop_sec: float,
    opt: SimilarityOptions,
) -> np.ndarray:
    """Smooth probability that a frame is pure peer bleed (with #5695 burst & hangover cues)."""
    eff_corr = band_corr
    if opt.broadband_mod_cue:
        mod_frames = max(5, round(0.13 / max(hop_sec, _NUM_GUARD)) | 1)
        env_mod = _wideband_envelope_corr(v_db, p_db, window_frames=mod_frames)
        eff_corr = np.maximum(band_corr, np.where(uncorr_ratio <= 0.35, 0.92 * env_mod, band_corr))

    corr_mid = np.where(uncorr_ratio <= 0.14, 0.56, 0.65) if opt.two_timescale_agc else 0.65
    z_corr = np.clip((eff_corr - corr_mid) / 0.10, -_SIGMOID_CLIP, _SIGMOID_CLIP)
    corr_prob = 1.0 / (1.0 + np.exp(-2.0 * z_corr))
    z_uncorr = np.clip((uncorr_ratio - 0.25) / 0.08, -_SIGMOID_CLIP, _SIGMOID_CLIP)
    low_uncorr_prob = 1.0 / (1.0 + np.exp(2.0 * z_uncorr))
    raw_sim_prob = np.where(peer_active, corr_prob * low_uncorr_prob, 0.0)
    if opt.two_timescale_agc:
        hang_sim = smooth_attack_release(raw_sim_prob, hop_sec, attack_ms=22.0, release_ms=65.0)
        fast_drop = smooth_attack_release(raw_sim_prob, hop_sec, attack_ms=22.0, release_ms=14.0)
        return np.clip(np.where(uncorr_ratio > 0.32, fast_drop, hang_sim), 0.0, 1.0)
    return np.clip(
        smooth_attack_release(raw_sim_prob, hop_sec, attack_ms=40.0, release_ms=18.0), 0.0, 1.0
    )


def compute_pair_similarity(
    victim: np.ndarray,
    peer: np.ndarray,
    sample_rate: int,
    victim_profile: LevelProfile,
    peer_profile: LevelProfile,
    *,
    lag_ms: float | None = None,
    hop_sec: float = DEFAULT_HOP_SEC,
    win_sec: float = DEFAULT_WIN_SEC,
    options: SimilarityOptions | None = None,
) -> PairSimilarityProfile:
    """Compute gain-invariant sub-band similarity and directionality for ``(victim, peer)``."""
    opt = options or SimilarityOptions()
    n = min(victim.size, peer.size)
    v_arr = np.asarray(victim[:n], dtype=np.float64)
    p_arr = np.asarray(peer[:n], dtype=np.float64)
    lag_samples = round(((lag_ms or 0.0) / 1000.0) * sample_rate)
    p_aligned = shift_samples(p_arr, lag_samples)
    v_band, v_mid, v_hf, _ = _band_amplitudes(v_arr, sample_rate, hop_sec=hop_sec, win_sec=win_sec)
    p_band, p_mid, p_hf, _ = _band_amplitudes(
        p_aligned, sample_rate, hop_sec=hop_sec, win_sec=win_sec
    )
    v_env, _ = normalized_frame_envelope(
        v_arr, sample_rate, victim_profile, hop_sec=hop_sec, win_sec=win_sec
    )
    p_env, _ = normalized_frame_envelope(
        p_arr, sample_rate, peer_profile, hop_sec=hop_sec, win_sec=win_sec
    )
    n_f = min(v_band.shape[0], p_band.shape[0], v_env.size, p_env.size)
    v_band, p_band = v_band[:n_f], p_band[:n_f]
    v_mid, v_hf, p_mid, p_hf = v_mid[:n_f], v_hf[:n_f], p_mid[:n_f], p_hf[:n_f]
    v_db = envelope_to_db(v_env[:n_f])
    lag_frames = round(((lag_ms or 0.0) / 1000.0) / max(hop_sec, _NUM_GUARD))
    p_db_raw = envelope_to_db(p_env[:n_f])
    edge_fill = float(p_db_raw[-1]) if lag_frames < 0 else float(p_db_raw[0])
    p_db = shift_frames(p_db_raw, lag_frames, fill=edge_fill)

    if opt.two_timescale_agc:
        fast_f = max(5, round(0.06 / max(hop_sec, _NUM_GUARD)) | 1)
        slow_f = max(11, round(0.20 / max(hop_sec, _NUM_GUARD)) | 1)
        corr_fast = _local_band_correlation(v_band, p_band, window_frames=fast_f)
        corr_slow = _local_band_correlation(v_band, p_band, window_frames=slow_f)
        band_corr = np.maximum(corr_slow, 0.85 * corr_fast + 0.15 * corr_slow)
    else:
        band_corr = _local_band_correlation(v_band, p_band)
    p_floor = (
        peer_profile.voice_floor_db - peer_profile.live_reference_db
        if math.isfinite(peer_profile.voice_floor_db)
        else -VOICE_FLOOR_UNDER_SPEECH_DB
    )
    peer_active = p_db >= p_floor + 2.0
    a_min, a_max = (0.15, 6.5) if opt.two_timescale_agc else (0.25, 4.0)
    uncorr_ratio = _agc_uncorrelated_ratio(
        v_band, p_band, band_corr, peer_active, alpha_min=a_min, alpha_max=a_max
    )
    env_lag_ms = _fine_envelope_lag_ms(v_arr, p_arr, sample_rate)
    v_floor = (
        victim_profile.voice_floor_db - victim_profile.live_reference_db
        if math.isfinite(victim_profile.voice_floor_db)
        else -VOICE_FLOOR_UNDER_SPEECH_DB
    )
    corr_active = (
        (p_db >= p_floor + 3.0)
        & (v_db >= v_floor)
        & (band_corr >= 0.60)
        & (v_mid > _NUM_GUARD)
        & (p_mid > _NUM_GUARD)
    )
    median_ratio_db, hf_rolloff_db = _correlated_hf_stats(
        v_db, p_db, v_mid, v_hf, p_mid, p_hf, corr_active
    )
    direction = assess_pair_direction(
        v_db,
        p_db,
        band_corr,
        victim_profile,
        peer_profile,
        median_ratio_db=median_ratio_db,
        hf_rolloff_db=hf_rolloff_db,
        lag_ms=lag_ms,
        env_lag_ms=env_lag_ms,
    )
    return PairSimilarityProfile(
        direction=direction,
        band_corr=band_corr,
        uncorr_ratio=uncorr_ratio,
        sim_bleed_prob=_sim_bleed_probability(
            band_corr, v_db, p_db, uncorr_ratio, peer_active, hop_sec, opt
        ),
        own_speech_prob=_own_speech_prob(
            v_band,
            p_band,
            band_corr,
            peer_active,
            hop_sec,
            overlap_power_protect=opt.overlap_power_protect,
            surge_guard=opt.two_timescale_agc,
            uncorr_ratio=uncorr_ratio,
        ),
        hop_sec=hop_sec,
    )


def resample_frame_curve(values: np.ndarray, target_len: int) -> np.ndarray:
    """Linearly resample a 1-D per-frame curve to ``target_len`` frames."""
    arr = np.asarray(values, dtype=np.float64).reshape(-1)
    if target_len <= 0:
        return np.zeros(0, dtype=np.float64)
    if arr.size == 0:
        return np.zeros(target_len, dtype=np.float64)
    if arr.size == target_len:
        return arr.copy()
    if arr.size == 1:
        return np.full(target_len, float(arr[0]), dtype=np.float64)
    src_x = np.linspace(0.0, 1.0, arr.size)
    dst_x = np.linspace(0.0, 1.0, target_len)
    return np.interp(dst_x, src_x, arr)


def resolve_pair_directions(
    tracks: Mapping[str, np.ndarray],
    sample_rate: int,
    profiles: Mapping[str, LevelProfile],
    couplings: Mapping[tuple[str, str], PairBleedCoupling],
    *,
    options: SimilarityOptions | None = None,
) -> dict[tuple[str, str], PairDirectionAssessment]:
    """Compute global anti-symmetric directionality across full tracks for every pair."""
    track_ids = list(tracks.keys())
    out: dict[tuple[str, str], PairDirectionAssessment] = {}
    for victim_id in track_ids:
        for peer_id in track_ids:
            if victim_id == peer_id:
                continue
            cpl = couplings.get((victim_id, peer_id))
            lag_ms = cpl.lag_ms if cpl is not None else None
            sim = compute_pair_similarity(
                tracks[victim_id],
                tracks[peer_id],
                sample_rate,
                profiles[victim_id],
                profiles[peer_id],
                lag_ms=lag_ms,
                options=options,
            )
            out[(victim_id, peer_id)] = sim.direction
    return out


def apply_power_domain_stft_debleed(
    spec_y: np.ndarray,
    spec_x: np.ndarray,
    sim_bleed_prob_stft: np.ndarray,
    peer_active_stft: np.ndarray,
    *,
    max_attenuation_db: float = 28.0,
    dd_alpha: float = 0.88,
    over_subtraction: float = 1.15,
    preserve_room_floor: bool = True,
    fast_agc_track: bool = False,
) -> tuple[np.ndarray, int, float, bool]:
    """Phase-invariant power-domain STFT Wiener/MMSE de-bleed for codec/non-coherent bleed.

    Learns per-bin power transfer ``|H(f)|^2`` strictly on high-similarity peer-only frames,
    tracks slow broadband AGC gain ``alpha(t)^2`` on high-similarity frames (frozen on
    overlap so victim speech never inflates bleed estimates), and applies 2D-smoothed
    Ephraim-Malah Wiener suppression that preserves uncorrelated victim formants during
    simultaneous overlap.
    """
    n_frames, n_bins = spec_y.shape
    adapt_mask = peer_active_stft & (sim_bleed_prob_stft >= 0.65)
    n_adapt = int(np.count_nonzero(adapt_mask))
    if n_adapt < 10:
        return spec_y, n_adapt, 0.0, False

    y_pow = np.abs(spec_y) ** 2
    x_pow = np.abs(spec_x) ** 2
    x_sum = np.sum(x_pow[adapt_mask], axis=0)
    y_sum = np.sum(y_pow[adapt_mask], axis=0)
    reg = _POWER_FLOOR_RATIO * max(float(np.max(x_sum)), _NUM_GUARD)
    h_pow = np.maximum(y_sum / (x_sum + reg), 0.0)
    if n_bins >= 3:
        padded = np.pad(h_pow, (1, 1), mode="edge")
        h_pow = (
            _FREQ_SMOOTH_KERNEL[0] * padded[:-2]
            + _FREQ_SMOOTH_KERNEL[1] * padded[1:-1]
            + _FREQ_SMOOTH_KERNEL[2] * padded[2:]
        )

    # Track broadband AGC gain alpha(t)^2 strictly on high-similarity frames.
    pred_base = x_pow * h_pow[None, :]
    alpha_sq = np.ones(n_frames, dtype=np.float64)
    cur_alpha = 1.0
    a_min, a_max = (0.12, 8.0) if fast_agc_track else (0.25, 4.0)
    track_mask = peer_active_stft & (sim_bleed_prob_stft >= 0.45) if fast_agc_track else adapt_mask
    for t in range(n_frames):
        if track_mask[t]:
            bp = float(np.sum(pred_base[t]))
            if bp > _NUM_GUARD:
                inst = float(np.clip(np.sum(y_pow[t]) / bp, a_min, a_max))
                if fast_agc_track:
                    rate = 0.55 if inst > cur_alpha else 0.20
                    cur_alpha = (1.0 - rate) * cur_alpha + rate * inst
                else:
                    cur_alpha = 0.85 * cur_alpha + 0.15 * inst
        alpha_sq[t] = cur_alpha

    over_sub_t = 0.80 + max(over_subtraction - 0.80, 0.0) * np.clip(sim_bleed_prob_stft, 0.0, 1.0)
    bleed_pow = (over_sub_t * alpha_sq)[:, None] * pred_base
    min_gain = db_to_amplitude(-abs(max_attenuation_db))
    alpha = float(np.clip(dd_alpha, 0.0, 0.96))
    gain_tf = np.ones((n_frames, n_bins), dtype=np.float64)
    prev_clean_pow = y_pow[0].copy()
    for t in range(n_frames):
        if not peer_active_stft[t]:
            prev_clean_pow = y_pow[t]
            continue
        noise_p = np.maximum(bleed_pow[t], _NUM_GUARD)
        # Posterior SNR minus 1 estimates uncorrelated victim speech power per bin.
        inst_snr = np.maximum(y_pow[t] / noise_p - 1.0, 0.0)
        xi = alpha * (prev_clean_pow / noise_p) + (1.0 - alpha) * inst_snr
        g_t = np.clip(xi / (1.0 + xi), min_gain, 1.0)
        if n_bins >= 3:
            padded = np.pad(g_t, (1, 1), mode="edge")
            g_t = (
                _FREQ_SMOOTH_KERNEL[0] * padded[:-2]
                + _FREQ_SMOOTH_KERNEL[1] * padded[1:-1]
                + _FREQ_SMOOTH_KERNEL[2] * padded[2:]
            )
        gain_tf[t] = g_t
        prev_clean_pow = (g_t * g_t) * y_pow[t]

    if preserve_room_floor:
        floor_pow = np.percentile(y_pow, 10.0, axis=0)[None, :]
        floor_gain = np.clip(np.sqrt(floor_pow / np.maximum(y_pow, _NUM_GUARD)), 0.0, 1.0)
        gain_tf = np.maximum(gain_tf, floor_gain)

    out_spec = spec_y * gain_tf
    before_e = float(np.mean(y_pow[adapt_mask]))
    after_e = float(np.mean(np.abs(out_spec[adapt_mask]) ** 2))
    reduction_db = 10.0 * math.log10(max(before_e, _NUM_GUARD) / max(after_e, _NUM_GUARD))
    if reduction_db < 1.5 or not np.all(np.isfinite(out_spec)):
        return spec_y, n_adapt, reduction_db, False
    return out_spec, n_adapt, reduction_db, True
