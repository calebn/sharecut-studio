"""Perceptual join-continuity scoring for dialogue splices (FOSS, fail-closed).

Literature grounding (not PEAQ/POLQA parity):

- Unit-selection TTS join cost: spectral / MFCC / LSF / MCA distance across a
  concat (Vepa & King) - see ``join_cost_spectral``.
- Forensic multi-detector fusion (click, spectral flux, noise floor, F0, MFCC,
  bicoherence proxy, late-energy / RIR proxy).

Fail-closed: when unsure, verdict drifts toward review/fail. Not a human-ear
guarantee - disclaimer on every report.
"""

from __future__ import annotations

import logging
import math
import tempfile
import wave
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Literal

import numpy as np

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.audio_cache import (
    WAVEFORM_SAMPLE_RATE,
    TrackAudioCache,
    build_track_audio_caches,
    track_level_profile,
)
from podcast_mcp.edits.join_cost_spectral import (
    SpectralJoinDetector,
    SpectralSide,
    SpliceSideFeatures,
    measure_splice_side_features,
)
from podcast_mcp.edits.join_detectors import DetectorHit
from podcast_mcp.edits.join_speech import find_speech_crossings
from podcast_mcp.edits.join_splice_dsp import (
    JoinBlendSpec,
    apply_baseline_calibration,
    compute_natural_baseline_p95,
    join_blend_for_clips,
    measure_click_spike,
    resolve_noise_floor_hit,
    score_hires_pair,
    splice_window_hires,
)
from podcast_mcp.engines.align import read_open_wav_mono_window
from podcast_mcp.engines.clips_ops import clips_for_track, splice_joins
from podcast_mcp.engines.level_profile import LevelProfile
from podcast_mcp.engines.media_probe import audio_start_sec
from podcast_mcp.engines.media_seek import MediaSeek
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.binaries import resolve_ffmpeg
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dsp import (
    clamp01,
    linear_rms,
    rms_db,
)
from podcast_mcp.util.process import DEVNULL, run
from podcast_mcp.util.timebase import TimelineSec
from podcast_mcp.util.tracks import dialogue_track_ids, track_audio_path
from podcast_mcp.util.wav import open_wav

Verdict = Literal["pass", "review", "fail"]

SplicePoints = tuple[float, float]
"""``(left_source_end, right_source_start)`` in source seconds: the audio the render
abuts at a join. Equal values describe one continuous point (a proposed or source-clock
join with no clip boundary)."""

