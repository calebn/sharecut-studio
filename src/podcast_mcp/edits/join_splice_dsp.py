"""Post-fade splice rendering, 48 kHz click discrimination, room-floor resolution, and baseline caching."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from podcast_mcp.edits.join_detectors import DetectorHit
from podcast_mcp.engines.clips_ops import clips_for_track, splice_joins
from podcast_mcp.engines.session_timeline import SessionTimeline, TimelineSec
from podcast_mcp.models.episode import Clip, ClipJoinMode, EpisodeProject
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, clamp01, linear_rms

if TYPE_CHECKING:
    from podcast_mcp.edits.audio_cache import TrackAudioCache
    from podcast_mcp.edits.join_continuity import JoinContinuityConfig

_HIRES_STEP_MIN_SR = 32000
_STEP_OVER_RMS_MIN = 0.5
_STEP_RATIO_RMS_TRIGGER = 20.0
_STEP_RATIO_MAX_TRIGGER = 5.0
_STEP_SPIKE_CAP = 24.0


@dataclass(frozen=True)
class JoinBlendSpec:
    """How the render blends the two clip edges at a join."""

    join_in_mode: str = "cut"
    fade_out_ms: float = 0.0
    fade_in_ms: float = 0.0

    @classmethod
    def from_fade(
        cls,
        fade_ms: float | None = None,
        join_in_mode: str = "cut",
    ) -> JoinBlendSpec:
        mode = str(join_in_mode).strip().lower() or "cut"
        dur = max(0.0, float(fade_ms)) if fade_ms is not None else 0.0
        if mode == "cut" or dur <= 0.0:
            return cls("cut", 0.0, 0.0)
        return cls(mode, dur, dur)

    @classmethod
    def from_clips(cls, prev: Clip, cur: Clip) -> JoinBlendSpec:
        mode = cur.join_in_mode
        if mode == ClipJoinMode.CUT:
            return cls("cut", 0.0, 0.0)
        fade_out = max(0.0, float(prev.fade_out_ms))
        fade_in = max(0.0, float(cur.fade_in_ms))
        if mode == ClipJoinMode.CROSSFADE:
            overlap = min(fade_out, fade_in)
            if overlap <= 0.0:
                return cls("cut", 0.0, 0.0)
            return cls("crossfade", overlap, overlap)
        if fade_out <= 0.0 and fade_in <= 0.0:
            return cls("cut", 0.0, 0.0)
        return cls("fade", fade_out, fade_in)

    @property
    def active(self) -> bool:
        return self.join_in_mode != "cut" and (self.fade_out_ms > 0.0 or self.fade_in_ms > 0.0)


def render_join_abutment_with_seam(
    left: np.ndarray,
    right: np.ndarray,
    *,
    sr: int,
    fade_ms: float | None = None,
    join_in_mode: str = "cut",
    fade_out_ms: float | None = None,
    fade_in_ms: float | None = None,
) -> tuple[np.ndarray, int, int]:
    """Render ``left`` and ``right`` across a join and return ``(audio, seam_lo, seam_hi)``.

    ``[seam_lo, seam_hi)`` marks the transition span in the rendered array (a single seam
    index when un-faded, or the overlap/fade interval when faded/crossfaded).
    """
    left_64 = np.asarray(left, dtype=np.float64)
    right_64 = np.asarray(right, dtype=np.float64)
    mode = str(join_in_mode).strip().lower() or "cut"
    f_out = max(0.0, float(fade_out_ms if fade_out_ms is not None else (fade_ms or 0.0)))
    f_in = max(0.0, float(fade_in_ms if fade_in_ms is not None else (fade_ms or 0.0)))

    if mode == "crossfade":
        overlap_ms = (
            min(f_out, f_in) if (fade_out_ms is not None or fade_in_ms is not None) else f_out
        )
        n = min(round(overlap_ms * sr / 1000.0), left_64.size, right_64.size)
        if n >= 2:
            t = np.linspace(0.0, 1.0, n, dtype=np.float64)
            blended = left_64[-n:] * np.cos(0.5 * np.pi * t) + right_64[:n] * np.sin(
                0.5 * np.pi * t
            )
            seam_lo = left_64.size - n
            rendered = np.concatenate([left_64[:-n], blended, right_64[n:]])
            return rendered, seam_lo, seam_lo + n

    if mode == "fade" and (f_out > 0.0 or f_in > 0.0):
        out_arr = left_64.copy()
        in_arr = right_64.copy()
        n_out = min(round(f_out * sr / 1000.0), out_arr.size)
        n_in = min(round(f_in * sr / 1000.0), in_arr.size)
        if n_out >= 2:
            ramp_out = 0.5 * (1.0 + np.cos(np.pi * np.linspace(0.0, 1.0, n_out, dtype=np.float64)))
            out_arr[-n_out:] *= ramp_out
        if n_in >= 2:
            ramp_in = 0.5 * (1.0 - np.cos(np.pi * np.linspace(0.0, 1.0, n_in, dtype=np.float64)))
            in_arr[:n_in] *= ramp_in
        rendered = np.concatenate([out_arr, in_arr])
        return rendered, left_64.size - n_out, left_64.size + n_in

    rendered = np.concatenate([left_64, right_64])
    return rendered, left_64.size, left_64.size


def render_join_abutment(
    left: np.ndarray,
    right: np.ndarray,
    *,
    sr: int,
    fade_ms: float | None = None,
    join_in_mode: str = "cut",
    fade_out_ms: float | None = None,
    fade_in_ms: float | None = None,
) -> np.ndarray:
    """Render ``left`` and ``right`` across a ``cut``, ``fade``, or ``crossfade`` join."""
    rendered, _, _ = render_join_abutment_with_seam(
        left,
        right,
        sr=sr,
        fade_ms=fade_ms,
        join_in_mode=join_in_mode,
        fade_out_ms=fade_out_ms,
        fade_in_ms=fade_in_ms,
    )
    return rendered


def _seam_step_spike(region: np.ndarray, seam_idx: int, local_rms: float, sr: int) -> float:
    """Measure an isolated 1-sample DC/phase step discontinuity at a high-rate un-faded seam."""
    if sr < _HIRES_STEP_MIN_SR or region.size < 8 or seam_idx <= 2 or seam_idx >= region.size - 2:
        return 0.0
    d1 = np.abs(np.diff(region))
    s_lo = max(0, seam_idx - 2)
    s_hi = min(d1.size, seam_idx + 1)
    seam_step = float(np.max(d1[s_lo:s_hi])) if s_hi > s_lo else 0.0
    if seam_step / local_rms < _STEP_OVER_RMS_MIN:
        return 0.0
    bg = np.concatenate([d1[: max(0, seam_idx - 3)], d1[min(d1.size, seam_idx + 2) :]])
    if bg.size < 4:
        return 0.0
    bg_rms = linear_rms(bg, epsilon=1e-20)
    bg_max = float(np.max(bg))
    ratio_rms = seam_step / (bg_rms + 1e-8)
    ratio_max = seam_step / (bg_max + 1e-8)
    if ratio_rms < _STEP_RATIO_RMS_TRIGGER or ratio_max < _STEP_RATIO_MAX_TRIGGER:
        return 0.0
    return min(_STEP_SPIKE_CAP, ratio_rms)


def measure_click_spike(
    left: np.ndarray,
    right: np.ndarray,
    *,
    sr: int,
    blend: JoinBlendSpec | None = None,
    window_samples: int | None = None,
) -> float | None:
    """Evaluate click discontinuity on the post-fade/post-crossfade rendered join abutment."""
    if min(left.size, right.size) < 4:
        return None
    spec = blend or JoinBlendSpec()
    rendered, seam_lo, seam_hi = render_join_abutment_with_seam(
        left,
        right,
        sr=sr,
        join_in_mode=spec.join_in_mode,
        fade_out_ms=spec.fade_out_ms,
        fade_in_ms=spec.fade_in_ms,
    )
    margin = window_samples if window_samples is not None else max(32, round(0.002 * sr))
    lo = max(0, seam_lo - margin)
    hi = min(rendered.size, seam_hi + margin)
    region = rendered[lo:hi]
    if region.size < 8:
        return None
    d2 = np.diff(np.diff(region))
    local_rms = linear_rms(region, epsilon=1e-20) + 1e-8
    spike = float(np.max(np.abs(d2))) / local_rms if d2.size else 0.0
    if not spec.active:
        spike = max(spike, _seam_step_spike(region, seam_lo - lo, local_rms, sr))
    return spike


def splice_window_hires(
    left: np.ndarray,
    right: np.ndarray,
    *,
    side_sec: float,
    sample_rate: int,
    blend: JoinBlendSpec | None = None,
) -> np.ndarray:
    """The high-rate audio a render abuts across ``side_sec`` on each side of a join."""
    side = int(side_sec * sample_rate)
    l_seg = np.asarray(left)[-side:]
    r_seg = np.asarray(right)[:side]
    if blend is not None and blend.active:
        return render_join_abutment(
            l_seg,
            r_seg,
            sr=sample_rate,
            join_in_mode=blend.join_in_mode,
            fade_out_ms=blend.fade_out_ms,
            fade_in_ms=blend.fade_in_ms,
        ).astype(np.float32)
    return np.concatenate([l_seg, r_seg]).astype(np.float32)


def join_blend_for_clips(
    project: EpisodeProject,
    track_id: str,
    join_sec: float,
    *,
    timebase: str,
) -> JoinBlendSpec:
    """Resolve the active fade/crossfade blend at ``join_sec`` from the track's abutting clips."""
    if timebase != "timeline":
        return JoinBlendSpec()
    for prev, cur in splice_joins(clips_for_track(project, track_id)):
        if abs(float(cur.timeline_start) - float(join_sec)) <= 1e-3:
            return JoinBlendSpec.from_clips(prev, cur)
    return JoinBlendSpec()


