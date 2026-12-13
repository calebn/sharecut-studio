"""Candidate B: Lag-compensated cross-track downward expander (#5631).

Designed for remote/Zoom or speakerphone multitrack pairs with acoustic/network lag
(30-500 ms) or codec-scrambled phase where zero-lag Dugan automixing and linear phase
subtraction cannot fully cancel delayed bleed.

Uses ±500 ms waveform + envelope lag discovery, per-pair measured bleed transfer ratio,
reverb-tail envelope hold (preventing Zoom-gated peer silences from popping open on
room tails), optional pre-stage sidechain detection, and room-floor-clamped soft-knee
expansion — completely transcript-free and J1 (-12/-24 dB) gain-invariant.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field

import numpy as np

from podcast_mcp.engines.debleed_doubletalk import (
    DoubleTalkConfig,
    double_talk_runs,
    protection_floor_gain,
    retention_evidence,
)
from podcast_mcp.engines.debleed_envelope import (
    DEBLEED_MAX_LAG_SEC,
    DEFAULT_HOP_SEC,
    DEFAULT_WIN_SEC,
    PairBleedCoupling,
    apply_windowed_blocks,
    envelope_to_db,
    interpolate_frame_gains,
    normalized_frame_envelope,
    resolve_pair_couplings,
    resolve_profiles,
    shift_frames,
    smooth_attack_release,
    smooth_gain_envelope,
)
from podcast_mcp.engines.debleed_similarity import (
    PairDirectionAssessment,
    SimilarityOptions,
    compute_pair_similarity,
    resample_frame_curve,
    resolve_pair_directions,
)
from podcast_mcp.engines.level_profile import LevelProfile
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, db_to_amplitude

_NUM_GUARD = 1e-12
_MIN_RATIO_FRAMES = 8
_LIVE_FLOOR_FALLBACK_UNDER_REF_DB = 42.0
_SIGMOID_CLIP = 20.0


@dataclass(frozen=True)
class LagExpanderConfig:
    """Configuration for lag-compensated cross-track downward expansion."""

    attack_ms: float = 10.0
    release_ms: float = 180.0
    open_lookahead_ms: float = 18.0
    peer_hold_ms: float = 120.0
    own_hold_ms: float = 90.0
    max_attenuation_db: float = 34.0
    own_protect_margin_db: float = 5.5
    soft_knee_db: float = 5.0
    peer_activity_knee_db: float = 5.0
    preserve_room_floor: bool = True
    block_sec: float = 24.0
    max_lag_sec: float = DEBLEED_MAX_LAG_SEC
    require_coherent_coupling: bool = True
    use_similarity_own_protect: bool = True
    sim_agc_boost_db: float = 8.0
    two_timescale_agc: bool = False
    overlap_power_protect: bool = False
    broadband_mod_cue: bool = False
    log_envelope_coupling: bool = False
    adaptive_local_ratio: bool = False
    double_talk: DoubleTalkConfig = field(default_factory=DoubleTalkConfig)
    hop_sec: float = DEFAULT_HOP_SEC
    win_sec: float = DEFAULT_WIN_SEC


@dataclass(frozen=True)
class LagExpanderResult:
    """Output tracks, discovered pairwise couplings, and per-frame gain curves."""

    tracks: dict[str, np.ndarray]
    couplings: dict[tuple[str, str], PairBleedCoupling]
    gain_curves_db: dict[str, np.ndarray]
    hop_sec: float


def _peer_activity_weight(
    peer_db: np.ndarray, peer_profile: LevelProfile, *, knee_db: float
) -> np.ndarray:
    """Smooth [0, 1] activity weight based on peer level relative to its own voice floor."""
    if not peer_profile.live or not math.isfinite(peer_profile.voice_floor_db):
        return np.zeros_like(peer_db, dtype=np.float64)
    floor_offset_db = peer_profile.voice_floor_db - peer_profile.live_reference_db
    span = max(knee_db, 1.0)
    z = np.clip((peer_db - floor_offset_db) / span, -20.0, 20.0)
    return 1.0 / (1.0 + np.exp(-2.0 * z))


def _causal_hold_max(values: np.ndarray, hold_frames: int) -> np.ndarray:
    """Forward-hold maximum over ``hold_frames`` so gated peer pauses hold through reverb tails."""
    if hold_frames <= 0 or values.size == 0:
        return values.copy()
    padded = np.pad(values, (hold_frames, 0), mode="edge")
    return np.lib.stride_tricks.sliding_window_view(padded, hold_frames + 1).max(axis=1)


def _estimate_bleed_ratio_offset_db(
    v_det_db: np.ndarray,
    p_shifted_db: np.ndarray,
    peer_profile: LevelProfile,
) -> float | None:
    """Estimate normalized bleed-to-peer transfer gain (dB) on peer-dominant frames."""
    if not peer_profile.live or not math.isfinite(peer_profile.voice_floor_db):
        return None
    floor_offset_db = peer_profile.voice_floor_db - peer_profile.live_reference_db
    peer_active = (p_shifted_db >= floor_offset_db + 3.0) & (
        v_det_db > float(DIGITAL_SILENCE_DB) + 1.0
    )
    if int(np.count_nonzero(peer_active)) < _MIN_RATIO_FRAMES:
        return None
    peer_dom = peer_active & (p_shifted_db >= v_det_db + 1.5)
    if int(np.count_nonzero(peer_dom)) >= _MIN_RATIO_FRAMES:
        # Median over peer-dominant frames tracks Zoom AGC + room reflections cleanly.
        ratio_offset_db = float(np.percentile(v_det_db[peer_dom] - p_shifted_db[peer_dom], 50.0))
    else:
        ratio_offset_db = float(
            np.percentile(v_det_db[peer_active] - p_shifted_db[peer_active], 35.0)
        )
    return min(ratio_offset_db, 1.0)


def _estimate_local_bleed_ratio_curve_db(
    v_apply_db: np.ndarray,
    p_shifted_db: np.ndarray,
    peer_profile: LevelProfile,
    global_ratio_db: float,
    hop_sec: float,
    *,
    sim_prob: np.ndarray | None = None,
    own_prob: np.ndarray | None = None,
) -> np.ndarray:
    """Estimate smooth local bleed-to-peer ratio ``R(t)`` (dB) for tracking Zoom AGC surges."""
    n = v_apply_db.size
    baseline = np.full(n, global_ratio_db, dtype=np.float64)
    if n == 0 or not peer_profile.live or not math.isfinite(peer_profile.voice_floor_db):
        return baseline
    floor_offset_db = peer_profile.voice_floor_db - peer_profile.live_reference_db
    peer_active = (p_shifted_db >= floor_offset_db + 3.0) & (
        v_apply_db > float(DIGITAL_SILENCE_DB) + 1.0
    )
    if sim_prob is not None:
        conf = peer_active & (sim_prob >= 0.45)
        if own_prob is not None:
            conf = conf & (own_prob < 0.35)
    else:
        conf = peer_active & (p_shifted_db >= v_apply_db + 1.5)
    if int(np.count_nonzero(conf)) < _MIN_RATIO_FRAMES:
        return baseline

    inst = np.clip(
        v_apply_db - p_shifted_db, global_ratio_db - 10.0, min(1.0, global_ratio_db + 16.0)
    )
    win = max(5, round(0.24 / max(hop_sec, _NUM_GUARD)))
    weights = conf.astype(np.float64)
    weighted = np.where(conf, inst, 0.0)
    csum_w = np.cumsum(np.r_[0.0, weights])
    csum_v = np.cumsum(np.r_[0.0, weighted])
    idx = np.arange(n)
    lo = np.maximum(idx - win // 2, 0)
    hi = np.minimum(idx + win - win // 2, n)
    w_sum = csum_w[hi] - csum_w[lo]
    local_r = np.where(
        w_sum >= 2.0, (csum_v[hi] - csum_v[lo]) / np.maximum(w_sum, _NUM_GUARD), global_ratio_db
    )
    # Keep at least global ratio when local confident ratio tracks surges upward.
    return np.where(w_sum >= 2.0, np.maximum(local_r, global_ratio_db - 3.0), global_ratio_db)


def _target_room_offset_db(victim_profile: LevelProfile, v_det_db: np.ndarray) -> float:
    """Gain-invariant room-floor target offset under ``victim_profile.live_reference_db``."""
    if victim_profile.room_db > float(DIGITAL_SILENCE_DB) + 1.0:
        return victim_profile.room_db - victim_profile.live_reference_db
    # Gated tracks (e.g. Zoom noise gate) already drop to digital silence between words;
    # clamp to at least -42 dB under live_reference_db so bleed-only short clips aren't floored high.
    live = v_det_db[v_det_db > float(DIGITAL_SILENCE_DB) + 1.0]
    if live.size == 0:
        return -_LIVE_FLOOR_FALLBACK_UNDER_REF_DB
    return min(float(np.percentile(live, 5.0)), -_LIVE_FLOOR_FALLBACK_UNDER_REF_DB)


def _pair_attenuation_db(
    v_det_db: np.ndarray,
    v_apply_db: np.ndarray,
    p_shifted_db: np.ndarray,
    victim_profile: LevelProfile,
    peer_profile: LevelProfile,
    cfg: LagExpanderConfig,
    *,
    sim_prob: np.ndarray | None = None,
    own_prob: np.ndarray | None = None,
    direction: PairDirectionAssessment | None = None,
) -> np.ndarray:
    """Compute smooth non-negative attenuation (dB) driven by lag-aligned peer bleed."""
    bleed_ratio_db = _estimate_bleed_ratio_offset_db(v_apply_db, p_shifted_db, peer_profile)
    if bleed_ratio_db is None:
        return np.zeros_like(v_det_db, dtype=np.float64)

    ratio_curve_db: float | np.ndarray = bleed_ratio_db
    if cfg.adaptive_local_ratio:
        ratio_curve_db = _estimate_local_bleed_ratio_curve_db(
            v_apply_db,
            p_shifted_db,
            peer_profile,
            bleed_ratio_db,
            cfg.hop_sec,
            sim_prob=sim_prob,
            own_prob=own_prob,
        )

    hold_frames = max(0, round((cfg.peer_hold_ms / 1000.0) / max(cfg.hop_sec, _NUM_GUARD)))
    own_hold_frames = max(0, round((cfg.own_hold_ms / 1000.0) / max(cfg.hop_sec, _NUM_GUARD)))
    p_held_db = _causal_hold_max(p_shifted_db, hold_frames)
    v_apply_held_db = _causal_hold_max(v_apply_db, own_hold_frames)
    peer_weight = _peer_activity_weight(p_held_db, peer_profile, knee_db=cfg.peer_activity_knee_db)

    predicted_bleed_db = p_held_db + ratio_curve_db
    bleed_ceiling_db = predicted_bleed_db + cfg.own_protect_margin_db
    knee = max(cfg.soft_knee_db, 1.0)
    excess_margin = (v_apply_held_db - bleed_ceiling_db) / (0.5 * knee)
    z_excess = np.clip(excess_margin, -_SIGMOID_CLIP, _SIGMOID_CLIP)
    bleed_only_prob = 1.0 / (1.0 + np.exp(2.0 * z_excess))
    dom_margin = (v_apply_held_db - (p_held_db - 2.0)) / 2.0
    z_dom = np.clip(dom_margin, -_SIGMOID_CLIP, _SIGMOID_CLIP)
    not_own_loud = 1.0 / (1.0 + np.exp(2.0 * z_dom))
    gate_prob = peer_weight * bleed_only_prob * not_own_loud

    if sim_prob is not None and direction is not None and direction.allow_bleed:
        if direction.allow_high_level_copy:
            sim_gate = peer_weight * sim_prob
        else:
            boost_db = cfg.sim_agc_boost_db + (6.0 if cfg.adaptive_local_ratio else 0.0)
            agc_ceiling = bleed_ceiling_db + boost_db
            agc_margin = (v_apply_held_db - agc_ceiling) / (0.5 * knee)
            agc_ok = 1.0 / (1.0 + np.exp(2.0 * np.clip(agc_margin, -_SIGMOID_CLIP, _SIGMOID_CLIP)))
            sim_gate = peer_weight * sim_prob * agc_ok
        gate_prob = np.maximum(gate_prob, sim_gate)

    if cfg.preserve_room_floor:
        room_offset_db = _target_room_offset_db(victim_profile, v_det_db)
        headroom_over_room_db = np.maximum(v_apply_db - room_offset_db, 0.0)
        desired_drop_db = np.minimum(headroom_over_room_db, abs(cfg.max_attenuation_db))
    else:
        desired_drop_db = np.full_like(v_apply_db, abs(cfg.max_attenuation_db), dtype=np.float64)
    return gate_prob * desired_drop_db


def _pair_own_evidence(
    v_det_db: np.ndarray,
    v_apply_db: np.ndarray,
    p_shifted_db: np.ndarray,
    victim_profile: LevelProfile,
    peer_profile: LevelProfile,
    cfg: LagExpanderConfig,
    own_prob: np.ndarray | None,
    *,
    use_retention: bool,
    sim_prob: np.ndarray | None = None,
    uncorr_ratio: np.ndarray | None = None,
) -> np.ndarray:
    """Per-frame evidence that the victim talks over this peer (see ``debleed_doubletalk``)."""
    evidence = np.zeros_like(v_det_db, dtype=np.float64) if own_prob is None else own_prob.copy()
    if use_retention:
        # Stage 1 leaves room tone and faint bleed tails alone, so only frames where the
        # victim stands well clear of its room floor while the peer talks can vote.
        room_offset_db = _target_room_offset_db(victim_profile, v_det_db)
        voiced = v_det_db >= room_offset_db + cfg.double_talk.min_over_room_db
        if cfg.overlap_power_protect:
            # Frames Stage 1 already pulled near room tone are bleed troughs, not victim words.
            voiced = voiced & (v_apply_db >= room_offset_db + cfg.double_talk.min_over_room_db)
        peer_on = _peer_activity_weight(
            p_shifted_db, peer_profile, knee_db=cfg.peer_activity_knee_db
        )
        ret = retention_evidence(v_det_db, v_apply_db, voiced & (peer_on > 0.5), cfg.double_talk)
        if (
            cfg.overlap_power_protect
            and sim_prob is not None
            and own_prob is not None
            and uncorr_ratio is not None
        ):
            # When sub-band similarity confirms peer bleed or uncorrelated spectral excess is low,
            # modest Stage-1 attenuation reflects nonlinear/reverb residual rather than own speech.
            bleed_gate = np.maximum(
                np.clip((sim_prob - 0.35) / 0.25, 0.0, 1.0),
                np.clip((0.18 - uncorr_ratio) / 0.08, 0.0, 1.0),
            ) * np.clip((0.35 - own_prob) / 0.15, 0.0, 1.0)
            ret = ret * (1.0 - bleed_gate)
        evidence = np.maximum(evidence, ret)
    return evidence


def _build_env_db_map(
    tracks: Mapping[str, np.ndarray],
    track_ids: list[str],
    total_samples: int,
    sample_rate: int,
    prof_map: Mapping[str, LevelProfile],
    cfg: LagExpanderConfig,
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray], int]:
    """Smoothed and raw normalized frame envelopes (dB) per track."""
    env_db: dict[str, np.ndarray] = {}
    raw_db: dict[str, np.ndarray] = {}
    hop_samples = max(1, round(sample_rate * cfg.hop_sec))
    for tid in track_ids:
        raw_env, hop_samples = normalized_frame_envelope(
            tracks[tid][:total_samples],
            sample_rate,
            prof_map[tid],
            hop_sec=cfg.hop_sec,
            win_sec=cfg.win_sec,
        )
        sm_env = smooth_attack_release(
            raw_env,
            cfg.hop_sec,
            attack_ms=min(cfg.attack_ms, 8.0),
            release_ms=min(cfg.release_ms, 90.0),
        )
        env_db[tid] = envelope_to_db(sm_env)
        raw_db[tid] = envelope_to_db(raw_env)
    return env_db, raw_db, hop_samples


def _victim_gain_curve(
    combined_att_db: np.ndarray, own_evidence: np.ndarray, cfg: LagExpanderConfig
) -> np.ndarray:
    """Smoothed linear gain for one victim, floored during double-talk runs (#5695)."""
    min_gain = db_to_amplitude(-abs(cfg.max_attenuation_db))
    target_gain = np.clip(np.power(10.0, -combined_att_db / 20.0), min_gain, 1.0)
    smoothed_gain = smooth_gain_envelope(
        target_gain,
        cfg.hop_sec,
        attack_ms=cfg.attack_ms,
        release_ms=cfg.release_ms,
        open_lookahead_ms=cfg.open_lookahead_ms,
    )
    if cfg.double_talk.enabled and np.any(own_evidence > 0.0):
        runs = double_talk_runs(own_evidence, cfg.hop_sec, cfg.double_talk)
        smoothed_gain = np.maximum(
            smoothed_gain, protection_floor_gain(runs, cfg.hop_sec, cfg.double_talk)
        )
    return smoothed_gain


@dataclass(frozen=True)
class _ExpanderBlockContext:
    track_ids: list[str]
    tracks: Mapping[str, np.ndarray]
    detect_src: Mapping[str, np.ndarray]
    det_env_db: Mapping[str, np.ndarray]
    apply_env_db: Mapping[str, np.ndarray]
    det_raw_db: Mapping[str, np.ndarray]
    apply_raw_db: Mapping[str, np.ndarray]
    prof_map: Mapping[str, LevelProfile]
    resolved_couplings: Mapping[tuple[str, str], PairBleedCoupling]
    pair_directions: Mapping[tuple[str, str], PairDirectionAssessment] | None
    retention_pairs: Collection[tuple[str, str]] | None
    n_frames: int
    total_samples: int
    sample_rate: int
    cfg: LagExpanderConfig


def _combine_victim_peer_curves(
    victim_id: str, ctx: _ExpanderBlockContext
) -> tuple[np.ndarray, np.ndarray]:
    """Accumulate attenuation and double-talk own-speech evidence across all peers."""
    cfg = ctx.cfg
    n_frames = ctx.n_frames
    v_det = ctx.det_env_db[victim_id][:n_frames]
    v_apply = ctx.apply_env_db[victim_id][:n_frames]
    combined_att_db = np.zeros(n_frames, dtype=np.float64)
    own_evidence = np.zeros(n_frames, dtype=np.float64)
    for peer_id in ctx.track_ids:
        if peer_id == victim_id or not ctx.prof_map[peer_id].live:
            continue
        coupling = ctx.resolved_couplings[(victim_id, peer_id)]
        if cfg.require_coherent_coupling and not coupling.coherent:
            continue
        lag_ms = coupling.lag_ms if coupling.lag_ms is not None else 0.0
        sim_prob: np.ndarray | None = None
        own_prob: np.ndarray | None = None
        uncorr_ratio: np.ndarray | None = None
        direction: PairDirectionAssessment | None = None
        if cfg.use_similarity_own_protect:
            sim = compute_pair_similarity(
                ctx.detect_src[victim_id][: ctx.total_samples],
                ctx.detect_src[peer_id][: ctx.total_samples],
                ctx.sample_rate,
                ctx.prof_map[victim_id],
                ctx.prof_map[peer_id],
                lag_ms=lag_ms,
                hop_sec=cfg.hop_sec,
                win_sec=cfg.win_sec,
                options=SimilarityOptions(
                    two_timescale_agc=cfg.two_timescale_agc,
                    overlap_power_protect=cfg.overlap_power_protect,
                    broadband_mod_cue=cfg.broadband_mod_cue,
                ),
            )
            direction = (
                ctx.pair_directions[(victim_id, peer_id)]
                if ctx.pair_directions is not None and (victim_id, peer_id) in ctx.pair_directions
                else sim.direction
            )
            if not direction.allow_bleed:
                continue
            sim_prob = resample_frame_curve(sim.sim_bleed_prob, n_frames)
            own_prob = resample_frame_curve(sim.own_speech_prob, n_frames)
            uncorr_ratio = resample_frame_curve(sim.uncorr_ratio, n_frames)
        lag_frames = round((lag_ms / 1000.0) / cfg.hop_sec)
        p_raw = ctx.det_env_db[peer_id][:n_frames]
        edge_fill = float(p_raw[-1]) if lag_frames < 0 else float(p_raw[0])
        p_shifted_db = shift_frames(p_raw, lag_frames, fill=edge_fill)
        pair_att_db = _pair_attenuation_db(
            v_det,
            v_apply,
            p_shifted_db,
            ctx.prof_map[victim_id],
            ctx.prof_map[peer_id],
            cfg,
            sim_prob=sim_prob,
            own_prob=own_prob,
            direction=direction,
        )
        combined_att_db = np.maximum(combined_att_db, pair_att_db)
        if cfg.double_talk.enabled:
            own_evidence = np.maximum(
                own_evidence,
                _pair_own_evidence(
                    ctx.det_raw_db[victim_id][:n_frames],
                    ctx.apply_raw_db[victim_id][:n_frames],
                    p_shifted_db,
                    ctx.prof_map[victim_id],
                    ctx.prof_map[peer_id],
                    cfg,
                    own_prob,
                    use_retention=ctx.detect_src is not ctx.tracks
                    and (
                        ctx.retention_pairs is None or (victim_id, peer_id) in ctx.retention_pairs
                    ),
                    sim_prob=sim_prob,
                    uncorr_ratio=uncorr_ratio,
                ),
            )
    return combined_att_db, own_evidence


def _apply_expander_block(
    tracks: Mapping[str, np.ndarray],
    detect_src: Mapping[str, np.ndarray],
    sample_rate: int,
    prof_map: Mapping[str, LevelProfile],
    cfg: LagExpanderConfig,
    *,
    pair_lags_ms: Mapping[tuple[str, str], float] | None = None,
    couplings: Mapping[tuple[str, str], PairBleedCoupling] | None = None,
    pair_directions: Mapping[tuple[str, str], PairDirectionAssessment] | None = None,
    retention_pairs: Collection[tuple[str, str]] | None = None,
) -> LagExpanderResult:
    """Run one single-pass lag-compensated expander block using global ``LevelProfile``s."""
    track_ids = list(tracks.keys())
    total_samples = min(np.asarray(tracks[tid]).size for tid in track_ids)
    det_env_db, det_raw_db, hop_samples = _build_env_db_map(
        detect_src, track_ids, total_samples, sample_rate, prof_map, cfg
    )
    apply_env_db, apply_raw_db = (
        (det_env_db, det_raw_db)
        if detect_src is tracks
        else _build_env_db_map(tracks, track_ids, total_samples, sample_rate, prof_map, cfg)[:2]
    )
    n_frames = min(det_env_db[tid].size for tid in track_ids)
    resolved_couplings = resolve_pair_couplings(
        detect_src,
        sample_rate,
        prof_map,
        total_samples,
        pair_lags_ms=pair_lags_ms,
        couplings=couplings,
        max_lag_sec=cfg.max_lag_sec,
        log_envelope=cfg.log_envelope_coupling,
    )
    ctx = _ExpanderBlockContext(
        track_ids=track_ids,
        tracks=tracks,
        detect_src=detect_src,
        det_env_db=det_env_db,
        apply_env_db=apply_env_db,
        det_raw_db=det_raw_db,
        apply_raw_db=apply_raw_db,
        prof_map=prof_map,
        resolved_couplings=resolved_couplings,
        pair_directions=pair_directions,
        retention_pairs=retention_pairs,
        n_frames=n_frames,
        total_samples=total_samples,
        sample_rate=sample_rate,
        cfg=cfg,
    )
    out_tracks: dict[str, np.ndarray] = {}
    gain_curves_db: dict[str, np.ndarray] = {}
    for victim_id in track_ids:
        arr = np.asarray(tracks[victim_id][:total_samples], dtype=np.float32)
        if not prof_map[victim_id].live:
            out_tracks[victim_id] = arr.copy()
            gain_curves_db[victim_id] = np.zeros(n_frames, dtype=np.float64)
            continue
        combined_att_db, own_evidence = _combine_victim_peer_curves(victim_id, ctx)
        smoothed_gain = _victim_gain_curve(combined_att_db, own_evidence, cfg)
        sample_gain = interpolate_frame_gains(smoothed_gain, hop_samples, total_samples)
        out_tracks[victim_id] = (arr.astype(np.float64) * sample_gain).astype(np.float32)
        gain_curves_db[victim_id] = 20.0 * np.log10(np.maximum(smoothed_gain, _NUM_GUARD))
    return LagExpanderResult(
        tracks=out_tracks,
        couplings=resolved_couplings,
        gain_curves_db=gain_curves_db,
        hop_sec=cfg.hop_sec,
    )


def apply_lag_compensated_expander(
    tracks: Mapping[str, np.ndarray],
    sample_rate: int,
    *,
    sidechain_tracks: Mapping[str, np.ndarray] | None = None,
    profiles: Mapping[str, LevelProfile] | None = None,
    pair_lags_ms: Mapping[tuple[str, str], float] | None = None,
    couplings: Mapping[tuple[str, str], PairBleedCoupling] | None = None,
    pair_directions: Mapping[tuple[str, str], PairDirectionAssessment] | None = None,
    config: LagExpanderConfig | None = None,
    retention_pairs: Collection[tuple[str, str]] | None = None,
) -> LagExpanderResult:
    """Apply lag-compensated cross-track downward expansion across dialogue ``tracks``.

    ``retention_pairs`` names the ``(victim, peer)`` pairs Stage 1 actually cut; only those
    may use Stage 1 retention as double-talk evidence. ``None`` allows every pair.
    """
    cfg = config or LagExpanderConfig()
    track_ids = list(tracks.keys())
    if len(track_ids) < 2 or sample_rate <= 0:
        return LagExpanderResult(
            tracks={tid: np.asarray(arr, dtype=np.float32).copy() for tid, arr in tracks.items()},
            couplings={},
            gain_curves_db={tid: np.zeros(1, dtype=np.float64) for tid in track_ids},
            hop_sec=cfg.hop_sec,
        )
    total_samples = min(np.asarray(tracks[tid]).size for tid in track_ids)
    if total_samples <= 0:
        return LagExpanderResult(
            tracks={tid: np.zeros(0, dtype=np.float32) for tid in track_ids},
            couplings={},
            gain_curves_db={tid: np.zeros(0, dtype=np.float64) for tid in track_ids},
            hop_sec=cfg.hop_sec,
        )

    detect_src = sidechain_tracks if sidechain_tracks is not None else tracks
    prof_map = resolve_profiles(detect_src, sample_rate, profiles)
    block_len = round(cfg.block_sec * sample_rate)
    if (
        cfg.block_sec <= 0.0
        or total_samples <= round(block_len * 1.25)
        or sidechain_tracks is not None
        or couplings is not None
    ):
        return _apply_expander_block(
            tracks,
            detect_src,
            sample_rate,
            prof_map,
            cfg,
            pair_lags_ms=pair_lags_ms,
            couplings=couplings,
            pair_directions=pair_directions,
            retention_pairs=retention_pairs,
        )

    global_dirs = pair_directions
    if global_dirs is None and cfg.use_similarity_own_protect:
        global_cpls = resolve_pair_couplings(
            detect_src,
            sample_rate,
            prof_map,
            total_samples,
            pair_lags_ms=pair_lags_ms,
            max_lag_sec=cfg.max_lag_sec,
            log_envelope=cfg.log_envelope_coupling,
        )
        global_dirs = resolve_pair_directions(
            detect_src,
            sample_rate,
            prof_map,
            global_cpls,
            options=SimilarityOptions(
                two_timescale_agc=cfg.two_timescale_agc,
                overlap_power_protect=cfg.overlap_power_protect,
                broadband_mod_cue=cfg.broadband_mod_cue,
            ),
        )

    best_couplings: dict[tuple[str, str], PairBleedCoupling] = {}

    def _run_block(sub: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
        res = _apply_expander_block(
            sub,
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
        return res.tracks

    blended = apply_windowed_blocks(tracks, sample_rate, _run_block, block_sec=cfg.block_sec)
    return LagExpanderResult(
        tracks=blended,
        couplings=best_couplings,
        gain_curves_db={tid: np.zeros(1, dtype=np.float64) for tid in track_ids},
        hop_sec=cfg.hop_sec,
    )