_DEFAULT_SIDE_SEC = 0.045
_DEFAULT_EDGE_TOLERANCE_MS = 3.0
_CALIBRATE_N = 24
_CALIBRATE_MARGIN = 1.15
# Digital-silence level for splice-side measurements (matches 20*log10(1e-20)).
# A splice's right side collides with an onset when its first 10 ms sit over the track's
# voice level less this; the score ramps over the 20 dB from 5 dB above that level (-50
# and -45 dBFS on the lab tape, whose voice level is -15 dBFS). Read from the voice level,
# not the voice floor, so a track whose room reaches its voice still hears an onset.
_ONSET_UNDER_VOICE_DB = 35.0
_ONSET_RAMP_START_DB = 5.0
_ONSET_RAMP_DB = 20.0
_DISCLAIMER = (
    "Fail-closed multi-detector join cost (TTS/forensic fusion). "
    "Not PEAQ/POLQA and not a human-ear guarantee - prefer leave-in when unsure."
)
_CLICK_BATCH_SIZE = 16
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class JoinContinuityConfig:
    side_sec: float = _DEFAULT_SIDE_SEC
    edge_tolerance_ms: float = _DEFAULT_EDGE_TOLERANCE_MS
    sample_rate: int = WAVEFORM_SAMPLE_RATE
    pass_below: float = 0.28
    review_below: float = 0.48
    calibrate: bool = True
    calibrate_n: int = _CALIBRATE_N
    calibrate_margin: float = _CALIBRATE_MARGIN
    force_review_multi_hot: bool = True
    enable_enf: bool = False
    weight_click: float = 1.35
    weight_level: float = 0.85
    weight_spectral_flux: float = 1.1
    weight_mfcc: float = 1.25
    weight_lsf: float = 1.2
    weight_mca: float = 1.15
    weight_weighted_spectral: float = 1.3
    weight_noise_floor: float = 0.7
    weight_f0: float = 0.9
    weight_onset: float = 1.15
    weight_bicoherence: float = 0.6
    weight_late_energy: float = 0.55
    # Both splice sides this far under the track's voice floor cannot be heard: room tone
    # against gated digital silence passes as "inaudible splice" instead of scoring a level
    # jump. :meth:`at_levels` sets the track's voice floor and voice level (dBFS); unset,
    # every splice counts as heard and no edge as an onset.
    inaudible_under_voice_floor_db: float = 18.0
    voice_floor_db: float = -math.inf
    voice_db: float = -math.inf
    room_db: float | None = None
    # Spectral-shape detectors compare level-normalised spectra, which read as a
    # mismatch between any two windows of quiet air. Their weight ramps from 0 at
    # inaudible_floor_db to full this many dB above it (louder side); 0 disables.
    spectral_audibility_db: float = 30.0

    @property
    def inaudible_floor_db(self) -> float:
        return self.voice_floor_db - self.inaudible_under_voice_floor_db

    def at_levels(self, profile: LevelProfile) -> JoinContinuityConfig:
        """This config for a track whose level profile is ``profile``."""
        room_db = profile.room_db if math.isfinite(profile.room_db) else None
        return replace(
            self,
            voice_floor_db=profile.voice_floor_db,
            voice_db=profile.voice_db,
            room_db=room_db,
        )

    @classmethod
    def from_defaults(cls, defaults: EffectiveConfig) -> JoinContinuityConfig:
        cfg = defaults.get("join_continuity") or {}
        return cls(
            side_sec=float(cfg.get("side_sec", _DEFAULT_SIDE_SEC)),
            edge_tolerance_ms=float(cfg.get("edge_tolerance_ms", _DEFAULT_EDGE_TOLERANCE_MS)),
            sample_rate=int(cfg.get("sample_rate", WAVEFORM_SAMPLE_RATE)),
            pass_below=float(cfg.get("pass_below", 0.28)),
            review_below=float(cfg.get("review_below", 0.48)),
            calibrate=bool(cfg.get("calibrate", True)),
            calibrate_n=int(cfg.get("calibrate_n", _CALIBRATE_N)),
            calibrate_margin=float(cfg.get("calibrate_margin", _CALIBRATE_MARGIN)),
            force_review_multi_hot=bool(cfg.get("force_review_multi_hot", True)),
            enable_enf=bool(cfg.get("enable_enf", False)),
            weight_click=float(cfg.get("weight_click", 1.35)),
            weight_level=float(cfg.get("weight_level", 0.85)),
            weight_spectral_flux=float(cfg.get("weight_spectral_flux", 1.1)),
            weight_mfcc=float(cfg.get("weight_mfcc", 1.25)),
            weight_lsf=float(cfg.get("weight_lsf", 1.2)),
            weight_mca=float(cfg.get("weight_mca", 1.15)),
            weight_weighted_spectral=float(cfg.get("weight_weighted_spectral", 1.3)),
            weight_noise_floor=float(cfg.get("weight_noise_floor", 0.7)),
            weight_f0=float(cfg.get("weight_f0", 0.9)),
            weight_onset=float(cfg.get("weight_onset", 1.15)),
            weight_bicoherence=float(cfg.get("weight_bicoherence", 0.6)),
            weight_late_energy=float(cfg.get("weight_late_energy", 0.55)),
            inaudible_under_voice_floor_db=float(cfg.get("inaudible_under_voice_floor_db", 18.0)),
            spectral_audibility_db=float(cfg.get("spectral_audibility_db", 30.0)),
        )


@dataclass
class JoinContinuityReport:
    track_id: str
    mode: str
    join_sec: float
    timebase: str
    risk: float
    invisibility: float
    verdict: Verdict
    reasons: list[str]
    detectors: list[DetectorHit]
    calibrated: bool
    natural_p95: float | None
    side_sec: float
    disclaimer: str
    ranker: dict[str, Any] | None = None

    @property
    def noise_floor_db(self) -> float | None:
        """Reported track noise floor (dBFS) from the ``noise_floor`` detector, if present."""
        for hit in self.detectors:
            if hit.name == "noise_floor":
                val = hit.detail.get("noise_floor_db")
                return float(val) if isinstance(val, (int, float)) else None
        return None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["detectors"] = [h.to_dict() for h in self.detectors]
        d["risk"] = round(self.risk, 4)
        d["invisibility"] = round(self.invisibility, 4)
        if self.natural_p95 is not None:
            d["natural_p95"] = round(self.natural_p95, 4)
        return d


_clamp01 = clamp01


def _rms(x: np.ndarray) -> float:
    if x.size == 0:  # pragma: no cover
        return 0.0
    return linear_rms(x, epsilon=1e-20)


def _click_hit(
    left: np.ndarray,
    right: np.ndarray,
    config: JoinContinuityConfig,
    *,
    sample_rate: int = WAVEFORM_SAMPLE_RATE,
    blend: JoinBlendSpec | None = None,
) -> DetectorHit | None:
    spike = measure_click_spike(left, right, sr=sample_rate, blend=blend)
    if spike is None:
        return None
    return DetectorHit(
        "click", _clamp01(spike / 12.0), config.weight_click, {"spike_over_rms": round(spike, 4)}
    )