def score_hires_pair(
    left: np.ndarray,
    right: np.ndarray,
    *,
    side_sec: float,
    sample_rate: int,
    blend: JoinBlendSpec | None = None,
) -> float | None:
    """Score a 48 kHz splice window post-fade (or raw abutment when ``blend`` is inactive)."""
    side = int(side_sec * sample_rate)
    l_seg = np.asarray(left)[-side:]
    r_seg = np.asarray(right)[:side]
    if blend is not None and blend.active:
        return measure_click_spike(l_seg, r_seg, sr=sample_rate, blend=blend)
    win = np.concatenate([l_seg, r_seg]).astype(np.float64)
    if win.size < 64:
        return None
    d2 = np.diff(np.diff(win))
    local = float(np.sqrt(np.mean(win * win)) + 1e-8)
    spike = float(np.max(np.abs(d2))) / local
    return max(spike, _seam_step_spike(win, l_seg.size, local, sample_rate))


def resolve_noise_floor_hit(
    left_floor_db: float,
    right_floor_db: float,
    config: JoinContinuityConfig,
) -> DetectorHit:
    """Score noise-floor continuity using ``LevelProfile.room_db`` on active-speech joins.

    A 45 ms splice window inside active speech contains no room-tone frames, so its 10th
    percentile reads syllable RMS instead of the track's noise floor. When ``config.room_db``
    is set from ``LevelProfile``, active-speech joins report ``config.room_db`` with zero
    floor delta while keeping ``config.weight_noise_floor`` so ``wsum`` and baseline
    calibration remain consistent, while joins with at least one quiet/gated side keep full
    floor-jump detection.
    """
    room_db = config.room_db
    if room_db is not None and math.isfinite(room_db):
        if room_db > DIGITAL_SILENCE_DB:
            speech_cutoff = (
                config.voice_floor_db if math.isfinite(config.voice_floor_db) else room_db + 6.0
            )
            if left_floor_db > speech_cutoff and right_floor_db > speech_cutoff:
                return DetectorHit(
                    "noise_floor",
                    0.0,
                    config.weight_noise_floor,
                    {"floor_delta_db": 0.0, "noise_floor_db": round(room_db, 2)},
                )
        nf = abs(left_floor_db - right_floor_db)
        return DetectorHit(
            "noise_floor",
            clamp01(nf / 10.0),
            config.weight_noise_floor,
            {"floor_delta_db": round(nf, 3), "noise_floor_db": round(room_db, 2)},
        )
    nf = abs(left_floor_db - right_floor_db)
    return DetectorHit(
        "noise_floor",
        clamp01(nf / 10.0),
        config.weight_noise_floor,
        {
            "floor_delta_db": round(nf, 3),
            "noise_floor_db": round(min(left_floor_db, right_floor_db), 2),
        },
    )


