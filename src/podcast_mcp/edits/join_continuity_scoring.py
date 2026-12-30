"""Pure sample-level splice scoring, data models, and verdict helpers for join continuity."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, replace
from typing import Any, Literal

import numpy as np

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.audio_cache import WAVEFORM_SAMPLE_RATE
from podcast_mcp.edits.join_cost_spectral import (
    SpectralJoinDetector,
    SpectralSide,
    SpliceSideFeatures,
    measure_splice_side_features,
)
from podcast_mcp.edits.join_detectors import DetectorHit
from podcast_mcp.edits.join_splice_dsp import (
    JoinBlendSpec,
    measure_click_spike,
    resolve_noise_floor_hit,
    score_pad_transition,
)
from podcast_mcp.edits.recording_slices import Samples
from podcast_mcp.engines.level_profile import LevelProfile
from podcast_mcp.util.dsp import clamp01, linear_rms, rms_db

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


@dataclass(frozen=True)
class JoinTarget:
    """Identity metadata for a scored splice."""

    track_id: str
    mode: str
    join_sec: float
    timebase: str


@dataclass(frozen=True)
class JoinBaseline:
    """Optional precomputed track-local natural baseline for calibration."""

    natural_p95: float | None = None
    ready: bool = False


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


_clamp01 = clamp01


def _rms(x: np.ndarray) -> float:
    if x.size == 0:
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
    if right_f.onset_early_db is None:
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


def _level_jump_hit(
    left_f: SpliceSideFeatures, right_f: SpliceSideFeatures, config: JoinContinuityConfig
) -> DetectorHit:
    pre_db, post_db = left_f.edge_db, right_f.edge_db
    jump = abs(post_db - pre_db)
    return DetectorHit(
        "level_jump",
        _clamp01(jump / 12.0),
        config.weight_level,
        {"jump_db": round(jump, 3), "pre_db": round(pre_db, 2), "post_db": round(post_db, 2)},
    )


def _spectral_flux_hit(
    left_f: SpliceSideFeatures, right_f: SpliceSideFeatures, config: JoinContinuityConfig
) -> DetectorHit:
    if left_f.flux_mag is None or right_f.flux_mag is None:
        return DetectorHit("spectral_flux", 0.5, config.weight_spectral_flux, {"error": "short"})
    flux = float(
        np.linalg.norm(right_f.flux_mag - left_f.flux_mag)
        / (left_f.flux_norm + right_f.flux_norm + 1e-9)
    )
    return DetectorHit(
        "spectral_flux",
        _clamp01(flux * 1.8),
        config.weight_spectral_flux,
        {"flux": round(flux, 4)},
    )


def _spectral_join_hits(
    left: np.ndarray,
    right: np.ndarray,
    sample_rate: int,
    config: JoinContinuityConfig,
    spectral_pair: tuple[SpectralSide, SpectralSide],
) -> list[DetectorHit]:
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
    return spectral.detect(sides=spectral_pair)


def _f0_jump_hit(
    left_f: SpliceSideFeatures, right_f: SpliceSideFeatures, config: JoinContinuityConfig
) -> DetectorHit:
    f0_l, f0_r = left_f.f0, right_f.f0
    if f0_l and f0_r:
        ratio = max(f0_l, f0_r) / (min(f0_l, f0_r) + 1e-9)
        return DetectorHit(
            "f0_jump",
            _clamp01((ratio - 1.0) / 0.5),
            config.weight_f0,
            {"f0_left": round(f0_l, 1), "f0_right": round(f0_r, 1), "ratio": round(ratio, 3)},
        )
    return DetectorHit(
        "f0_jump",
        0.0,
        config.weight_f0 * 0.25,
        {"f0_left": f0_l, "f0_right": f0_r, "voiced": False},
    )


def _bicoherence_hit(
    left_f: SpliceSideFeatures, right_f: SpliceSideFeatures, config: JoinContinuityConfig
) -> DetectorHit:
    bic = (
        _clamp01(1.0 - float(np.dot(left_f.bic_unit, right_f.bic_unit)))
        if left_f.bic_unit is not None and right_f.bic_unit is not None
        else 0.3
    )
    return DetectorHit(
        "bicoherence_proxy", bic, config.weight_bicoherence, {"score": round(bic, 4)}
    )


def _late_energy_hit(right_f: SpliceSideFeatures, config: JoinContinuityConfig) -> DetectorHit:
    late = right_f.late_energy
    return DetectorHit(
        "late_energy_ratio", late, config.weight_late_energy, {"score": round(late, 4)}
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

    blend = _blend if _blend is not None else JoinBlendSpec.from_fade(fade_ms, join_in_mode)
    if blend.is_pad_transition:
        return score_pad_transition(
            left, right, sample_rate=sample_rate, config=config, blend=blend
        )

    left_f, right_f = (
        _splice_sides
        if _splice_sides is not None
        else (
            measure_splice_side_features(left, sample_rate=sample_rate, from_end=True),
            measure_splice_side_features(right, sample_rate=sample_rate, from_end=False),
        )
    )
    hits: list[DetectorHit] = []
    click = _click_hit(left, right, config, sample_rate=sample_rate, blend=blend)
    if click is not None:
        hits.append(click)
    hits.append(_level_jump_hit(left_f, right_f, config))
    hits.append(_spectral_flux_hit(left_f, right_f, config))
    spectral_pair = (
        _spectral_sides if _spectral_sides is not None else (left_f.spectral, right_f.spectral)
    )
    hits.extend(_spectral_join_hits(left, right, sample_rate, config, spectral_pair))
    hits.append(resolve_noise_floor_hit(left_f.floor_db, right_f.floor_db, config))
    hits.append(_f0_jump_hit(left_f, right_f, config))
    hits.append(_onset_hit(right_f, config))
    hits.append(_bicoherence_hit(left_f, right_f, config))
    hits.append(_late_energy_hit(right_f, config))

    audibility = _spectral_audibility(left_f.full_db, right_f.full_db, config)
    if audibility < 1.0:
        hits = [
            replace(h, weight=h.weight * audibility) if h.name in _SHAPE_DETECTORS else h
            for h in hits
        ]
    wsum = sum(h.weight for h in hits) or 1.0
    risk = sum(h.score * h.weight for h in hits) / wsum
    return float(risk), hits


def _spectral_audibility(left_db: float, right_db: float, cfg: JoinContinuityConfig) -> float:
    if cfg.spectral_audibility_db <= 0:
        return 1.0
    return _clamp01((max(left_db, right_db) - cfg.inaudible_floor_db) / cfg.spectral_audibility_db)


def _inaudible_splice(
    left: np.ndarray, right: np.ndarray, cfg: JoinContinuityConfig
) -> DetectorHit | None:
    """The one hit for a splice whose two sides are both below ``inaudible_floor_db``."""
    if left.size < 8 or right.size < 8:
        return None
    left_db, right_db = rms_db(left), rms_db(right)
    if left_db >= cfg.inaudible_floor_db or right_db >= cfg.inaudible_floor_db:
        return None
    detail = {
        "left_db": round(left_db, 1),
        "right_db": round(right_db, 1),
        "floor_db": cfg.inaudible_floor_db,
    }
    return DetectorHit("inaudible_splice", 0.0, 1.0, detail)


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


def _edge_shifts(cfg: JoinContinuityConfig, sr: int) -> tuple[int, ...]:
    tol = round(cfg.edge_tolerance_ms * sr / 1000.0)
    return (0, -tol, tol) if tol > 0 else (0,)


def _sides(
    samples: Samples,
    left_i: int,
    right_i: int,
    side: int,
    *,
    right_samples: Samples | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    rs = samples if right_samples is None else right_samples
    left_i, right_i = max(0, left_i), max(0, right_i)
    return samples[max(0, left_i - side) : left_i], rs[right_i : right_i + side]