def _onset_hit(right_f: SpliceSideFeatures, config: JoinContinuityConfig) -> DetectorHit:
    if right_f.onset_early_db is None:  # pragma: no cover
        return DetectorHit("onset_collision", 0.5, config.weight_onset, {"error": "short"})
    early_db = right_f.onset_early_db
    onset_db = config.voice_db - _ONSET_UNDER_VOICE_DB
    onset_score = (
        _clamp01((early_db - onset_db - _ONSET_RAMP_START_DB) / _ONSET_RAMP_DB)
        if math.isfinite(onset_db) and early_db > onset_db
        else 0.0
    )
    return DetectorHit(
        "onset_collision", onset_score, config.weight_onset, {"early_db": round(early_db, 2)}
    )


def score_splice_samples(
    left: np.ndarray,
    right: np.ndarray,
    *,
    sample_rate: int,
    config: JoinContinuityConfig,
    fade_ms: float | None = None,
    join_in_mode: str = "cut",
    _blend: JoinBlendSpec | None = None,
    _spectral_sides: tuple[SpectralSide, SpectralSide] | None = None,
    _splice_sides: tuple[SpliceSideFeatures, SpliceSideFeatures] | None = None,
) -> tuple[float, list[DetectorHit]]:
    if left.size < 8 or right.size < 8:
        hit = DetectorHit(
            "insufficient_audio", 1.0, 2.0, {"left": int(left.size), "right": int(right.size)}
        )
        return 1.0, [hit]

    left_f, right_f = (
        _splice_sides
        if _splice_sides is not None
        else (
            measure_splice_side_features(left, sample_rate=sample_rate, from_end=True),
            measure_splice_side_features(right, sample_rate=sample_rate, from_end=False),
        )
    )
    hits: list[DetectorHit] = []
    blend = _blend if _blend is not None else JoinBlendSpec.from_fade(fade_ms, join_in_mode)

    click = _click_hit(left, right, config, sample_rate=sample_rate, blend=blend)
    if click is not None:
        hits.append(click)

    pre_db, post_db = left_f.edge_db, right_f.edge_db
    jump = abs(post_db - pre_db)
    hits.append(
        DetectorHit(
            "level_jump",
            _clamp01(jump / 12.0),
            config.weight_level,
            {"jump_db": round(jump, 3), "pre_db": round(pre_db, 2), "post_db": round(post_db, 2)},
        )
    )

    if left_f.flux_mag is not None and right_f.flux_mag is not None:
        flux = float(
            np.linalg.norm(right_f.flux_mag - left_f.flux_mag)
            / (left_f.flux_norm + right_f.flux_norm + 1e-9)
        )
        hits.append(
            DetectorHit(
                "spectral_flux",
                _clamp01(flux * 1.8),
                config.weight_spectral_flux,
                {"flux": round(flux, 4)},
            )
        )
    else:  # pragma: no cover - short windows
        hits.append(
            DetectorHit("spectral_flux", 0.5, config.weight_spectral_flux, {"error": "short"})
        )

    spectral = SpectralJoinDetector(
        left,
        right,
        sample_rate,
        {
            "mfcc_join_cost": config.weight_mfcc,
            "lsf_mahalanobis": config.weight_lsf,
            "mca_join_cost": config.weight_mca,
            "weighted_spectral_join": config.weight_weighted_spectral,
        },
    )
    spectral_pair = (
        _spectral_sides if _spectral_sides is not None else (left_f.spectral, right_f.spectral)
    )
    hits.extend(spectral.detect(sides=spectral_pair))

    hits.append(resolve_noise_floor_hit(left_f.floor_db, right_f.floor_db, config))

    f0_l, f0_r = left_f.f0, right_f.f0
    if f0_l and f0_r:
        ratio = max(f0_l, f0_r) / (min(f0_l, f0_r) + 1e-9)
        hits.append(
            DetectorHit(
                "f0_jump",
                _clamp01((ratio - 1.0) / 0.5),
                config.weight_f0,
                {"f0_left": round(f0_l, 1), "f0_right": round(f0_r, 1), "ratio": round(ratio, 3)},
            )
        )
    else:
        hits.append(
            DetectorHit(
                "f0_jump",
                0.0,
                config.weight_f0 * 0.25,
                {"f0_left": f0_l, "f0_right": f0_r, "voiced": False},
            )
        )

    hits.append(_onset_hit(right_f, config))

    bic = (
        _clamp01(1.0 - float(np.dot(left_f.bic_unit, right_f.bic_unit)))
        if left_f.bic_unit is not None and right_f.bic_unit is not None
        else 0.3
    )
    hits.append(
        DetectorHit("bicoherence_proxy", bic, config.weight_bicoherence, {"score": round(bic, 4)})
    )
    late = right_f.late_energy
    hits.append(
        DetectorHit("late_energy_ratio", late, config.weight_late_energy, {"score": round(late, 4)})
    )

    audibility = _spectral_audibility(left_f.full_db, right_f.full_db, config)
    if audibility < 1.0:
        hits = [
            replace(h, weight=h.weight * audibility) if h.name in _SHAPE_DETECTORS else h
            for h in hits
        ]
    wsum = sum(h.weight for h in hits) or 1.0
    risk = sum(h.score * h.weight for h in hits) / wsum
    return float(risk), hits


