"""Mastering plan: two-pass loudnorm, or static gain into a true-peak-safe limiter."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

# The limiter sits this far under the true-peak ceiling: room for the final trim
# to make up the loudness the limiter took without crossing the ceiling.
LIMITER_MARGIN_DB = 0.5
# Limiter renders before the final trim: the first at the planned gain, then one
# re-drive per shortfall the trim cannot make up under the ceiling.
LIMITER_MAX_RENDERS = 3
# alimiter limits sample peaks; at 4x the rate they track ebur128's true peak.
LIMITER_OVERSAMPLE = 4
LIMITER_ATTACK_MS = 5.0
LIMITER_RELEASE_MS = 150.0
# ebur128 prints the true peak to one decimal, so the printed value can sit up to
# half that under the real peak. The trim keeps this much extra headroom.
TRUE_PEAK_PRINT_ROUNDING_DB = 0.05
SCREEN_PEAK_SLACK_DB = 0.05
# Upper LRA ceiling for two-pass linear loudnorm (matches pipeline/meta.py master.lra).
MAX_LOUDNORM_LRA = 20.0
# ebur128's absolute gate floor and its 400 ms momentary block: a premix at or
# under the floor, or shorter than a block, has no integrated loudness to plan from.
LOUDNESS_GATE_FLOOR_LUFS = -70.0
LOUDNESS_GATE_SEC = 0.4


@dataclass(frozen=True)
class LoudnormPlan:
    """Two-pass loudnorm. Linear when the gain fits under the ceiling; two-pass raises
    effective ``LRA`` up to ``MAX_LOUDNORM_LRA`` so natural multi-guest range stays linear,
    and loudnorm still falls back to dynamic when the premix LRA exceeds that ceiling."""

    # False: the premix has no usable pass-1 stats, so loudnorm measures it itself.
    two_pass: bool
    kind: ClassVar[str] = "loudnorm"


@dataclass(frozen=True)
class LimiterPlan:
    """Static ``gain_db`` (what linear loudnorm would apply), a true-peak-safe
    limiter under the ceiling, then a trim onto the target loudness."""

    gain_db: float
    kind: ClassVar[str] = "limit"


MasterPlan = LoudnormPlan | LimiterPlan


def plan_master(
    stats: dict[str, float] | None,
    *,
    integrated_lufs: float,
    true_peak_db: float,
    duration_sec: float,
) -> MasterPlan:
    """Pick the mastering plan from the premix's pass-1 ebur128 stats.

    Linear loudnorm applies ``integrated_lufs - input_i`` to every sample, so it
    can only reach the target when the premix true peak plus that gain stays at
    or under ``true_peak_db``. Past that, loudnorm would fall back to dynamic
    mode and under-shoot, so the plan limits the peaks instead. Stats that are
    missing, at the gating floor, or from a premix shorter than the gate would
    plan an absurd gain; those keep single-pass loudnorm.
    """
    if (
        stats is None
        or stats["input_i"] <= LOUDNESS_GATE_FLOOR_LUFS
        or (duration_sec < LOUDNESS_GATE_SEC)
    ):
        return LoudnormPlan(two_pass=False)
    gain_db = round(integrated_lufs - stats["input_i"], 2)
    if round(stats["input_tp"] + gain_db, 2) <= true_peak_db:
        return LoudnormPlan(two_pass=True)
    return LimiterPlan(gain_db)


def effective_loudnorm_lra(configured_lra: float, input_lra: float | None) -> float:
    """Effective LRA target for two-pass linear loudnorm.

    Raises ``LRA`` up to ``max(configured_lra, MAX_LOUDNORM_LRA)`` so natural multi-guest
    dynamics (11-20 LU) stay in linear mode instead of silently falling back to dynamic
    compression, while capping pathological >20 LU inputs.
    """
    if input_lra is None or not math.isfinite(input_lra) or input_lra <= 0.0:
        return configured_lra
    cap = max(configured_lra, MAX_LOUDNORM_LRA)
    return min(cap, max(configured_lra, float(math.ceil(input_lra))))


def safety_limiter_af(limit_db: float, sample_rate: int) -> str:
    """alimiter at ``limit_db`` on 4x-oversampled audio, back to ``sample_rate``.

    ``level=disabled`` keeps alimiter from normalizing its output back up to 0 dBFS;
    ``latency=1`` removes its lookahead delay so the output stays sample-aligned.
    """
    limit = 10 ** (limit_db / 20)
    return (
        f"aresample={sample_rate * LIMITER_OVERSAMPLE},"
        f"alimiter=limit={limit:.6f}:attack={LIMITER_ATTACK_MS}:release={LIMITER_RELEASE_MS}"
        ":level=disabled:latency=1,"
        f"aresample={sample_rate}"
    )


def limiter_af(drive_db: float, limit_db: float, sample_rate: int) -> str:
    """Gain, then alimiter at ``limit_db`` on 4x-oversampled audio, back to ``sample_rate``."""
    return f"volume={drive_db}dB,{safety_limiter_af(limit_db, sample_rate)}"


@dataclass(frozen=True)
class LimiterReport:
    """What the limiter plan did, for ``master_qc.json``."""

    gain_db: float  # planned gain: target minus premix integrated loudness
    drive_db: float  # gain into the limiter after re-drives
    limit_db: float  # limiter ceiling (true-peak ceiling minus LIMITER_MARGIN_DB)
    renders: int  # limiter renders run
    converged: bool  # the trim reached the target loudness under the ceiling
    trim_db: float  # gain after the limiter, onto the target loudness
    peak_reduction_db: float  # gain reduction on the loudest true peak
    loudness_reduction_lu: float  # integrated loudness the limiter took (average reduction)


@dataclass(frozen=True)
class MasterResult:
    path: Path
    plan: MasterPlan
    # The premix's pass-1 stats (None when ebur128 could not measure them).
    input_stats: dict[str, float] | None
    # "linear" | "dynamic" from loudnorm's JSON; None for the limiter plan or no JSON.
    normalization_type: str | None
    limiter: LimiterReport | None


@dataclass(frozen=True)
class MasterTarget:
    """The ``master.*`` settings that change the mastered audio.

    Everything ``FFmpegEngine.master_loudness`` is called with. The cached master's
    fingerprint covers these, so a change re-masters; the QC tolerances
    (``MasterQcLimits``) only judge the result and are not part of it.
    """

    integrated_lufs: float = -16.0
    true_peak_db: float = -1.5
    lra: float = 11.0

    @classmethod
    def from_defaults(cls, defaults: Mapping[str, Any]) -> MasterTarget:
        cfg = defaults.get("master") or {}
        base = cls()
        return cls(
            float(cfg.get("integrated_lufs", base.integrated_lufs)),
            float(cfg.get("true_peak_db", base.true_peak_db)),
            float(cfg.get("lra", base.lra)),
        )

    def to_json(self) -> str:
        return json.dumps(self.__dict__, sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_json(cls, raw: str) -> MasterTarget | None:
        """The target ``to_json`` wrote, or None for text that is not one."""
        try:
            data = json.loads(raw)
            return cls(**{k: float(data[k]) for k in cls.__dataclass_fields__})
        except (ValueError, KeyError, TypeError):
            return None


@dataclass(frozen=True)
class MasterQcLimits:
    """How far the measured master may sit from its target before QC flags it."""

    lufs_tolerance_lu: float = 0.5
    true_peak_tolerance_db: float = 0.3

    @classmethod
    def from_defaults(cls, defaults: Mapping[str, Any]) -> MasterQcLimits:
        cfg = defaults.get("master") or {}
        base = cls()
        return cls(
            float(cfg.get("qc_lufs_tolerance_lu", base.lufs_tolerance_lu)),
            float(cfg.get("qc_true_peak_tolerance_db", base.true_peak_tolerance_db)),
        )


DYNAMIC_FALLBACK_ISSUE = "Loudnorm fell back to dynamic mode instead of linear gain"


def master_qc_issues(
    measured: Mapping[str, float | None],
    target: MasterTarget,
    limits: MasterQcLimits,
    limiter: Mapping[str, Any] | None,
    *,
    normalization_type: str | None = None,
    plan: str | None = None,
) -> list[str]:
    """What is wrong with a measured master: loudness off target, peak over ceiling, or dynamic fallback.

    ``limiter`` is the ``LimiterReport`` as ``master_qc.json`` stores it (a dict), so the
    verdict can be re-derived from a stored report when only the limits changed.
    """
    issues: list[str] = []
    integrated = measured.get("integrated_lufs")
    if (
        integrated is not None
        and abs(integrated - target.integrated_lufs) > limits.lufs_tolerance_lu
    ):
        if limiter is not None and not limiter["converged"]:
            issues.append(
                f"Limiter did not converge after {limiter['renders']} renders "
                f"({integrated} LUFS, target {target.integrated_lufs})"
            )
        else:
            issues.append(
                f"Integrated loudness {integrated} LUFS misses "
                f"target {target.integrated_lufs} by more than {limits.lufs_tolerance_lu} LU"
            )
    true_peak = measured.get("true_peak_db")
    if true_peak is not None and true_peak > target.true_peak_db + limits.true_peak_tolerance_db:
        issues.append(
            f"True peak {true_peak} dBTP exceeds target {target.true_peak_db} "
            f"by more than {limits.true_peak_tolerance_db} dB"
        )
    if normalization_type == "dynamic" and plan in (None, LoudnormPlan.kind):
        issues.append(DYNAMIC_FALLBACK_ISSUE)
    return issues