def resolve_proposed_cut_source_bounds(
    project: EpisodeProject,
    track_id: str,
    cut_start: float,
    cut_end: float,
    *,
    timebase: str,
) -> tuple[float, float]:
    """Map a proposed cut range to source seconds, raising CodedValueError on invalid ranges."""
    if cut_end <= cut_start:
        raise CodedValueError(
            "cut_end must be > cut_start. Pick a cut_end later than cut_start.",
            code="range_end_before_start",
        )
    if timebase != "timeline":
        return float(cut_start), float(cut_end)
    st = SessionTimeline(project)
    mapped0 = st.timeline_to_source(track_id, TimelineSec(cut_start))
    mapped1 = st.timeline_to_source(track_id, TimelineSec(cut_end))
    if mapped0 is None or mapped1 is None:
        raise CodedValueError(
            f"timeline cut {cut_start}->{cut_end} falls in a gap on track {track_id!r}. Pick a range inside the track's clips.",
            code="no_clip_at_time",
        )
    return float(mapped0), float(mapped1)


def resolve_cached_baseline(
    track_cache: TrackAudioCache | None,
    samples: np.ndarray,
    cfg: JoinContinuityConfig,
    compute: Callable[[np.ndarray, int, JoinContinuityConfig], float | None],
) -> tuple[float | None, bool]:
    """Resolve a track-local ``natural_p95`` once per ``TrackAudioCache`` and config."""
    if not cfg.calibrate:
        return None, False
    if track_cache is not None and track_cache.waveform.sample_rate == cfg.sample_rate:
        value = track_cache.cached_join_baseline(
            cfg, lambda: compute(samples, cfg.sample_rate, cfg)
        )
        return value, True
    return None, False