_SHAPE_DETECTORS = frozenset(
    {
        "spectral_flux",
        "mfcc_join_cost",
        "lsf_mahalanobis",
        "mca_join_cost",
        "weighted_spectral_join",
        "f0_jump",
        "bicoherence_proxy",
    }
)


def _spectral_audibility(left_db: float, right_db: float, cfg: JoinContinuityConfig) -> float:
    if cfg.spectral_audibility_db <= 0:
        return 1.0
    return _clamp01((max(left_db, right_db) - cfg.inaudible_floor_db) / cfg.spectral_audibility_db)


def _inaudible_splice(
    left: np.ndarray, right: np.ndarray, cfg: JoinContinuityConfig
) -> DetectorHit | None:
    """The one hit for a splice whose two sides are both below ``inaudible_floor_db``."""
    left_db = rms_db(left)
    right_db = rms_db(right)
    if left_db >= cfg.inaudible_floor_db or right_db >= cfg.inaudible_floor_db:
        return None
    return DetectorHit(
        "inaudible_splice",
        0.0,
        1.0,
        {
            "left_db": round(left_db, 1),
            "right_db": round(right_db, 1),
            "floor_db": cfg.inaudible_floor_db,
        },
    )


def _verdict(
    risk: float, cfg: JoinContinuityConfig, hits: list[DetectorHit]
) -> tuple[Verdict, list[str], float]:
    reasons: list[str] = []
    adj = risk
    if cfg.force_review_multi_hot:
        hot = sum(1 for h in hits if h.score >= 0.65)
        if hot >= 2 and adj < cfg.review_below:
            reasons.append(f"multi_hot={hot} forcing >= review")
            # Force at least the review band (fail-closed elevation only).
            adj = max(adj, cfg.pass_below)
    if adj < cfg.pass_below:
        return "pass", reasons, adj
    if adj < cfg.review_below:
        reasons.append(f"risk {adj:.2f} in review band [{cfg.pass_below}, {cfg.review_below})")
        return "review", reasons, adj
    reasons.append(f"risk {adj:.2f} >= fail threshold {cfg.review_below}")
    return "fail", reasons, adj


def _apply_calibration(
    risk: float,
    reasons: list[str],
    samples: np.ndarray,
    cfg: JoinContinuityConfig,
    *,
    natural_p95: float | None = None,
    baseline_ready: bool = False,
) -> tuple[float, bool, float | None]:
    return apply_baseline_calibration(
        risk, reasons, samples, cfg, natural_p95, baseline_ready, _natural_baseline_p95
    )


def _natural_baseline_p95(
    samples: np.ndarray, sr: int, config: JoinContinuityConfig
) -> float | None:
    return compute_natural_baseline_p95(
        samples,
        sr,
        config,
        lambda s, r, mid, c: _worst_placement(s, r, mid, mid, c, inaudible=False).risk,
    )


@dataclass(frozen=True)
class _Placement:
    """The detector result for one placement of a splice's two edges."""

    risk: float
    hits: list[DetectorHit]
    inaudible: bool
    left_shift: int
    right_shift: int

    def reasons(self, cfg: JoinContinuityConfig, sr: int) -> list[str]:
        out: list[str] = []
        if self.inaudible:
            out.append(f"inaudible splice: both sides below {cfg.inaudible_floor_db:.0f} dBFS")
        if self.left_shift or self.right_shift:
            out.append(
                f"worst edge placement {self.left_shift * 1000.0 / sr:+.0f}/"
                f"{self.right_shift * 1000.0 / sr:+.0f} ms within +-{cfg.edge_tolerance_ms:g} ms"
            )
        return out


def _edge_shifts(cfg: JoinContinuityConfig, sr: int) -> tuple[int, ...]:
    tol = round(cfg.edge_tolerance_ms * sr / 1000.0)
    return (0, -tol, tol) if tol > 0 else (0,)


def _sides(
    samples: np.ndarray, left_i: int, right_i: int, side: int
) -> tuple[np.ndarray, np.ndarray]:
    left_i, right_i = max(0, left_i), max(0, right_i)
    return samples[max(0, left_i - side) : left_i], samples[right_i : right_i + side]


