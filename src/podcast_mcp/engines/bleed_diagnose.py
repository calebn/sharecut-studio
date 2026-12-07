"""Acoustic before-vs-after bleed verification and structured cause attribution (#5630).

Measures peer-only residual bleed, ±500 ms overlap-normalized cross-track coherence,
room-floor continuity (gate pumping & digital-silence dropouts), own-speech preservation,
and worst-first flagged residual windows with deterministic root-cause tokens.

Every level threshold is relative to each track's ``LevelProfile`` or uses
``DIGITAL_SILENCE_RMS`` / ``DIGITAL_SILENCE_DB`` so measurements stay gain-invariant
under J1 (-12/-24 dB) recording level shifts.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

import numpy as np

from podcast_mcp.engines.bleed_echo import (
    LOCAL_BLEED_MAX_LAG_SEC,
    LocalBleedEchoResult,
    measure_local_bleed_echo,
    ncc_at_lag,
)
from podcast_mcp.engines.envelope_lag import MIN_COPY_SEC
from podcast_mcp.engines.level_profile import VOICE_FLOOR_OVER_ROOM_DB, LevelProfile, track_profile
from podcast_mcp.util.dsp import (
    DIGITAL_SILENCE_DB,
    DIGITAL_SILENCE_RMS,
    bool_runs,
    bridge_short_dips,
    clamp01,
    frame_rms_db,
)

DIAGNOSE_SAMPLE_RATE = 8000
FRAME_SEC = 0.02
MAX_BLEED_LAG_SEC = LOCAL_BLEED_MAX_LAG_SEC
COMB_FILTER_MAX_LAG_MS = 30.0
SHORT_ECHO_LIMIT_MS = 40.0
OFF_SPEAKER_MAX_LAG_MS = 300.0
ZERO_LAG_TOLERANCE_MS = 15.0

COHERENT_NCC_MIN = 0.18
COHERENT_Z_SCORE_MIN = 4.0
_STRONG_COHERENT_NCC_MIN = 0.70
_STRONG_COHERENT_EXCESS_MIN = 0.25
RESIDUAL_ABOVE_FLOOR_MIN_DB = 4.0
PUMPING_STEP_WARN_DB = 6.0
DROPOUT_FRAC_WARN = 0.05
PEER_DOMINANCE_MIN_DB = 4.0
OWN_OVER_PEER_MARGIN_DB = 2.0
ATTENUATE_MIN_REDUCTION_DROP_DB = 6.0
MIN_WINDOW_SEC = 0.12
WINDOW_MERGE_GAP_SEC = 0.25
MIN_PEER_ONLY_ABSTAIN_SEC = MIN_COPY_SEC
_STEP_CAP_DROP_DB = 40.0
_STEP_BASELINE_MARGIN_DB = 2.0
_STEP_FULL_PENALTY_DROP_DB = 18.0
_VAR_BASELINE_MARGIN_DB = 2.0
_VAR_FULL_PENALTY_SPAN_DB = 12.0
_DROPOUT_FULL_PENALTY_FRAC = 0.25
_OWN_DELTA_TOLERANCE_DROP_DB = 1.5
_OWN_DELTA_FULL_PENALTY_DROP_DB = 12.0
_ONSET_TAIL_FRAMES = 3
_BOUNDARY_CONTEXT_FRAMES = 25
_LIVE_FLOOR_MARGIN_DB = 1.0
_NCC_LAG_TOLERANCE_MS = 2.0

BleedRegime = Literal["comb_filter_risk", "echo_risk", "clean"]

CAUSE_NOT_ENABLED_IN_PIPELINE = "not_enabled_in_pipeline"
CAUSE_ECHO_LAG_GT_40MS = "echo_lag_gt_40ms"
CAUSE_LAG_GT_300MS = "lag_gt_300ms"
CAUSE_SHIELDED_BY_UNSUPPRESSED_WORD = "shielded_by_unsuppressed_word"
CAUSE_SHIELDED_BY_UNTRANSCRIBED_SPAN = "shielded_by_untranscribed_span"
CAUSE_MISSING_TRANSCRIPT = "missing_transcript"
CAUSE_PEER_ONLY_LT_20S_ABSTAIN = "peer_only_lt_20s_abstain"
CAUSE_ATTENUATE_20DB_RESIDUAL = "attenuate_20db_residual"
CAUSE_OFF_SPEAKER_ZERO_LAG_MISMATCH = "off_speaker_zero_lag_mismatch"
CAUSE_CLOBBERED_BLEED_RESTORE = "clobbered_bleed_restore"

ALL_BLEED_CAUSES = frozenset(
    {
        CAUSE_NOT_ENABLED_IN_PIPELINE,
        CAUSE_ECHO_LAG_GT_40MS,
        CAUSE_LAG_GT_300MS,
        CAUSE_SHIELDED_BY_UNSUPPRESSED_WORD,
        CAUSE_SHIELDED_BY_UNTRANSCRIBED_SPAN,
        CAUSE_MISSING_TRANSCRIPT,
        CAUSE_PEER_ONLY_LT_20S_ABSTAIN,
        CAUSE_ATTENUATE_20DB_RESIDUAL,
        CAUSE_OFF_SPEAKER_ZERO_LAG_MISMATCH,
        CAUSE_CLOBBERED_BLEED_RESTORE,
    }
)


@dataclass(frozen=True)
class BleedAttributionContext:
    """Timeline-clock metadata used to attribute residual bleed windows to root causes."""

    transcript_gate_enabled: bool = False
    bleed_handling: str = "auto"
    bleed_attenuation_db: float = 20.0
    victim_has_transcript: bool = True
    peer_has_transcript: bool = True
    victim_unsuppressed_word_spans: tuple[tuple[float, float], ...] = ()
    victim_untranscribed_spans: tuple[tuple[float, float], ...] = ()
    off_speaker_mute_spans: tuple[tuple[float, float], ...] = ()
    bleed_restore_spans: tuple[tuple[float, float], ...] = ()
    total_peer_only_sec: float | None = None


@dataclass(frozen=True)
class ResidualBleedWindow:
    """One contiguous timeline span where coherent residual bleed remains audible."""

    start: float
    end: float
    bleed_before_db: float
    bleed_after_db: float
    reduction_db: float
    residual_above_floor_db: float
    lag_ms: float | None
    ncc_before: float
    ncc_after: float
    causes: tuple[str, ...]


@dataclass(frozen=True)
class BleedPairDiagnosis:
    """Before-vs-after acoustic bleed diagnosis for one directed ``(victim, peer)`` pair."""

    victim_track_id: str
    peer_track_id: str
    window_start: float
    window_end: float
    peer_only_sec: float = 0.0
    bleed_before_db: float | None = None
    bleed_after_db: float | None = None
    reduction_db: float | None = None
    room_floor_db: float | None = None
    residual_above_floor_db: float | None = None
    lag_ms: float | None = None
    ncc_before: float = 0.0
    ncc_after: float = 0.0
    regime: BleedRegime = "clean"
    floor_step_max_db: float = 0.0
    floor_variance_db: float = 0.0
    dropout_fraction: float = 0.0
    room_floor_continuity_score: float = 1.0
    pumping_detected: bool = False
    dropout_detected: bool = False
    own_speech_rms_delta_db: float | None = None
    own_speech_onset_retention: float = 1.0
    own_speech_preservation_score: float = 1.0
    residual_windows: tuple[ResidualBleedWindow, ...] = ()
    causes: tuple[str, ...] = ()


@dataclass(frozen=True)
class _ContinuityMetrics:
    floor_step_max_db: float = 0.0
    floor_variance_db: float = 0.0
    dropout_fraction: float = 0.0
    room_floor_continuity_score: float = 1.0
    pumping_detected: bool = False
    dropout_detected: bool = False


@dataclass(frozen=True)
class _PreservationMetrics:
    own_speech_rms_delta_db: float | None = None
    own_speech_onset_retention: float = 1.0
    own_speech_preservation_score: float = 1.0


@dataclass(frozen=True)
class _PairMasks:
    peer_active_shifted: np.ndarray
    peer_only: np.ndarray
    owner_only: np.ndarray
    quiet_outside: np.ndarray
    room_floor_db: float | None


@dataclass(frozen=True)
class _PairAudio:
    victim_raw: np.ndarray
    victim_proc: np.ndarray
    peer_raw: np.ndarray
    victim_raw_db: np.ndarray
    victim_proc_db: np.ndarray
    sample_rate: int
    window_start: float


def _overlaps(spans: tuple[tuple[float, float], ...], start: float, end: float) -> bool:
    return any(b > start and a < end for a, b in spans)


def _live_mask(db_values: np.ndarray) -> np.ndarray:
    return db_values > DIGITAL_SILENCE_DB + _LIVE_FLOOR_MARGIN_DB


def _power_mean_db(db_values: np.ndarray) -> float | None:
    if db_values.size == 0:
        return None
    live = _live_mask(db_values)
    if not np.any(live):
        return float(DIGITAL_SILENCE_DB)
    power = np.zeros(db_values.size, dtype=np.float64)
    power[live] = np.power(10.0, db_values[live] / 10.0)
    mean_p = float(np.mean(power))
    return (
        float(DIGITAL_SILENCE_DB) if mean_p <= DIGITAL_SILENCE_RMS**2 else 10.0 * math.log10(mean_p)
    )


def _shift_1d(arr: np.ndarray, shift: int, fill: bool | float) -> np.ndarray:
    if shift == 0 or arr.size == 0:
        return arr.copy()
    out = np.full_like(arr, fill)
    if 0 < shift < arr.size:
        out[shift:] = arr[:-shift]
    elif shift < 0 and -shift < arr.size:
        out[:shift] = arr[-shift:]
    return out


def _sliding_max_1d(values: np.ndarray, radius: int) -> np.ndarray:
    if values.size == 0 or radius <= 0:
        return values.copy()
    padded = np.pad(values, (radius, radius), constant_values=DIGITAL_SILENCE_DB)
    return np.lib.stride_tricks.sliding_window_view(padded, 2 * radius + 1).max(axis=1)


def _frame_mask_to_samples(
    frame_mask: np.ndarray, frame_len: int, total_samples: int
) -> np.ndarray:
    if frame_mask.size == 0 or total_samples <= 0:
        return np.zeros(max(0, total_samples), dtype=np.float64)
    expanded = np.repeat(frame_mask.astype(np.float64), frame_len)
    if expanded.size >= total_samples:
        return expanded[:total_samples]
    out = np.zeros(total_samples, dtype=np.float64)
    out[: expanded.size] = expanded
    return out


def _is_coherent_result(res: LocalBleedEchoResult) -> bool:
    if res.lag_ms is None or res.peak_ncc < COHERENT_NCC_MIN:
        return False
    return res.z_score >= COHERENT_Z_SCORE_MIN or (
        res.peak_ncc >= _STRONG_COHERENT_NCC_MIN
        and (res.peak_ncc - res.background_mean) >= _STRONG_COHERENT_EXCESS_MIN
    )


def _voice_threshold(profile: LevelProfile) -> float:
    return (
        profile.voice_floor_db
        if profile.has_contrast
        else DIGITAL_SILENCE_DB + _LIVE_FLOOR_MARGIN_DB
    )


def _effective_room_floor_db(
    victim_raw_db: np.ndarray, quiet_outside: np.ndarray, victim_profile: LevelProfile
) -> float | None:
    live_quiet = victim_raw_db[quiet_outside & _live_mask(victim_raw_db)]
    if live_quiet.size:
        return float(np.median(live_quiet))
    if math.isfinite(victim_profile.room_db) and (
        victim_profile.room_db > DIGITAL_SILENCE_DB + _LIVE_FLOOR_MARGIN_DB
    ):
        return float(victim_profile.room_db)
    if victim_profile.live and math.isfinite(victim_profile.voice_floor_db):
        return float(victim_profile.voice_floor_db - VOICE_FLOOR_OVER_ROOM_DB)
    live = victim_raw_db[_live_mask(victim_raw_db)]
    return float(np.percentile(live, 10.0)) if live.size else None


def _build_masks(
    victim_raw_db: np.ndarray,
    peer_raw_db: np.ndarray,
    victim_profile: LevelProfile,
    peer_profile: LevelProfile,
    lag_frames: int,
) -> _PairMasks:
    n = min(victim_raw_db.size, peer_raw_db.size)
    v_db, p_db = victim_raw_db[:n], peer_raw_db[:n]
    peer_active_shifted = _shift_1d(p_db > _voice_threshold(peer_profile), lag_frames, False)
    peer_db_shifted = _shift_1d(p_db, lag_frames, DIGITAL_SILENCE_DB)
    v_thresh = _voice_threshold(victim_profile)
    v_room_live = (
        victim_profile.room_db
        if math.isfinite(victim_profile.room_db)
        and victim_profile.room_db > DIGITAL_SILENCE_DB + _LIVE_FLOOR_MARGIN_DB
        else v_thresh - VOICE_FLOOR_OVER_ROOM_DB
    )
    peer_only = peer_active_shifted & (
        ((peer_db_shifted - v_db) >= PEER_DOMINANCE_MIN_DB)
        | (v_db <= v_room_live + RESIDUAL_ABOVE_FLOOR_MIN_DB)
    )
    owner_only = (~peer_active_shifted) & (v_db > v_thresh)
    quiet_outside = (~peer_active_shifted) & (~owner_only)
    return _PairMasks(
        peer_active_shifted,
        peer_only,
        owner_only,
        quiet_outside,
        _effective_room_floor_db(v_db, quiet_outside, victim_profile),
    )


def _pass1_bleed_candidate_mask(
    victim_raw_db: np.ndarray,
    peer_raw_db: np.ndarray,
    victim_profile: LevelProfile,
    peer_profile: LevelProfile,
    max_lag_frames: int,
) -> np.ndarray:
    """Exclude definite victim-only speech (loud victim with silent peer in ±max_lag)."""
    n = min(victim_raw_db.size, peer_raw_db.size)
    if n == 0:
        return np.zeros(0, dtype=bool)
    v_db, p_db = victim_raw_db[:n], peer_raw_db[:n]
    peer_near_max = _sliding_max_1d(p_db, max_lag_frames)
    victim_louder = (v_db > _voice_threshold(victim_profile)) & (
        v_db > peer_near_max + OWN_OVER_PEER_MARGIN_DB
    )
    cand = (peer_near_max > _voice_threshold(peer_profile)) & (~victim_louder)
    return cand if np.any(cand) else np.ones(n, dtype=bool)


def _measure_continuity(
    victim_raw_db: np.ndarray, victim_proc_db: np.ndarray, masks: _PairMasks
) -> _ContinuityMetrics:
    peer_only = masks.peer_only
    if not np.any(peer_only):
        return _ContinuityMetrics()
    raw_live = _live_mask(victim_raw_db[peer_only])
    proc_silent = ~_live_mask(victim_proc_db[peer_only])
    dropout_frac = float(np.mean(proc_silent & raw_live)) if np.any(raw_live) else 0.0
    dropout_detected = dropout_frac >= DROPOUT_FRAC_WARN
    quiet_proc = victim_proc_db[masks.quiet_outside & _live_mask(victim_proc_db)]
    ref_quiet = float(np.median(quiet_proc)) if quiet_proc.size else masks.room_floor_db
    if ref_quiet is None:
        score = clamp01(1.0 - min(1.0, dropout_frac / _DROPOUT_FULL_PENALTY_FRAC))
        return _ContinuityMetrics(0.0, 0.0, dropout_frac, score, False, dropout_detected)

    floor_clamp = ref_quiet - _STEP_CAP_DROP_DB
    proc_clamped = np.maximum(victim_proc_db, floor_clamp)
    step_drops: list[float] = []
    bg_parts: list[np.ndarray] = [np.maximum(quiet_proc, floor_clamp)] if quiet_proc.size else []
    for lo, hi in bool_runs(peer_only):
        run_vals = proc_clamped[lo:hi]
        inside_low = float(np.percentile(run_vals, 20.0))
        low_slice = run_vals[run_vals <= np.percentile(run_vals, 30.0) + 0.5]
        bg_parts.append(np.minimum(low_slice, ref_quiet))
        for e_lo, e_hi in (
            (max(0, lo - _BOUNDARY_CONTEXT_FRAMES), lo),
            (hi, min(victim_proc_db.size, hi + _BOUNDARY_CONTEXT_FRAMES)),
        ):
            if e_hi > e_lo:
                adj = victim_proc_db[e_lo:e_hi][
                    masks.quiet_outside[e_lo:e_hi] & _live_mask(victim_proc_db[e_lo:e_hi])
                ]
                adj_db = float(np.median(adj)) if adj.size else ref_quiet
                step_drops.append(max(0.0, adj_db - inside_low))
        step_drops.append(max(0.0, ref_quiet - inside_low))

    step_max = float(min(_STEP_CAP_DROP_DB, max(step_drops, default=0.0)))
    bg_all = np.concatenate(bg_parts) if bg_parts else np.empty(0, dtype=np.float64)
    floor_var = float(np.std(bg_all)) if bg_all.size > 1 else 0.0
    step_pen = min(1.0, max(0.0, step_max - _STEP_BASELINE_MARGIN_DB) / _STEP_FULL_PENALTY_DROP_DB)
    drop_pen = min(1.0, dropout_frac / _DROPOUT_FULL_PENALTY_FRAC)
    var_pen = min(1.0, max(0.0, floor_var - _VAR_BASELINE_MARGIN_DB) / _VAR_FULL_PENALTY_SPAN_DB)
    score = clamp01(1.0 - max(step_pen, drop_pen, 0.5 * var_pen))
    return _ContinuityMetrics(
        step_max, floor_var, dropout_frac, score, step_max >= PUMPING_STEP_WARN_DB, dropout_detected
    )


def _measure_preservation(
    victim_raw_db: np.ndarray, victim_proc_db: np.ndarray, owner_only: np.ndarray
) -> _PreservationMetrics:
    if not np.any(owner_only):
        return _PreservationMetrics()
    raw_db = _power_mean_db(victim_raw_db[owner_only])
    proc_db = _power_mean_db(victim_proc_db[owner_only])
    if raw_db is None or proc_db is None or raw_db <= DIGITAL_SILENCE_DB + _LIVE_FLOOR_MARGIN_DB:
        return _PreservationMetrics()
    rms_delta = proc_db - raw_db
    raw_lin = np.where(_live_mask(victim_raw_db), np.power(10.0, victim_raw_db / 20.0), 0.0)
    proc_lin = np.where(_live_mask(victim_proc_db), np.power(10.0, victim_proc_db / 20.0), 0.0)
    ratios = np.clip(proc_lin / np.maximum(raw_lin, DIGITAL_SILENCE_RMS), 0.0, 1.0)
    overall = float(np.mean(ratios[owner_only]))
    onset_mask = np.zeros_like(owner_only, dtype=bool)
    for lo, hi in bool_runs(owner_only):
        pad = min(_ONSET_TAIL_FRAMES, hi - lo)
        onset_mask[lo : lo + pad] = True
        onset_mask[hi - pad : hi] = True
    onset_ret = float(np.mean(ratios[onset_mask])) if np.any(onset_mask) else overall
    drop_pen = min(
        1.0,
        max(0.0, -rms_delta - _OWN_DELTA_TOLERANCE_DROP_DB) / _OWN_DELTA_FULL_PENALTY_DROP_DB,
    )
    score = clamp01(min(overall, 0.5 * (overall + onset_ret)) * (1.0 - 0.5 * drop_pen))
    return _PreservationMetrics(rms_delta, onset_ret, score)


def _attribute_window_causes(
    *,
    start: float,
    end: float,
    lag_ms: float | None,
    reduction_db: float,
    residual_above_floor_db: float,
    pair_peer_only_sec: float,
    ctx: BleedAttributionContext,
) -> tuple[str, ...]:
    causes: list[str] = []
    if (not ctx.transcript_gate_enabled and not ctx.off_speaker_mute_spans) or (
        ctx.bleed_handling == "off"
    ):
        causes.append(CAUSE_NOT_ENABLED_IN_PIPELINE)
    if lag_ms is not None:
        abs_lag = abs(lag_ms)
        if SHORT_ECHO_LIMIT_MS < abs_lag <= OFF_SPEAKER_MAX_LAG_MS:
            causes.append(CAUSE_ECHO_LAG_GT_40MS)
        elif abs_lag > OFF_SPEAKER_MAX_LAG_MS:
            causes.append(CAUSE_LAG_GT_300MS)
    if _overlaps(ctx.victim_unsuppressed_word_spans, start, end):
        causes.append(CAUSE_SHIELDED_BY_UNSUPPRESSED_WORD)
    if ctx.victim_has_transcript and _overlaps(ctx.victim_untranscribed_spans, start, end):
        causes.append(CAUSE_SHIELDED_BY_UNTRANSCRIBED_SPAN)
    if not ctx.victim_has_transcript or not ctx.peer_has_transcript:
        causes.append(CAUSE_MISSING_TRANSCRIPT)
    peer_sec = (
        ctx.total_peer_only_sec if ctx.total_peer_only_sec is not None else pair_peer_only_sec
    )
    if (
        ctx.transcript_gate_enabled
        and peer_sec < MIN_PEER_ONLY_ABSTAIN_SEC
        and reduction_db < ATTENUATE_MIN_REDUCTION_DROP_DB
    ):
        causes.append(CAUSE_PEER_ONLY_LT_20S_ABSTAIN)
    attenuate_active = ctx.bleed_handling == "attenuate" or (
        ctx.transcript_gate_enabled
        and ctx.bleed_handling == "auto"
        and not _overlaps(ctx.off_speaker_mute_spans, start, end)
    )
    if (
        attenuate_active
        and reduction_db >= ATTENUATE_MIN_REDUCTION_DROP_DB
        and residual_above_floor_db >= RESIDUAL_ABOVE_FLOOR_MIN_DB
    ):
        causes.append(CAUSE_ATTENUATE_20DB_RESIDUAL)
    if lag_ms is not None and abs(lag_ms) > ZERO_LAG_TOLERANCE_MS and ctx.off_speaker_mute_spans:
        causes.append(CAUSE_OFF_SPEAKER_ZERO_LAG_MISMATCH)
    if _overlaps(ctx.bleed_restore_spans, start, end):
        causes.append(CAUSE_CLOBBERED_BLEED_RESTORE)
    return tuple(dict.fromkeys(causes))


def _window_ncc(
    audio: _PairAudio, lo_frame: int, hi_frame: int, pair_lag_ms: float | None
) -> tuple[float | None, float, float]:
    frame_len = max(1, round(FRAME_SEC * audio.sample_rate))
    limit = min(audio.victim_raw.size, audio.victim_proc.size, audio.peer_raw.size)
    s_lo, s_hi = lo_frame * frame_len, min(limit, hi_frame * frame_len)
    pad_s = round(MAX_BLEED_LAG_SEC * audio.sample_rate)
    ext_lo, ext_hi = max(0, s_lo - pad_s), min(limit, s_hi + pad_s)
    local_mask = np.zeros(ext_hi - ext_lo, dtype=np.float64)
    local_mask[s_lo - ext_lo : s_hi - ext_lo] = 1.0
    v_r, v_p, p_r = (
        audio.victim_raw[ext_lo:ext_hi],
        audio.victim_proc[ext_lo:ext_hi],
        audio.peer_raw[ext_lo:ext_hi],
    )
    sr = audio.sample_rate
    if pair_lag_ms is not None:
        return (
            pair_lag_ms,
            ncc_at_lag(
                v_r, p_r, sr, pair_lag_ms, tolerance_ms=_NCC_LAG_TOLERANCE_MS, mask=local_mask
            ),
            ncc_at_lag(
                v_p, p_r, sr, pair_lag_ms, tolerance_ms=_NCC_LAG_TOLERANCE_MS, mask=local_mask
            ),
        )
    local_raw = measure_local_bleed_echo(
        v_r, p_r, sr, max_lag_sec=MAX_BLEED_LAG_SEC, mask=local_mask
    )
    win_lag = local_raw.lag_ms if _is_coherent_result(local_raw) else None
    win_after = (
        ncc_at_lag(v_p, p_r, sr, win_lag, tolerance_ms=_NCC_LAG_TOLERANCE_MS, mask=local_mask)
        if win_lag is not None
        else 0.0
    )
    return win_lag, local_raw.peak_ncc, win_after


def _find_residual_windows(
    audio: _PairAudio,
    masks: _PairMasks,
    *,
    pair_lag_ms: float | None,
    pair_coherent_before: bool,
    ctx: BleedAttributionContext,
) -> tuple[ResidualBleedWindow, ...]:
    if masks.room_floor_db is None or not np.any(masks.peer_only):
        return ()
    hot = masks.peer_only & (
        audio.victim_proc_db >= masks.room_floor_db + RESIDUAL_ABOVE_FLOOR_MIN_DB
    )
    bridged = (
        bridge_short_dips(hot, max(0, round(WINDOW_MERGE_GAP_SEC / FRAME_SEC)))
        if np.any(hot)
        else hot
    )
    min_frames = max(1, round(MIN_WINDOW_SEC / FRAME_SEC))
    peer_only_sec = float(np.count_nonzero(masks.peer_only)) * FRAME_SEC
    found: list[ResidualBleedWindow] = []
    for lo, hi in bool_runs(bridged):
        sub_mask = masks.peer_only[lo:hi]
        if hi - lo < min_frames or not np.any(sub_mask):
            continue
        before_db = _power_mean_db(audio.victim_raw_db[lo:hi][sub_mask])
        after_db = _power_mean_db(audio.victim_proc_db[lo:hi][sub_mask])
        if before_db is None or after_db is None:
            continue
        residual_above = after_db - masks.room_floor_db
        if residual_above < RESIDUAL_ABOVE_FLOOR_MIN_DB:
            continue
        reduction = before_db - after_db
        win_lag, ncc_b, ncc_a = _window_ncc(audio, lo, hi, pair_lag_ms)
        if not (
            ncc_a >= COHERENT_NCC_MIN
            or (pair_coherent_before and ncc_b >= COHERENT_NCC_MIN and reduction < 10.0)
        ):
            continue
        t_start, t_end = audio.window_start + lo * FRAME_SEC, audio.window_start + hi * FRAME_SEC
        causes = _attribute_window_causes(
            start=t_start,
            end=t_end,
            lag_ms=win_lag,
            reduction_db=reduction,
            residual_above_floor_db=residual_above,
            pair_peer_only_sec=peer_only_sec,
            ctx=ctx,
        )
        found.append(
            ResidualBleedWindow(
                t_start,
                t_end,
                before_db,
                after_db,
                reduction,
                residual_above,
                win_lag,
                ncc_b,
                ncc_a,
                causes,
            )
        )
    found.sort(key=lambda w: (-w.residual_above_floor_db, -w.ncc_after, w.start))
    return tuple(found)


def _measure_pair_ncc(
    v_raw: np.ndarray,
    v_proc: np.ndarray,
    p_raw: np.ndarray,
    *,
    sample_rate: int,
    ncc_mask: np.ndarray,
    pass1: LocalBleedEchoResult,
) -> tuple[float | None, float, float, bool]:
    raw_echo = measure_local_bleed_echo(
        v_raw, p_raw, sample_rate, max_lag_sec=MAX_BLEED_LAG_SEC, mask=ncc_mask
    )
    coherent, pass1_ok = _is_coherent_result(raw_echo), _is_coherent_result(pass1)
    lag_ms = raw_echo.lag_ms if coherent else (pass1.lag_ms if pass1_ok else None)
    ncc_before = (
        raw_echo.peak_ncc
        if coherent
        else max(raw_echo.peak_ncc, pass1.peak_ncc if pass1_ok else 0.0)
    )
    if lag_ms is not None:
        ncc_after = ncc_at_lag(
            v_proc, p_raw, sample_rate, lag_ms, tolerance_ms=_NCC_LAG_TOLERANCE_MS, mask=ncc_mask
        )
    else:
        proc_echo = measure_local_bleed_echo(
            v_proc, p_raw, sample_rate, max_lag_sec=MAX_BLEED_LAG_SEC, mask=ncc_mask
        )
        ncc_after = proc_echo.peak_ncc if _is_coherent_result(proc_echo) else 0.0
    return lag_ms, ncc_before, ncc_after, (coherent or pass1_ok)


def diagnose_bleed_pair(
    victim_raw: np.ndarray,
    victim_processed: np.ndarray,
    peer_raw: np.ndarray,
    *,
    sample_rate: int = DIAGNOSE_SAMPLE_RATE,
    victim_track_id: str = "victim",
    peer_track_id: str = "peer",
    window_start: float = 0.0,
    victim_profile: LevelProfile | None = None,
    peer_profile: LevelProfile | None = None,
    attribution: BleedAttributionContext | None = None,
) -> BleedPairDiagnosis:
    """Compute acoustic before-vs-after bleed metrics and root-cause attribution for one pair."""
    n = min(victim_raw.size, victim_processed.size, peer_raw.size)
    window_end = window_start + (n / sample_rate if sample_rate > 0 else 0.0)
    ctx = attribution or BleedAttributionContext()
    if sample_rate <= 0 or n < max(16, round(FRAME_SEC * sample_rate)):
        return BleedPairDiagnosis(victim_track_id, peer_track_id, window_start, window_end)

    v_raw = np.asarray(victim_raw[:n], dtype=np.float32)
    v_proc = np.asarray(victim_processed[:n], dtype=np.float32)
    p_raw = np.asarray(peer_raw[:n], dtype=np.float32)
    v_prof = victim_profile if victim_profile is not None else track_profile(v_raw, sample_rate)
    p_prof = peer_profile if peer_profile is not None else track_profile(p_raw, sample_rate)

    frame_len = max(1, round(FRAME_SEC * sample_rate))
    v_raw_db = frame_rms_db(v_raw, frame_len, frame_len, floor_db=DIGITAL_SILENCE_DB)
    v_proc_db = frame_rms_db(v_proc, frame_len, frame_len, floor_db=DIGITAL_SILENCE_DB)
    p_raw_db = frame_rms_db(p_raw, frame_len, frame_len, floor_db=DIGITAL_SILENCE_DB)

    cand_frames = _pass1_bleed_candidate_mask(
        v_raw_db, p_raw_db, v_prof, p_prof, max(1, round(MAX_BLEED_LAG_SEC / FRAME_SEC))
    )
    cand_samples = _frame_mask_to_samples(cand_frames, frame_len, n)
    pass1 = measure_local_bleed_echo(
        v_raw, p_raw, sample_rate, max_lag_sec=MAX_BLEED_LAG_SEC, mask=cand_samples
    )
    lag_frames = (
        round((pass1.lag_ms / 1000.0) / FRAME_SEC)
        if _is_coherent_result(pass1) and pass1.lag_ms is not None
        else 0
    )
    masks = _build_masks(v_raw_db, p_raw_db, v_prof, p_prof, lag_frames)
    ncc_mask = (
        _frame_mask_to_samples(masks.peer_only, frame_len, n)
        if np.any(masks.peer_only)
        else cand_samples
    )
    lag_ms, ncc_before, ncc_after, coherent_before = _measure_pair_ncc(
        v_raw, v_proc, p_raw, sample_rate=sample_rate, ncc_mask=ncc_mask, pass1=pass1
    )

    peer_only_sec = float(np.count_nonzero(masks.peer_only)) * FRAME_SEC
    bleed_before_db = _power_mean_db(v_raw_db[masks.peer_only]) if np.any(masks.peer_only) else None
    bleed_after_db = _power_mean_db(v_proc_db[masks.peer_only]) if np.any(masks.peer_only) else None
    reduction_db = (
        0.0
        if bleed_before_db is None
        or bleed_after_db is None
        or bleed_before_db <= DIGITAL_SILENCE_DB + _LIVE_FLOOR_MARGIN_DB
        else bleed_before_db - bleed_after_db
    )
    residual_above = (
        bleed_after_db - masks.room_floor_db
        if bleed_after_db is not None and masks.room_floor_db is not None
        else None
    )
    cont = _measure_continuity(v_raw_db, v_proc_db, masks)
    pres = _measure_preservation(v_raw_db, v_proc_db, masks.owner_only)
    audio = _PairAudio(v_raw, v_proc, p_raw, v_raw_db, v_proc_db, sample_rate, window_start)
    windows = _find_residual_windows(
        audio, masks, pair_lag_ms=lag_ms, pair_coherent_before=coherent_before, ctx=ctx
    )
    has_residual = bool(windows) or (
        ncc_after >= COHERENT_NCC_MIN
        and residual_above is not None
        and residual_above >= RESIDUAL_ABOVE_FLOOR_MIN_DB
    )
    regime: BleedRegime = (
        "clean"
        if not has_residual or lag_ms is None
        else ("comb_filter_risk" if abs(lag_ms) <= COMB_FILTER_MAX_LAG_MS else "echo_risk")
    )
    return BleedPairDiagnosis(
        victim_track_id=victim_track_id,
        peer_track_id=peer_track_id,
        window_start=window_start,
        window_end=window_end,
        peer_only_sec=peer_only_sec,
        bleed_before_db=bleed_before_db,
        bleed_after_db=bleed_after_db,
        reduction_db=reduction_db,
        room_floor_db=masks.room_floor_db,
        residual_above_floor_db=residual_above,
        lag_ms=lag_ms,
        ncc_before=ncc_before,
        ncc_after=ncc_after,
        regime=regime,
        floor_step_max_db=cont.floor_step_max_db,
        floor_variance_db=cont.floor_variance_db,
        dropout_fraction=cont.dropout_fraction,
        room_floor_continuity_score=cont.room_floor_continuity_score,
        pumping_detected=cont.pumping_detected,
        dropout_detected=cont.dropout_detected,
        own_speech_rms_delta_db=pres.own_speech_rms_delta_db,
        own_speech_onset_retention=pres.own_speech_onset_retention,
        own_speech_preservation_score=pres.own_speech_preservation_score,
        residual_windows=windows,
        causes=tuple(dict.fromkeys(c for w in windows for c in w.causes)),
    )