def compute_natural_baseline_p95(
    samples: np.ndarray,
    sr: int,
    config: JoinContinuityConfig,
    score_mid: Callable[[np.ndarray, int, int, JoinContinuityConfig], float],
) -> float | None:
    """Compute the 95th-percentile self-join risk across ``config.calibrate_n`` random points."""
    side = max(8, int(config.side_sec * sr))
    need = side * 2 + 8
    if samples.size < need * 4:
        return None
    gen = np.random.default_rng(0)
    lo = side + 1
    hi = samples.size - side - 1
    if hi <= lo:  # pragma: no cover
        return None
    risks = [
        score_mid(samples, sr, int(gen.integers(lo, hi)), config) for _ in range(config.calibrate_n)
    ]
    if len(risks) < 5:  # pragma: no cover
        return None
    p95 = float(np.percentile(risks, 95))
    return p95 if p95 > 1e-6 else None


def apply_baseline_calibration(
    risk: float,
    reasons: list[str],
    samples: np.ndarray,
    cfg: JoinContinuityConfig,
    natural_p95: float | None,
    baseline_ready: bool,
    compute_baseline: Callable[[np.ndarray, int, JoinContinuityConfig], float | None],
) -> tuple[float, bool, float | None]:
    """Escalate a passable splice risk to review when it exceeds ``natural_p95 * margin``."""
    if not cfg.calibrate:
        return risk, False, None
    natural = natural_p95 if baseline_ready else compute_baseline(samples, cfg.sample_rate, cfg)
    if natural is None:
        return risk, False, None
    gate = natural * cfg.calibrate_margin
    if risk > gate and risk < cfg.review_below:
        reasons.append(
            f"above natural p95xmargin ({natural:.2f}x{cfg.calibrate_margin:.2f}={gate:.2f})"
        )
        risk = max(risk, cfg.review_below)
    return risk, True, natural