def _worst_placement(
    samples: np.ndarray,
    sr: int,
    left_i: int,
    right_i: int,
    cfg: JoinContinuityConfig,
    *,
    inaudible: bool = True,
    blend: JoinBlendSpec | None = None,
) -> _Placement:
    side = max(8, int(cfg.side_sec * sr))
    left, right = _sides(samples, left_i, right_i, side)
    quiet = _inaudible_splice(left, right, cfg) if inaudible else None
    if quiet is not None:
        return _Placement(0.0, [quiet], True, 0, 0)
    shifts = _edge_shifts(cfg, sr)
    worst: _Placement | None = None
    left_sides: dict[int, SpliceSideFeatures] = {}
    right_sides: dict[int, SpliceSideFeatures] = {}
    for dl in shifts:
        for dr in shifts:
            left, right = _sides(samples, left_i + dl, right_i + dr, side)
            side_pair = None
            if len(shifts) > 1 and left.size >= 8 and right.size >= 8:
                if dl not in left_sides:
                    left_sides[dl] = measure_splice_side_features(
                        left, sample_rate=sr, from_end=True
                    )
                if dr not in right_sides:
                    right_sides[dr] = measure_splice_side_features(
                        right, sample_rate=sr, from_end=False
                    )
                side_pair = (left_sides[dl], right_sides[dr])
            kwargs: dict[str, Any] = {"_splice_sides": side_pair}
            if blend is not None and blend.active:
                kwargs["_blend"] = blend
            risk, hits = score_splice_samples(left, right, sample_rate=sr, config=cfg, **kwargs)
            if worst is None or risk > worst.risk:
                worst = _Placement(risk, hits, False, dl, dr)
    assert worst is not None
    return worst


def _resolve_source_samples(
    project: EpisodeProject,
    track_id: str,
    sr: int,
    audio_caches: dict[str, TrackAudioCache] | None = None,
) -> np.ndarray:
    caches = (
        audio_caches if audio_caches is not None else build_track_audio_caches(project, [track_id])
    )
    cache = caches.get(track_id)
    if cache is not None and cache.waveform.sample_rate == sr:
        return cache.waveform.samples
    path = track_audio_path(project, track_id)
    from podcast_mcp.engines.pcm_cache import TrackRmsCache

    return TrackRmsCache.from_recording(path, sample_rate=sr).samples


def _splice_indices(points: SplicePoints, sr: int) -> tuple[int, int]:
    return int(max(0.0, points[0]) * sr), int(max(0.0, points[1]) * sr)


def _splice_points(
    project: EpisodeProject,
    track_id: str,
    join_sec: float,
    *,
    timebase: Literal["source", "timeline"],
    timeline: SessionTimeline | None = None,
) -> SplicePoints:
    """Source audio on each side of ``join_sec``.

    A timeline join that sits on a clip splice scores the two clip edges the render
    abuts (left clip ``source_end``, right clip ``source_start``); any other point
    scores the source on both sides of one instant.
    """
    if timebase == "source":
        return float(join_sec), float(join_sec)
    for prev, cur in splice_joins(clips_for_track(project, track_id)):
        if abs(float(cur.timeline_start) - float(join_sec)) <= 1e-3:
            return float(prev.source_end), float(cur.source_start)
    st = timeline or SessionTimeline(project)
    mapped = st.timeline_to_source(track_id, TimelineSec(join_sec))
    if mapped is None:
        raise CodedValueError(
            f"timeline join {join_sec} falls in a gap on track {track_id!r}. Pick a join point on a clip.",
            code="no_clip_at_time",
        )
    return float(mapped), float(mapped)


def _click_check_hires(
    project: EpisodeProject,
    track_id: str,
    points: SplicePoints,
    *,
    side_sec: float = 0.02,
    blend: JoinBlendSpec | None = None,
) -> float | None:
    return _score_single_highrate_window(
        track_audio_path(project, track_id), points, side_sec=side_sec, blend=blend
    )


_CLICK_RATE = 48000


def _splice_window(
    left: np.ndarray,
    right: np.ndarray,
    *,
    side_sec: float,
    blend: JoinBlendSpec | None = None,
) -> np.ndarray:
    """The audio a render abuts: ``side_sec`` before the left edge, then after the right."""
    return splice_window_hires(left, right, side_sec=side_sec, sample_rate=_CLICK_RATE, blend=blend)


def _score_single_highrate_window(
    path: Path,
    points: SplicePoints,
    *,
    side_sec: float,
    blend: JoinBlendSpec | None = None,
) -> float | None:
    from podcast_mcp.engines.align import load_mono_window

    try:
        left = load_mono_window(
            path,
            start_sec=max(0.0, points[0] - side_sec),
            duration_sec=side_sec,
            sample_rate=_CLICK_RATE,
        )
        right = load_mono_window(
            path, start_sec=max(0.0, points[1]), duration_sec=side_sec, sample_rate=_CLICK_RATE
        )
    except Exception:  # pragma: no cover - decode failures
        _LOG.debug("High-rate click window decode failed for %s", path, exc_info=True)
        return None
    return score_hires_pair(left, right, side_sec=side_sec, sample_rate=_CLICK_RATE, blend=blend)


