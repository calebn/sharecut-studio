"""Double-talk protection for the Stage 2 de-bleed expander (#5695).

Broadband downward expansion cannot tell a guest's own words from the host's bleed that
sits under them, so during crosstalk it pulls the guest down with the bleed. Echo
suppressors and gain-sharing automixers solve the same problem the same way: detect
double-talk, then stop gating for the whole run instead of frame by frame, and leave the
in-band cleanup to the subtraction stage.

Evidence that the victim talks over the peer comes from two places:

* the similarity stage's ``own_speech_prob`` (victim energy above the predicted bleed), and
* how much of the victim survived Stage 1. Spectral subtraction removes most of a frame
  that is only bleed and very little of a frame that holds the victim's own voice, so the
  Stage 1 output/input level difference is a per-frame vote the subtractor already cast.

Evidence is smoothed, run through hysteresis and a minimum run length so codec noise and
single loud bleed frames do not open the gate, then widened before each run (word onsets
are quiet) and held after it (word tails and short pauses between words). Inside a run
Stage 2 may only duck by a few dB. The protection is applied after gain smoothing as a
floor, so the expander's slow release cannot keep the first word of a run down.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from podcast_mcp.engines.debleed_envelope import smooth_attack_release

_NUM_GUARD = 1e-12
_SIGMOID_CLIP = 20.0


@dataclass(frozen=True)
class DoubleTalkConfig:
    """Tuning for run-level double-talk protection in the Stage 2 expander."""

    enabled: bool = True
    retention_mid_gain_db: float = -3.0
    retention_span_db: float = 1.0
    min_over_room_db: float = 12.0
    retention_engage_gain_db: float = -4.5
    retention_engage_percentile: float = 25.0
    retention_min_frames: int = 20
    retention_min_stage1_db: float = 3.0
    smooth_ms: float = 80.0
    on_threshold: float = 0.55
    off_threshold: float = 0.3
    min_run_ms: float = 120.0
    lead_ms: float = 100.0
    hold_ms: float = 400.0
    max_attenuation_db: float = 1.5
    floor_attack_ms: float = 10.0
    floor_release_ms: float = 120.0


def _frames(ms: float, hop_sec: float) -> int:
    return max(0, round((ms / 1000.0) / max(hop_sec, _NUM_GUARD)))


def retention_evidence(
    v_det_db: np.ndarray,
    v_apply_db: np.ndarray,
    peer_active: np.ndarray,
    cfg: DoubleTalkConfig,
) -> np.ndarray:
    """Per-frame [0, 1] own-speech vote from how little Stage 1 removed while the peer talks.

    Votes only when Stage 1 visibly worked on this pair: if it skipped the pair, or barely
    cut it, every frame keeps its level and would read as the victim talking. The check uses
    a low percentile, not the median, because when the victim talks over most of the peer's
    turn the frames Stage 1 left alone are the majority; only the bleed-only tail shows the cut.
    """
    retention_db = np.asarray(v_apply_db, dtype=np.float64) - np.asarray(v_det_db, np.float64)
    observed = retention_db[peer_active]
    if observed.size < cfg.retention_min_frames or (
        float(np.percentile(observed, cfg.retention_engage_percentile))
        > cfg.retention_engage_gain_db
    ):
        return np.zeros_like(retention_db)
    span = max(cfg.retention_span_db, 0.1)
    z = np.clip((retention_db - cfg.retention_mid_gain_db) / span, -_SIGMOID_CLIP, _SIGMOID_CLIP)
    return np.where(peer_active, 1.0 / (1.0 + np.exp(-2.0 * z)), 0.0)


def double_talk_runs(evidence: np.ndarray, hop_sec: float, cfg: DoubleTalkConfig) -> np.ndarray:
    """Boolean per-frame mask of double-talk runs, widened by ``lead_ms`` and ``hold_ms``."""
    ev = np.asarray(evidence, dtype=np.float64).reshape(-1)
    n = ev.size
    if n == 0:
        return np.zeros(0, dtype=bool)
    win = max(1, _frames(cfg.smooth_ms, hop_sec))
    csum = np.cumsum(np.r_[0.0, ev])
    idx = np.arange(n)
    lo = np.maximum(idx - win // 2, 0)
    hi = np.minimum(idx + win - win // 2, n)
    smooth = (csum[hi] - csum[lo]) / np.maximum(hi - lo, 1)
    active = np.zeros(n, dtype=bool)
    on = False
    for i in range(n):
        level = smooth[i]
        on = level > cfg.off_threshold if on else level >= cfg.on_threshold
        active[i] = on
    min_run = max(1, _frames(cfg.min_run_ms, hop_sec))
    edges = np.flatnonzero(np.diff(np.concatenate(([0], active.astype(np.int8), [0]))))
    mask = np.zeros(n, dtype=bool)
    lead = _frames(cfg.lead_ms, hop_sec)
    hold = _frames(cfg.hold_ms, hop_sec)
    for start, stop in zip(edges[0::2], edges[1::2], strict=True):
        if stop - start < min_run:
            continue
        mask[max(0, start - lead) : min(n, stop + hold)] = True
    return mask


def protection_floor_gain(mask: np.ndarray, hop_sec: float, cfg: DoubleTalkConfig) -> np.ndarray:
    """Linear gain floor that opens within ``floor_attack_ms`` of a run and eases back after it."""
    m = np.asarray(mask, dtype=np.float64).reshape(-1)
    if m.size == 0:
        return m.copy()
    weight = smooth_attack_release(
        m,
        hop_sec,
        attack_ms=max(cfg.floor_attack_ms, 0.0),
        release_ms=max(cfg.floor_release_ms, 0.0),
    )
    cap_gain = float(10.0 ** (-abs(cfg.max_attenuation_db) / 20.0))
    return weight * cap_gain
