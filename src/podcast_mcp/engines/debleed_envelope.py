"""Shared gain-invariant envelope, lag-discovery, and interpolation primitives for de-bleed engines (#5631).

Every detector sidechain normalizes each track by its own ``LevelProfile.live_reference_db``
so gain curves and coupling estimates remain invariant under J1 (-12/-24 dB) single-mic
recording level shifts without altering output track loudness.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, overload

import numpy as np

from podcast_mcp.engines.debleed_samples import (
    FRAME_CHUNK,
    Allocate,
    FrameRepeat,
    MutableSamples,
    Samples,
    copy_float32,
    head,
    in_memory,
    iter_spans,
    merged_spans,
    read_edge_padded,
)
from podcast_mcp.engines.level_profile import LevelProfile, track_profile
from podcast_mcp.util.dsp import (
    DIGITAL_SILENCE_DB,
    DIGITAL_SILENCE_RMS,
    db_to_amplitude,
)
from podcast_mcp.util.parallel import map_in_order, ram_bounded_workers

DEBLEED_MAX_LAG_SEC = 0.50
COMB_FILTER_MAX_LAG_MS = 30.0
DEFAULT_HOP_SEC = 0.005
DEFAULT_WIN_SEC = 0.020
COUPLE_RATE = 8000
COHERENT_NCC_MIN = 0.18
COHERENT_Z_SCORE_MIN = 4.0
_CODEC_NCC_MIN = 0.14
_CODEC_Z_SCORE_MIN = 8.0
_STRONG_NCC_MIN = 0.70
_STRONG_EXCESS_MIN = 0.25
_ENV_LAG_TIE_TOL = 0.01
_ENV_LAG_TIE_MAX_FRAMES = 3
_ENV_COUPLE_HOP_SEC = 0.010
_ENV_COUPLE_NCC_MIN = 0.45
_ENV_COUPLE_Z_MIN = 4.0
_CANDIDATE_DOMINANCE_MARGIN_DB = 2.0
_NUM_GUARD = 1e-12
DECIMATE_BLOCKS = 1 << 18

Block = dict[str, np.ndarray]
BlockStream = Callable[[Iterator[Block]], Iterator[Mapping[str, np.ndarray]]]


@dataclass(frozen=True)
class PairBleedCoupling:
    """Measured acoustic coupling from ``peer`` into ``victim`` on the raw timeline."""

    victim_id: str
    peer_id: str
    lag_ms: float | None
    peak_ncc: float
    z_score: float
    coherent: bool
    waveform_coherent: bool = False
    envelope_ncc: float = 0.0


def resolve_profiles(
    tracks: Mapping[str, Samples],
    sample_rate: int,
    profiles: Mapping[str, LevelProfile] | None = None,
) -> dict[str, LevelProfile]:
    """Return a ``LevelProfile`` for every track, computing any missing ones."""
    resolved: dict[str, LevelProfile] = {}
    for tid, samples in tracks.items():
        if profiles is not None and tid in profiles:
            resolved[tid] = profiles[tid]
        else:
            resolved[tid] = track_profile(samples, sample_rate)
    return resolved


def normalized_frame_envelope(
    samples: Samples,
    sample_rate: int,
    profile: LevelProfile,
    *,
    hop_sec: float = DEFAULT_HOP_SEC,
    win_sec: float = DEFAULT_WIN_SEC,
    chunk_frames: int = FRAME_CHUNK,
) -> tuple[np.ndarray, int]:
    """Compute speech-reference-normalized Hann-weighted RMS envelope per hop frame.

    Returns ``(envelope, hop_samples)`` where ``envelope`` is float64 normalized so
    ``profile.live_reference_db`` maps to ``1.0`` (``0 dB``), preserving exact J1
    gain invariance across recording level differences. Frames are computed
    ``chunk_frames`` at a time, each reading only its own window of samples.
    """
    size = samples.size
    hop = max(1, round(sample_rate * hop_sec))
    win = max(hop, round(sample_rate * win_sec))
    if size == 0 or not profile.live:
        n_frames = max(1, math.ceil(size / hop)) if size else 0
        return np.zeros(n_frames, dtype=np.float64), hop

    scale = db_to_amplitude(-profile.live_reference_db)
    n_frames = max(1, math.ceil(size / hop))
    pad_left = win // 2
    window = np.hanning(win)
    weights = window / max(float(np.sum(window)), _NUM_GUARD)
    out = np.empty(n_frames, dtype=np.float64)
    for f_lo, f_hi in iter_spans(n_frames, chunk_frames):
        lo = f_lo * hop - pad_left
        scaled = read_edge_padded(samples, lo, lo + (f_hi - f_lo - 1) * hop + win) * scale
        frames = np.lib.stride_tricks.sliding_window_view(scaled, win)[::hop][: f_hi - f_lo]
        power = np.einsum("ij,j->i", frames * frames, weights)
        out[f_lo:f_hi] = np.sqrt(np.maximum(power, 0.0))
    return out, hop


def smooth_attack_release(
    values: np.ndarray,
    hop_sec: float,
    attack_ms: float,
    release_ms: float,
    *,
    lookahead_ms: float = 0.0,
) -> np.ndarray:
    """One-pole asymmetric attack/release smoother with optional offline lookahead."""
    src = np.asarray(values, dtype=np.float64).reshape(-1)
    if src.size == 0:
        return src.copy()
    if lookahead_ms > 0.0:
        shift = max(0, round((lookahead_ms / 1000.0) / max(hop_sec, _NUM_GUARD)))
        if 0 < shift < src.size:
            shifted = np.empty_like(src)
            shifted[:-shift] = src[shift:]
            shifted[-shift:] = src[-1]
            src = shifted
    a_att = (
        1.0 if attack_ms <= 0.0 else 1.0 - math.exp(-hop_sec / max(attack_ms / 1000.0, _NUM_GUARD))
    )
    a_rel = (
        1.0
        if release_ms <= 0.0
        else 1.0 - math.exp(-hop_sec / max(release_ms / 1000.0, _NUM_GUARD))
    )
    out = np.empty_like(src)
    state = float(src[0])
    out[0] = state
    for i in range(1, src.size):
        x = float(src[i])
        alpha = a_att if x >= state else a_rel
        state += alpha * (x - state)
        out[i] = state
    return out


def smooth_gain_envelope(
    target_gain: np.ndarray,
    hop_sec: float,
    attack_ms: float,
    release_ms: float,
    *,
    open_lookahead_ms: float = 0.0,
) -> np.ndarray:
    """Smooth a linear gain curve in ``(0, 1]`` where attack drops gain and release opens it.

    ``open_lookahead_ms`` shifts opening (rising gain) forward in time so speaker onsets
    reach unity gain before the first consonant lands, preventing onset chopping.
    """
    src = np.asarray(target_gain, dtype=np.float64).reshape(-1)
    if src.size == 0:
        return src.copy()
    if open_lookahead_ms > 0.0:
        shift = max(0, round((open_lookahead_ms / 1000.0) / max(hop_sec, _NUM_GUARD)))
        if 0 < shift < src.size:
            padded = np.pad(src, (0, shift), mode="edge")
            src = np.lib.stride_tricks.sliding_window_view(padded, shift + 1).max(axis=1)
    a_att = (
        1.0 if attack_ms <= 0.0 else 1.0 - math.exp(-hop_sec / max(attack_ms / 1000.0, _NUM_GUARD))
    )
    a_rel = (
        1.0
        if release_ms <= 0.0
        else 1.0 - math.exp(-hop_sec / max(release_ms / 1000.0, _NUM_GUARD))
    )
    out = np.empty_like(src)
    state = float(src[0])
    out[0] = state
    for i in range(1, src.size):
        g = float(src[i])
        alpha = a_att if g < state else a_rel
        state += alpha * (g - state)
        out[i] = state
    return out


def interpolate_frame_gains(
    frame_gains: np.ndarray, hop_samples: int, total_samples: int
) -> np.ndarray:
    """Linearly interpolate per-frame gains to sample rate with click-free boundaries."""
    if total_samples <= 0:
        return np.zeros(0, dtype=np.float64)
    gains = np.asarray(frame_gains, dtype=np.float64).reshape(-1)
    if gains.size == 0:
        return np.ones(total_samples, dtype=np.float64)
    if gains.size == 1:
        return np.full(total_samples, float(gains[0]), dtype=np.float64)
    centers = (np.arange(gains.size, dtype=np.float64) + 0.5) * hop_samples
    sample_idx = np.arange(total_samples, dtype=np.float64)
    return np.interp(sample_idx, centers, gains)


def envelope_to_db(envelope: np.ndarray) -> np.ndarray:
    """Convert a linear envelope array to dB with ``DIGITAL_SILENCE_DB`` floor."""
    arr = np.asarray(envelope, dtype=np.float64)
    out = np.full(arr.shape, float(DIGITAL_SILENCE_DB), dtype=np.float64)
    live = arr > DIGITAL_SILENCE_RMS
    out[live] = 20.0 * np.log10(arr[live])
    return out


def shift_frames(arr: np.ndarray, shift_frames_count: int, fill: float = 0.0) -> np.ndarray:
    """Shift a 1-D frame array by ``shift_frames_count`` (positive delays the signal)."""
    if shift_frames_count == 0 or arr.size == 0:
        return arr.copy()
    out = np.full_like(arr, fill)
    if 0 < shift_frames_count < arr.size:
        out[shift_frames_count:] = arr[:-shift_frames_count]
    elif shift_frames_count < 0 and -shift_frames_count < arr.size:
        out[:shift_frames_count] = arr[-shift_frames_count:]
    return out


def shift_samples(arr: np.ndarray, lag_samples: int) -> np.ndarray:
    """Shift a 1-D audio array by ``lag_samples`` (positive delays ``arr`` to align with victim)."""
    if lag_samples == 0 or arr.size == 0:
        return arr.copy()
    out = np.zeros_like(arr)
    if 0 < lag_samples < arr.size:
        out[lag_samples:] = arr[:-lag_samples]
    elif lag_samples < 0 and -lag_samples < arr.size:
        out[:lag_samples] = arr[-lag_samples:]
    return out


def coupling_factor(sample_rate: int) -> int:
    """How many input samples :func:`downsample_for_coupling` averages into one."""
    return max(1, round(sample_rate / COUPLE_RATE))


@overload
def downsample_for_coupling(samples: Samples, sample_rate: int) -> tuple[np.ndarray, int]: ...


@overload
def downsample_for_coupling(
    samples: Samples, sample_rate: int, *, allocate: Allocate
) -> tuple[MutableSamples, int]: ...


def downsample_for_coupling(
    samples: Samples, sample_rate: int, *, allocate: Allocate = in_memory
) -> Any:
    """Fast deterministic decimation to ~8 kHz for rapid ±500 ms NCC lag discovery.

    Reads ``DECIMATE_BLOCKS`` output samples at a time. The last chunk takes the remainder,
    so no chunk is a single row, whose mean can differ from the same row among many.
    """
    size = samples.size
    factor = coupling_factor(sample_rate)
    n_blocks = size // factor
    if factor <= 1 or n_blocks == 0:
        return copy_float32(samples, allocate), sample_rate
    out = allocate(n_blocks, np.float32)
    for lo, hi in merged_spans(n_blocks, DECIMATE_BLOCKS):
        block = np.asarray(samples[lo * factor : hi * factor], dtype=np.float32)
        out[lo:hi] = block.reshape(hi - lo, factor).mean(axis=1)
    return out, sample_rate // factor


def _is_waveform_coherent(peak_ncc: float, z_score: float, background_mean: float) -> bool:
    return (
        (peak_ncc >= COHERENT_NCC_MIN and z_score >= COHERENT_Z_SCORE_MIN)
        or (peak_ncc >= _CODEC_NCC_MIN and z_score >= _CODEC_Z_SCORE_MIN)
        or (peak_ncc >= _STRONG_NCC_MIN and (peak_ncc - background_mean) >= _STRONG_EXCESS_MIN)
    )


def _peer_window_mask(
    v_db: np.ndarray,
    p_db: np.ndarray,
    peer_floor_offset_db: float,
    pad_frames: int,
    *,
    min_frames: int,
) -> np.ndarray | None:
    """Frames where the peer speaks within the lag window and the victim is not louder.

    Coupling is only observable while the peer speaks. Frames where the peer is silent
    carry the victim's own speech, whose envelope swamps a quiet bleed copy, so they are
    left out. Falls back to quietest peer-active frames (or all peer-active frames) when
    too few are peer-dominant.
    """
    padded = np.pad(p_db, (pad_frames, pad_frames), constant_values=float(DIGITAL_SILENCE_DB))
    p_near_max = np.lib.stride_tricks.sliding_window_view(padded, 2 * pad_frames + 1).max(axis=1)
    peer_active = p_near_max >= peer_floor_offset_db
    mask = peer_active & (p_near_max >= v_db + _CANDIDATE_DOMINANCE_MARGIN_DB)
    if (
        int(np.count_nonzero(mask)) < min_frames
        and int(np.count_nonzero(peer_active)) >= min_frames
    ):
        diff = v_db[peer_active] - p_near_max[peer_active]
        q25 = float(np.percentile(diff, 25.0))
        quiet_quarter = peer_active & ((v_db - p_near_max) <= q25)
        if int(np.count_nonzero(quiet_quarter)) >= min_frames:
            mask = quiet_quarter
        else:
            med = float(np.median(diff))
            quiet_half = peer_active & ((v_db - p_near_max) <= med)
            if int(np.count_nonzero(quiet_half)) >= min_frames:
                mask = quiet_half
    if int(np.count_nonzero(mask)) < min_frames:
        mask = peer_active
    if int(np.count_nonzero(mask)) < min_frames:
        return None
    return mask


def _peer_floor_offset_db(peer_profile: LevelProfile) -> float:
    if math.isfinite(peer_profile.voice_floor_db):
        return peer_profile.voice_floor_db - peer_profile.live_reference_db
    return float(DIGITAL_SILENCE_DB)


def _ncc_peak_and_z(
    v_sig: np.ndarray,
    p_sig: np.ndarray,
    mask: np.ndarray,
    max_lag_f: int,
) -> tuple[float | None, float, float]:
    from podcast_mcp.engines.local_ncc import overlap_normalized_ncc

    frame_rate = round(1.0 / _ENV_COUPLE_HOP_SEC)
    lags, ncc = overlap_normalized_ncc(
        v_sig,
        p_sig,
        frame_rate,
        max_lag_sec=max_lag_f / frame_rate,
        mask=mask.astype(np.float64),
        signed=True,
    )
    if ncc.size == 0:
        return None, 0.0, 0.0
    best_i = int(np.argmax(ncc))
    peak = float(ncc[best_i])
    # A codec copy smears its envelope across neighbouring frames, so the peak is often a
    # near-tie between two lags. Take the one nearest zero: one frame (10 ms) too late
    # cost the expander about 6 dB of cleanup on Zoom-style bleed (#5695).
    if abs(int(lags[best_i])) <= _ENV_LAG_TIE_MAX_FRAMES:
        near_peak = np.flatnonzero(
            (ncc >= peak - _ENV_LAG_TIE_TOL * abs(peak)) & (np.abs(lags - lags[best_i]) <= 1)
        )
        best_i = int(near_peak[np.argmin(np.abs(lags[near_peak]))])
    lag_ms = float(lags[best_i]) * _ENV_COUPLE_HOP_SEC * 1000.0
    # The background is scored unsigned, as before: the sign only picks the peak, and a
    # signed background would widen its spread and lower z for the same peak.
    excl = abs(lags - lags[best_i]) > 3
    bg = np.abs(ncc[excl] if np.any(excl) else ncc)
    bg_std = max(float(np.std(bg)), 1e-4)
    z = (peak - float(np.mean(bg))) / bg_std
    return lag_ms, peak, z


def _envelope_passes(lag_ms: float | None, ncc: float, z: float) -> bool:
    return lag_ms is not None and (
        (ncc >= _ENV_COUPLE_NCC_MIN and z >= _ENV_COUPLE_Z_MIN) or (ncc >= 0.55 and z >= 1.2)
    )


def _estimate_envelope_coupling(
    v_ds: Samples,
    p_ds: Samples,
    ds_sr: int,
    victim_profile: LevelProfile,
    peer_profile: LevelProfile,
    *,
    max_lag_sec: float,
) -> tuple[float | None, float, float]:
    """Gain-invariant 10 ms RMS/log envelope NCC fallback for codec-distorted calls (Zoom/Opus).

    Measured only over frames where the peer speaks (#5695): a codec copy 10 to 24 dB under
    the peer keeps the peer's envelope shape, and trimmed log-dB scoring catches quiet bleed
    even under heavy crosstalk while keeping sign so floor ducking does not pass as bleed.
    """
    v_env, _ = normalized_frame_envelope(
        v_ds, ds_sr, victim_profile, hop_sec=_ENV_COUPLE_HOP_SEC, win_sec=0.02
    )
    p_env, _ = normalized_frame_envelope(
        p_ds, ds_sr, peer_profile, hop_sec=_ENV_COUPLE_HOP_SEC, win_sec=0.02
    )
    n_f = min(v_env.size, p_env.size)
    max_lag_f = min(max(1, round(max_lag_sec / _ENV_COUPLE_HOP_SEC)), n_f // 3)
    if n_f < 20 or max_lag_f < 1:
        return None, 0.0, 0.0
    v_env, p_env = v_env[:n_f], p_env[:n_f]
    v_db = envelope_to_db(v_env)
    p_db = envelope_to_db(p_env)
    mask = _peer_window_mask(
        v_db,
        p_db,
        _peer_floor_offset_db(peer_profile),
        max_lag_f,
        min_frames=20,
    )
    if mask is None:
        return None, 0.0, 0.0
    lin_lag, lin_peak, lin_z = _ncc_peak_and_z(v_env, p_env, mask, max_lag_f)
    if _envelope_passes(lin_lag, lin_peak, lin_z):
        return lin_lag, lin_peak, lin_z

    # Log-dB envelope fallback when linear envelope fails under heavy crosstalk (#5695).
    v_base = float(np.percentile(v_db[mask], 5.0))
    p_base = float(np.percentile(p_db[mask], 5.0))
    v_log = np.maximum(v_db - v_base, 0.0)
    p_log = np.maximum(p_db - p_base, 0.0)
    # Trim top residual outlier frames where victim burst dominates peer so quiet bleed shows through.
    eval_mask = mask
    v_med = float(np.percentile(v_db[mask] - p_db[mask], 65.0))
    trimmed = mask & ((v_db - p_db) <= v_med)
    if int(np.count_nonzero(trimmed)) >= 20:
        eval_mask = trimmed
    log_lag, log_peak, log_z = _ncc_peak_and_z(v_log, p_log, eval_mask, max_lag_f)
    if log_lag is not None and (
        _envelope_passes(log_lag, log_peak, log_z)
        or lin_lag is None
        or (log_peak, log_z) > (lin_peak, lin_z)
    ):
        return log_lag, log_peak, log_z
    return lin_lag, lin_peak, lin_z


def _coupling_from_decimated(
    v_ds: Samples,
    p_ds: Samples,
    ds_sr: int,
    victim_profile: LevelProfile,
    peer_profile: LevelProfile,
    *,
    victim_id: str,
    peer_id: str,
    max_lag_sec: float,
) -> PairBleedCoupling:
    n = min(v_ds.size, p_ds.size)
    if n < max(16, round(0.04 * ds_sr)):
        return PairBleedCoupling(victim_id, peer_id, None, 0.0, 0.0, False)
    v_ds, p_ds = head(v_ds, n), head(p_ds, n)

    v_env, hop = normalized_frame_envelope(v_ds, ds_sr, victim_profile, hop_sec=0.02, win_sec=0.02)
    p_env, _ = normalized_frame_envelope(p_ds, ds_sr, peer_profile, hop_sec=0.02, win_sec=0.02)
    v_db = envelope_to_db(v_env)
    p_db = envelope_to_db(p_env)
    pad_frames = max(1, round(max_lag_sec / 0.02))
    cand = _peer_window_mask(
        v_db, p_db, _peer_floor_offset_db(peer_profile), pad_frames, min_frames=1
    )
    cand_frames = cand if cand is not None else np.zeros(v_db.size, dtype=bool)
    mask = FrameRepeat(cand_frames, hop, n)

    from podcast_mcp.engines.local_ncc import measure_local_bleed_echo

    res = measure_local_bleed_echo(v_ds, p_ds, ds_sr, max_lag_sec=max_lag_sec, mask=mask)
    wf_ok = _is_waveform_coherent(res.peak_ncc, res.z_score, res.background_mean)
    env_lag, env_ncc, env_z = _estimate_envelope_coupling(
        v_ds,
        p_ds,
        ds_sr,
        victim_profile,
        peer_profile,
        max_lag_sec=max_lag_sec,
    )
    env_ok = _envelope_passes(env_lag, env_ncc, env_z)
    if wf_ok:
        lag_ms: float | None = res.lag_ms
    elif env_ok:
        lag_ms = env_lag
    else:
        lag_ms = None
    return PairBleedCoupling(
        victim_id=victim_id,
        peer_id=peer_id,
        lag_ms=lag_ms,
        peak_ncc=res.peak_ncc,
        z_score=res.z_score,
        coherent=(wf_ok or env_ok),
        waveform_coherent=wf_ok,
        envelope_ncc=env_ncc,
    )


def estimate_pair_coupling(
    victim: Samples,
    peer: Samples,
    sample_rate: int,
    victim_profile: LevelProfile,
    peer_profile: LevelProfile,
    *,
    victim_id: str = "victim",
    peer_id: str = "peer",
    max_lag_sec: float = DEBLEED_MAX_LAG_SEC,
) -> PairBleedCoupling:
    """Estimate acoustic lag and coherence from ``peer`` into ``victim`` without transcripts."""
    if not victim_profile.live or not peer_profile.live:
        return PairBleedCoupling(victim_id, peer_id, None, 0.0, 0.0, False)
    v_ds, ds_sr = downsample_for_coupling(victim, sample_rate)
    p_ds, _ = downsample_for_coupling(peer, sample_rate)
    return _coupling_from_decimated(
        v_ds,
        p_ds,
        ds_sr,
        victim_profile,
        peer_profile,
        victim_id=victim_id,
        peer_id=peer_id,
        max_lag_sec=max_lag_sec,
    )


def resolve_pair_couplings(
    tracks: Mapping[str, Samples],
    sample_rate: int,
    profiles: Mapping[str, LevelProfile],
    total_samples: int,
    *,
    pair_lags_ms: Mapping[tuple[str, str], float] | None = None,
    couplings: Mapping[tuple[str, str], PairBleedCoupling] | None = None,
    max_lag_sec: float = DEBLEED_MAX_LAG_SEC,
    allocate: Allocate = in_memory,
    parallel: bool = False,
) -> dict[tuple[str, str], PairBleedCoupling]:
    """Resolve pairwise acoustic couplings for every ordered ``(victim, peer)`` track pair.

    Each track is decimated once, however many pairs it takes part in. With ``parallel``, pairs
    are measured on threads; the result is the same, in the same order.
    """
    track_ids = list(tracks.keys())
    pairs = [(victim, peer) for victim in track_ids for peer in track_ids if victim != peer]
    given: dict[tuple[str, str], PairBleedCoupling] = {}
    measured: list[tuple[str, str]] = []
    for pair in pairs:
        victim_id, peer_id = pair
        if pair_lags_ms is not None and pair in pair_lags_ms:
            given[pair] = PairBleedCoupling(
                victim_id=victim_id,
                peer_id=peer_id,
                lag_ms=float(pair_lags_ms[pair]),
                peak_ncc=1.0,
                z_score=10.0,
                coherent=True,
                waveform_coherent=True,
                envelope_ncc=1.0,
            )
        elif couplings is not None and pair in couplings:
            given[pair] = couplings[pair]
        elif not profiles[victim_id].live or not profiles[peer_id].live:
            given[pair] = PairBleedCoupling(victim_id, peer_id, None, 0.0, 0.0, False)
        else:
            measured.append(pair)

    # Decimation allocates scratch, which only this thread may do.
    decimated: dict[str, tuple[Samples, int]] = {}
    for tid in (tid for pair in measured for tid in pair):
        if tid not in decimated:
            used = head(tracks[tid], min(total_samples, tracks[tid].size))
            decimated[tid] = downsample_for_coupling(used, sample_rate, allocate=allocate)

    def _measure(pair: tuple[str, str]) -> PairBleedCoupling:
        victim_id, peer_id = pair
        v_ds, ds_sr = decimated[victim_id]
        p_ds, _ = decimated[peer_id]
        return _coupling_from_decimated(
            v_ds,
            p_ds,
            ds_sr,
            profiles[victim_id],
            profiles[peer_id],
            victim_id=victim_id,
            peer_id=peer_id,
            max_lag_sec=max_lag_sec,
        )

    workers = 1
    if parallel and measured:
        longest = max(samples.size for samples, _ in decimated.values())
        workers = ram_bounded_workers(len(measured), (128 << 20) + 4 * longest)
    results = map_in_order(measured, _measure, max_workers=workers)
    given.update(zip(measured, results, strict=True))
    return {pair: given[pair] for pair in pairs}


def block_starts(total_samples: int, block_len: int) -> list[int]:
    """Start sample of each 50%-overlapping block; the last one ends at ``total_samples``."""
    starts = list(range(0, max(1, total_samples - block_len + 1), max(1, block_len // 2)))
    if starts[-1] + block_len < total_samples:
        starts.append(max(0, total_samples - block_len))
    return starts


@overload
def apply_windowed_blocks(
    tracks: Mapping[str, Samples],
    sample_rate: int,
    process: BlockStream,
    *,
    block_sec: float = 16.0,
) -> dict[str, np.ndarray]: ...


@overload
def apply_windowed_blocks(
    tracks: Mapping[str, Samples],
    sample_rate: int,
    process: BlockStream,
    *,
    block_sec: float = 16.0,
    allocate: Allocate,
) -> dict[str, MutableSamples]: ...


def apply_windowed_blocks(
    tracks: Mapping[str, Samples],
    sample_rate: int,
    process: BlockStream,
    *,
    block_sec: float = 16.0,
    allocate: Allocate = in_memory,
) -> Any:
    """Run ``process`` over 50%-overlapping raised-cosine blocks for mid-episode path changes.

    Tracks shorter than ``1.25 * block_sec`` run in a single pass with zero overhead.
    Longer tracks re-estimate local lag, transfer path, and bleed ratio per block and
    crossfade cleanly so mid-episode speaker-to-headphone switches never inject inverted bleed.

    Block starts only increase, so once block ``k`` is added every sample before the next
    start is final. Only a one-block float64 tail stays in memory; finished samples go to
    ``allocate``'s output.

    ``process`` yields one output per input block, in order. It may take later blocks before
    it yields an earlier one. A caller with a plain per-block function passes
    ``partial(map, fn)``.
    """
    track_ids = list(tracks.keys())
    if not track_ids or sample_rate <= 0:
        return {tid: copy_float32(tracks[tid], allocate) for tid in track_ids}
    total_samples = min(tracks[tid].size for tid in track_ids)
    block_len = max(1, round(block_sec * sample_rate))
    if block_sec <= 0.0 or total_samples <= round(block_len * 1.25):
        trimmed = {
            tid: np.asarray(tracks[tid][:total_samples], dtype=np.float32) for tid in track_ids
        }
        (whole,) = process(iter((trimmed,)))
        return {tid: copy_float32(arr, allocate) for tid, arr in whole.items()}

    starts = block_starts(total_samples, block_len)
    blocks = (
        {
            tid: np.asarray(
                tracks[tid][start : min(total_samples, start + block_len)], dtype=np.float32
            )
            for tid in track_ids
        }
        for start in starts
    )

    out = {tid: allocate(total_samples, np.float32) for tid in track_ids}
    accum = {tid: np.zeros(block_len, dtype=np.float64) for tid in track_ids}
    weight_sum = np.zeros(block_len, dtype=np.float64)
    for idx, (start, proc_sub) in enumerate(zip(starts, process(blocks), strict=True)):
        seg_len = min(total_samples, start + block_len) - start
        win = np.hanning(seg_len + 2)[1:-1].astype(np.float64)
        half = seg_len // 2
        if idx == 0:
            win[:half] = 1.0
        if idx == len(starts) - 1:
            win[half:] = 1.0
        weight_sum[:seg_len] += win
        for tid in track_ids:
            accum[tid][:seg_len] += np.asarray(proc_sub[tid][:seg_len], dtype=np.float64) * win

        final_end = starts[idx + 1] if idx + 1 < len(starts) else total_samples
        count = final_end - start
        valid = weight_sum[:count] > _NUM_GUARD
        for tid in track_ids:
            done = accum[tid][:count]
            done[valid] /= weight_sum[:count][valid]
            out[tid][start:final_end] = done.astype(np.float32)
            accum[tid] = np.concatenate((accum[tid][count:], np.zeros(count)))
        weight_sum = np.concatenate((weight_sum[count:], np.zeros(count)))
    return out