def _click_spike_from_window(win: np.ndarray) -> float | None:
    if win.size < 64:  # pragma: no cover
        return None
    d2 = np.diff(np.diff(win.astype(np.float64)))
    local = float(np.sqrt(np.mean(win.astype(np.float64) ** 2)) + 1e-8)
    return float(np.max(np.abs(d2))) / local


@contextmanager
def _highrate_click_scorer(
    path: Path,
    *,
    source_joins: Sequence[SplicePoints] = (),
    side_sec: float = 0.02,
    blends: dict[SplicePoints, JoinBlendSpec] | None = None,
    join_blends: Sequence[JoinBlendSpec] | None = None,
) -> Iterator[Callable[..., float | None]]:
    """Keep one bounded WAV reader or batch seeked windows for a join sweep."""
    blend_map = blends or {}
    with ExitStack() as stack:
        try:
            reader = stack.enter_context(open_wav(path))
        except (OSError, wave.Error):
            reader = None
        if reader is not None:
            probe, _ = read_open_wav_mono_window(
                reader, start_sec=0.0, duration_sec=0.001, out_rate=48000
            )
            if probe.size:

                def score_wav(
                    points: SplicePoints, blend: JoinBlendSpec | None = None
                ) -> float | None:
                    try:
                        left, _ = read_open_wav_mono_window(
                            reader,
                            start_sec=max(0.0, points[0] - side_sec),
                            duration_sec=side_sec,
                            out_rate=_CLICK_RATE,
                        )
                        right, _ = read_open_wav_mono_window(
                            reader,
                            start_sec=max(0.0, points[1]),
                            duration_sec=side_sec,
                            out_rate=_CLICK_RATE,
                        )
                    except (OSError, ValueError, wave.Error):
                        return None
                    resolved_blend = blend if blend is not None else blend_map.get(points)
                    return score_hires_pair(
                        left,
                        right,
                        side_sec=side_sec,
                        sample_rate=_CLICK_RATE,
                        blend=resolved_blend,
                    )

                yield score_wav
                return

    # Unsupported containers use one seek per join side. Keep only a small batch
    # of short outputs at a time, never a decoded copy of the full recording.
    pair_scores = (
        _score_highrate_batch_items(
            path, list(zip(source_joins, join_blends, strict=True)), side_sec=side_sec
        )
        if join_blends is not None
        else {}
    )
    scores = (
        {}
        if join_blends is not None
        else _score_highrate_batches(path, source_joins, side_sec=side_sec, blends=blend_map)
    )

    def score_seeked(points: SplicePoints, blend: JoinBlendSpec | None = None) -> float | None:
        if blend is not None and (points, blend) in pair_scores:
            return pair_scores[(points, blend)]
        if points in scores:
            return scores[points]
        resolved = blend if blend is not None else blend_map.get(points)
        kw = {"blend": resolved} if resolved is not None and resolved.active else {}
        return _score_single_highrate_window(path, points, side_sec=side_sec, **kw)

    yield score_seeked


def _score_highrate_batch_items(
    path: Path,
    items: Sequence[tuple[SplicePoints, JoinBlendSpec | None]],
    *,
    side_sec: float,
) -> dict[tuple[SplicePoints, JoinBlendSpec | None], float | None]:
    """One ffmpeg run per batch of ``(points, blend)`` joins, two seeked side windows per join."""
    scores: dict[tuple[SplicePoints, JoinBlendSpec | None], float | None] = {}
    for offset in range(0, len(items), _CLICK_BATCH_SIZE):
        batch = items[offset : offset + _CLICK_BATCH_SIZE]
        try:
            with tempfile.TemporaryDirectory(prefix="join-click-") as temp:
                outputs = [
                    (Path(temp) / f"{i}_left.f32le", Path(temp) / f"{i}_right.f32le")
                    for i in range(len(batch))
                ]
                command = [resolve_ffmpeg(), "-v", "error", "-y"]
                lead_sec = audio_start_sec(path)
                seeks = [
                    MediaSeek.at(max(0.0, start), lead_sec=lead_sec)
                    for (left_end, right_start), _ in batch
                    for start in (left_end - side_sec, right_start)
                ]
                for seek in seeks:
                    command.extend([*seek.input_args(), "-i", str(path)])
                for i, (left_out, right_out) in enumerate(outputs):
                    for k, output in ((2 * i, left_out), (2 * i + 1, right_out)):
                        command.extend(
                            [
                                "-map",
                                f"{k}:a:0",
                                *seeks[k].output_args(max(0.1, side_sec)),
                                "-ac",
                                "1",
                                "-ar",
                                str(_CLICK_RATE),
                                "-f",
                                "f32le",
                                str(output),
                            ]
                        )
                run(command, stderr=DEVNULL, check=True)
                for key, (left_out, right_out) in zip(batch, outputs, strict=True):
                    left = np.fromfile(left_out, dtype=np.float32)
                    right = np.fromfile(right_out, dtype=np.float32)
                    scores[key] = score_hires_pair(
                        left, right, side_sec=side_sec, sample_rate=_CLICK_RATE, blend=key[1]
                    )
        except Exception as exc:
            _LOG.debug("high-rate click batch failed for %s at offset %d: %s", path, offset, exc)
            for join, blend in batch:
                kw = {"blend": blend} if blend is not None and blend.active else {}
                scores[(join, blend)] = _score_single_highrate_window(
                    path, join, side_sec=side_sec, **kw
                )
    return scores


def _score_highrate_batches(
    path: Path,
    source_joins: Sequence[SplicePoints],
    *,
    side_sec: float,
    blends: dict[SplicePoints, JoinBlendSpec] | None = None,
) -> dict[SplicePoints, float | None]:
    """One ffmpeg run per batch of joins, two seeked side windows per join."""
    blend_map = blends or {}
    items = [(pts, blend_map.get(pts)) for pts in source_joins]
    return {
        pts: val
        for (pts, _), val in _score_highrate_batch_items(path, items, side_sec=side_sec).items()
    }


def _maybe_ranker(
    report: JoinContinuityReport, *, artifacts_dir: Path | None = None
) -> JoinContinuityReport:
    try:
        from pathlib import Path as _Path

        from podcast_mcp.edits.join_ranker import apply_ranker_to_report, default_ranker_path

        path = default_ranker_path(artifacts_dir) if artifacts_dir else None
        if path is None or not _Path(path).is_file():
            return report
        return apply_ranker_to_report(report, model_path=_Path(path))
    except Exception:  # pragma: no cover
        _LOG.debug("Join ranker failed; keeping heuristic score", exc_info=True)
        return report


def _finalize(
    *,
    track_id: str,
    mode: str,
    join_sec: float,
    timebase: str,
    risk: float,
    hits: list[DetectorHit],
    samples: np.ndarray,
    cfg: JoinContinuityConfig,
    extra_reasons: list[str] | None = None,
    artifacts_dir: Path | None = None,
    natural_p95: float | None = None,
    baseline_ready: bool = False,
) -> JoinContinuityReport:
    reasons: list[str] = list(extra_reasons or [])
    risk, calibrated, natural = _apply_calibration(
        risk, reasons, samples, cfg, natural_p95=natural_p95, baseline_ready=baseline_ready
    )
    verdict, vreasons, risk = _verdict(risk, cfg, hits)
    reasons.extend(vreasons)
    for h in hits:
        if h.score >= 0.65:
            reasons.append(f"{h.name}={h.score:.2f}")
    report = JoinContinuityReport(
        track_id=track_id,
        mode=mode,
        join_sec=float(join_sec),
        timebase=timebase,
        risk=risk,
        invisibility=_clamp01(1.0 - risk),
        verdict=verdict,
        reasons=reasons,
        detectors=hits,
        calibrated=calibrated,
        natural_p95=natural,
        side_sec=cfg.side_sec,
        disclaimer=_DISCLAIMER,
    )
    return _maybe_ranker(report, artifacts_dir=artifacts_dir)


def assess_existing_join(
    project: EpisodeProject,
    track_id: str,
    join_sec: float,
    *,
    timebase: Literal["source", "timeline"] = "timeline",
    config: JoinContinuityConfig | None = None,
    defaults: EffectiveConfig,
) -> JoinContinuityReport:
    return _assess_existing_join(
        project, track_id, join_sec, timebase=timebase, config=config, defaults=defaults
    )


def _assess_existing_join(
    project: EpisodeProject,
    track_id: str,
    join_sec: float,
    *,
    timebase: Literal["source", "timeline"],
    config: JoinContinuityConfig | None,
    defaults: EffectiveConfig,
    samples: np.ndarray | None = None,
    natural_p95: float | None = None,
    baseline_ready: bool = False,
    timeline: SessionTimeline | None = None,
    points: SplicePoints | None = None,
    click_score: Callable[..., float | None] | None = None,
) -> JoinContinuityReport:
    cfg = config or JoinContinuityConfig.from_defaults(defaults)
    if samples is None:
        samples = _resolve_source_samples(project, track_id, cfg.sample_rate)
        cfg = cfg.at_levels(track_level_profile(project, track_id))
    if points is None:
        points = _splice_points(project, track_id, join_sec, timebase=timebase, timeline=timeline)
    blend = join_blend_for_clips(project, track_id, join_sec, timebase=timebase)
    left_i, right_i = _splice_indices(points, cfg.sample_rate)
    worst = _worst_placement(samples, cfg.sample_rate, left_i, right_i, cfg, blend=blend)
    reasons = worst.reasons(cfg, cfg.sample_rate)
    risk, hits = worst.risk, worst.hits
    if worst.inaudible:
        return _finalize(
            track_id=track_id,
            mode="existing_join",
            join_sec=float(join_sec),
            timebase=timebase,
            risk=risk,
            hits=hits,
            samples=samples,
            cfg=cfg,
            extra_reasons=reasons,
            artifacts_dir=project.artifacts_dir(),
            natural_p95=natural_p95,
            baseline_ready=baseline_ready,
        )
    spike = (
        click_score(points, blend)
        if click_score is not None
        else _click_check_hires(project, track_id, points, blend=blend)
    )
    if spike is not None and spike > 12.0:  # pragma: no branch
        hits.append(
            DetectorHit(
                "click_hires",
                _clamp01(spike / 24.0),
                cfg.weight_click,
                {"spike_over_rms": round(spike, 4)},
            )
        )
        wsum = sum(h.weight for h in hits) or 1.0
        risk = sum(h.score * h.weight for h in hits) / wsum
    return _finalize(
        track_id=track_id,
        mode="existing_join",
        join_sec=float(join_sec),
        timebase=timebase,
        risk=risk,
        hits=hits,
        samples=samples,
        cfg=cfg,
        extra_reasons=reasons,
        artifacts_dir=project.artifacts_dir(),
        natural_p95=natural_p95,
        baseline_ready=baseline_ready,
    )


def assess_project_joins(
    project: EpisodeProject,
    *,
    track_id: str | None = None,
    config: JoinContinuityConfig | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    cfg = config or JoinContinuityConfig.from_defaults(defaults)
    tids = [track_id] if track_id else dialogue_track_ids(project)
    reports: list[dict[str, Any]] = []
    worst: dict[str, Any] | None = None
    timeline = SessionTimeline(project)
    for tid in tids:
        joins = splice_joins(clips_for_track(project, tid))
        if not joins:
            continue
        samples = _resolve_source_samples(project, tid, cfg.sample_rate)
        track_cfg = cfg.at_levels(track_level_profile(project, tid))
        natural_p95 = (
            _natural_baseline_p95(samples, cfg.sample_rate, track_cfg) if cfg.calibrate else None
        )
        source_joins: list[SplicePoints] = [
            (float(prev.source_end), float(cur.source_start)) for prev, cur in joins
        ]
        join_blends = [JoinBlendSpec.from_clips(prev, cur) for prev, cur in joins]
        crossings = find_speech_crossings(
            project,
            tid,
            joins,
            samples=samples,
            sample_rate=cfg.sample_rate,
            voice_floor_db=track_cfg.voice_floor_db,
        )
        with _highrate_click_scorer(
            track_audio_path(project, tid), source_joins=source_joins, join_blends=join_blends
        ) as click_score:
            for (_prev, cur), points in zip(joins, source_joins, strict=True):
                join_t = float(cur.timeline_start)
                rep = _assess_existing_join(
                    project,
                    tid,
                    join_t,
                    timebase="timeline",
                    config=track_cfg,
                    defaults=defaults,
                    samples=samples,
                    natural_p95=natural_p95,
                    baseline_ready=True,
                    timeline=timeline,
                    points=points,
                    click_score=click_score,
                )
                d = rep.to_dict()
                d["source_gap_sec"] = round(abs(points[1] - points[0]), 4)
                d["speech"] = [
                    c.to_dict() for c in crossings if abs(c.join_timeline_sec - join_t) <= 1e-6
                ]
                # Continuity detectors score the splice's texture; a cut through the
                # track's own voice is a defect whatever they say, so such a row never passes.
                if d["speech"] and d["verdict"] == "pass":
                    d["verdict"] = "review"
                    d["reasons"] = [
                        *d["reasons"],
                        "voiced speech cut through this join (see speech); never a pass",
                    ]
                reports.append(d)
                if worst is None or d["risk"] > worst["risk"]:
                    worst = d
    fails = [r for r in reports if r["verdict"] == "fail"]
    reviews = [r for r in reports if r["verdict"] == "review"]
    return {
        "join_count": len(reports),
        "fail_count": len(fails),
        "review_count": len(reviews),
        "pass_count": len(reports) - len(fails) - len(reviews),
        "speech_cross_count": sum(len(r["speech"]) for r in reports),
        "worst": worst,
        "joins": reports,
        "disclaimer": _DISCLAIMER,
    }
