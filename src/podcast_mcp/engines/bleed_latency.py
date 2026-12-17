"""Per-track recording latency solved from the bleed each voice leaves on other mics.

Each track's audio reaches the session clock after its own capture/network latency
``o_t``. A voice ``s`` copied onto mic ``m`` shows up there at ``o_m`` plus the path
delay ``d >= 0`` of the copy (room, loudspeaker, monitoring); on its own track at
``o_s``. So the envelope lag of ``s``'s direct track behind its copy on ``m`` measures
``o_s - o_m - d``. Every measurable ordered pair is one equation; the reference track
is ``o = 0``; weighted least squares gives one latency per track and a residual per
pair.

Direction decides confidence. A direct track that trails its own copy (lag > 0) can
only be latency, because a path delay makes the copy later, never earlier. A copy that
arrives after the direct sound fits a loudspeaker or monitoring path as well as
latency, and several mics agreeing does not separate them: a remote voice played into
two rooms arrives late on both by the same network delay. So a lane is applied only on
pairs that latency alone explains; a lane solved only through later copies is proposed.

Times are seconds on the session clock, where each lane sits before the caller's
planned moves (``measure_bleed_latency(moved=...)``).
"""

from __future__ import annotations

import collections
import itertools
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from typing import Any, Literal, NamedTuple

import numpy as np

from podcast_mcp.engines.bleed_echo import overlap_normalized_ncc
from podcast_mcp.engines.envelope_lag import LEVEL_FLOOR_DB, PEER_OPEN_DB, envelope_lag

FRAME_SEC = 0.03
HOP_SEC = 0.005
MAX_LAG_SEC = 0.5
COARSE_STRIDE = 10
MAX_COARSE_LAG_SEC = 15.0
COARSE_MIN_CORRELATION = 0.25
COARSE_MIN_Z_SCORE = 3.5
_MIN_COARSE_BLOCKS = 200
_MIN_COARSE_QUIET_BLOCKS = 40
WINDOW_SEC = 30.0
DOMINANCE_DB = 6.0
MIN_WINDOW_FRAMES = 100
MIN_SUPPORTED_WINDOWS = 5
MIN_LEVEL_WINDOWS = 10
MIN_INLIER_SHARE = 0.6
# Window lags within this of a pair's median are inliers; a solved pair residual beyond
# it is a conflict; a trend moving more than this across the episode is drift. On the
# lab tape honest windows spread with MAD 7.5 ms (sigma ~11 ms), so 40 ms keeps them
# while rejecting wrong-syllable peaks (+380..+500 ms). 40 ms is also about where a
# quiet delayed copy stops fusing with the direct sound and starts to read as an echo.
TOLERANCE_SEC = 0.04
# A latency, or a move from the current placement, within this is measurement noise.
# Window lags spread with sigma ~11 ms on the lab, so the median of the 5 windows a pair
# needs has a standard error of ~6 ms (1.25 * 11 / sqrt(5)); 20 ms is three of those,
# and four envelope hops. Re-measuring an aligned lane moves its estimate by a hop or
# less (2.5 ms on the lab), well inside it.
DEADBAND_SEC = 0.02
# Clean linear crystal-oscillator clock drift (50-150 ppm typical, up to 300 ppm worst-case
# consumer codec) stays modelable and solvable; steeper rates (e.g. 500 ppm runaway clock)
# or erratic non-linear wandering are flagged as unmodelable drift.
MAX_LINEAR_DRIFT_RATE = 300e-6
MIN_LEVEL_DRIFT_RATE = 20e-6

PairReason = Literal["consistent", "no_bleed", "scattered", "drifting"]
TrackReason = Literal[
    "reference", "aligned", "no_bleed_evidence", "latency", "copy_later", "conflict", "drifting"
]
Decision = Literal["keep", "apply", "propose", "flag"]

DECISIONS: dict[TrackReason, Decision] = {
    "reference": "keep",
    "aligned": "keep",
    "no_bleed_evidence": "keep",
    "latency": "apply",
    "copy_later": "propose",
    "conflict": "flag",
    "drifting": "flag",
}


@dataclass(frozen=True)
class LatencySettings:
    """``align.bleed_lag_tolerance_sec`` / ``align.bleed_lag_deadband_sec``."""

    tolerance_sec: float = TOLERANCE_SEC
    deadband_sec: float = DEADBAND_SEC


DEFAULT_SETTINGS = LatencySettings()


@dataclass(frozen=True)
class PairLag:
    """How far ``source``'s direct track trails its copy on ``mic`` (negative: it leads)."""

    source_track_id: str
    mic_track_id: str
    lag_sec: float | None
    supported_windows: int
    inlier_windows: int
    spread_sec: float | None
    trend_sec: float | None
    reason: PairReason
    residual_sec: float | None = None
    drift_rate_sec_per_sec: float | None = None
    # The pair's lag line at session second 0 (window centres): ``lag(t) = intercept + rate * t``.
    intercept_sec: float | None = None
    stepped: bool = False
    steps_only: bool = False


@dataclass(frozen=True)
class TrackLatency:
    """Latency behind the reference; positive means the track plays late.

    ``pairs`` counts the solved pairs touching the lane. With a drift rate, the lane's
    latency line plays ``latency_at_zero_sec + line_rate_sec_per_sec * t`` late at session
    second ``t``, both solved from the pairs its ``latency_sec`` was solved from.
    """

    track_id: str
    latency_sec: float | None
    reason: TrackReason
    pairs: int = 0
    drift_rate_sec_per_sec: float | None = None
    latency_at_zero_sec: float | None = None
    line_rate_sec_per_sec: float | None = None
    stepped: bool = False

    @property
    def decision(self) -> Decision:
        return DECISIONS[self.reason]

    def note(self) -> str:
        """Why the lane got its decision, for the host."""
        ms = abs(self.latency_sec or 0.0) * 1000
        if self.reason == "latency":
            way = "late" if (self.latency_sec or 0.0) > 0 else "early"
            return f"plays {ms:.0f} ms {way}; a direct track trails its copy, which only latency explains"
        if self.reason == "copy_later":
            pairs = f"{self.pairs} pair{'s' if self.pairs != 1 else ''}"
            return (
                f"a copy arrives {ms:.0f} ms after the direct sound on {pairs}; a loudspeaker "
                "or monitoring path looks the same as latency, so not applied"
            )
        return "pairs conflict" if self.reason == "conflict" else self.reason


@dataclass(frozen=True)
class LatencySolution:
    reference_track_id: str
    settings: LatencySettings
    pairs: tuple[PairLag, ...]
    tracks: tuple[TrackLatency, ...]
    levelled: tuple[str, ...] = ()

    def track(self, track_id: str) -> TrackLatency | None:
        return next((t for t in self.tracks if t.track_id == track_id), None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "reference_track_id": self.reference_track_id,
            "tolerance_sec": self.settings.tolerance_sec,
            "deadband_sec": self.settings.deadband_sec,
            "pairs": [asdict(p) for p in self.pairs],
            "tracks": [{**asdict(t), "decision": t.decision} for t in self.tracks],
        }


def _theil_sen(times: np.ndarray, values: np.ndarray, runs: np.ndarray) -> float:
    """Median slope over pairs of points in the same run: a step between runs is not a trend."""
    slopes = [
        (values[j] - values[i]) / (times[j] - times[i])
        for i, j in itertools.combinations(range(times.size), 2)
        if runs[i] == runs[j] and times[j] != times[i]
    ]
    return float(np.median(slopes)) if slopes else 0.0


def _step_runs(lags: np.ndarray, deadband_sec: float) -> np.ndarray:
    """Label sustained lag plateaus separated by steps beyond ``deadband_sec``.

    Transient single-window jitter beyond ``deadband_sec`` does not shatter the series
    into 1-point runs: a new run starts only when both the prior plateau and the new
    plateau hold for at least two consecutive windows within ``deadband_sec`` and their
    levels stay separated beyond ``deadband_sec``.
    """
    n = lags.size
    runs = np.zeros(n, dtype=int)
    if n < 4:
        return runs
    run_id = 0
    run_start = 0
    for k in range(1, n):
        if (
            k - run_start >= 2
            and k + 1 < n
            and abs(lags[k] - lags[k - 1]) > deadband_sec
            and abs(lags[k - 1] - lags[k - 2]) <= deadband_sec
            and abs(lags[k + 1] - lags[k]) <= deadband_sec
            and abs(float(np.median(lags[run_start:k])) - float(np.median(lags[k : k + 2])))
            > deadband_sec
        ):
            run_id += 1
            run_start = k
        runs[k] = run_id
    return runs


def _settled(times: np.ndarray, lags: np.ndarray, tolerance_sec: float) -> np.ndarray:
    """Windows within tolerance of the pair's median, a neighbour, or a consensus linear trend.

    A lane whose latency steps for a long stretch sits away from the median there, but
    each of its windows agrees with its neighbours; a linearly drifting lane with
    ``> 20 ms`` jitter stays within tolerance of its robust Theil-Sen line; a
    wrong-syllable peak agrees with none of them.
    """
    near = np.abs(lags - np.median(lags)) <= tolerance_sec
    steady = np.abs(np.diff(lags)) <= tolerance_sec
    near[1:] |= steady
    near[:-1] |= steady
    if times.size >= MIN_SUPPORTED_WINDOWS:
        slope = _theil_sen(times, lags, np.zeros(times.size, dtype=int))
        intercept = float(np.median(lags - slope * times))
        on_line = np.abs(lags - (intercept + slope * times)) <= tolerance_sec
        if (
            on_line.sum() >= MIN_SUPPORTED_WINDOWS
            and on_line.sum() >= MIN_INLIER_SHARE * times.size
        ):
            return near | on_line
    return near


def _shift_source_envelope(
    source: np.ndarray, count: int, shift_hops: int
) -> tuple[np.ndarray, int, int]:
    """Return ``source`` shifted left by ``shift_hops`` (`shifted[t] = source[t + shift_hops]`)
    and the inclusive/exclusive unpadded index range ``[lo_offset, hi_end]`` on ``[0, count)``."""
    if shift_hops == 0:
        return source[:count], 0, count
    if shift_hops > 0:
        avail = source[shift_hops : shift_hops + count]
        if avail.size < count:
            shifted = np.concatenate([avail, np.full(count - avail.size, LEVEL_FLOOR_DB)])
        else:
            shifted = avail
        hi = min(count, max(0, source.size - shift_hops))
        return shifted, 0, hi
    pad_n = min(-shift_hops, count)
    shifted = np.concatenate([np.full(pad_n, LEVEL_FLOOR_DB), source[: max(0, count - pad_n)]])
    return shifted, pad_n, count


def _fine_window_lags(
    source: np.ndarray,
    mic: np.ndarray,
    *,
    mic_over_source_db: float,
    shift_hops: int = 0,
) -> list[tuple[float, float]]:
    """Measure ``±MAX_LAG_SEC`` window lags against ``source`` shifted by ``shift_hops``."""
    count = min(source.size, mic.size)
    reach = round(MAX_LAG_SEC / HOP_SEC)
    shifted, valid_lo, valid_hi = _shift_source_envelope(source, count, shift_hops)
    first_lo = max(reach, valid_lo + reach)
    first_hi = min(count - reach, valid_hi - reach)
    if first_hi <= first_lo:
        return []
    floor = np.full(reach, LEVEL_FLOOR_DB)
    padded = np.concatenate([floor, shifted, floor])
    near = np.lib.stride_tricks.sliding_window_view(padded, 2 * reach + 1).max(axis=1)
    mask = (near > PEER_OPEN_DB) & (near - mic[:count] >= DOMINANCE_DB + mic_over_source_db)
    step = round(WINDOW_SEC / HOP_SEC)
    rows: list[tuple[float, float]] = []
    for first in range(first_lo, first_hi, step):
        frames = first + np.flatnonzero(mask[first : min(first + step, first_hi)])
        found = envelope_lag(
            mic, shifted, frames, reach=reach, hop_sec=HOP_SEC, min_frames=MIN_WINDOW_FRAMES
        )
        if found is not None and found.supported:
            rows.append((first * HOP_SEC, (found.lag + shift_hops) * HOP_SEC))
    return rows


def _coarse_peak_shift_hops(
    sc: np.ndarray,
    mc: np.ndarray,
    ceiling_db: float,
    *,
    coarse_hop: float,
    limit_sec: float,
) -> int | None:
    mask = (mc < ceiling_db).astype(np.float64)
    if int(np.count_nonzero(mask)) < _MIN_COARSE_QUIET_BLOCKS:
        return None
    lags, scores = overlap_normalized_ncc(
        mc, sc, round(1.0 / coarse_hop), max_lag_sec=limit_sec, mask=mask, signed=True
    )
    if scores.size == 0:
        return None
    best_idx = int(np.argmax(scores))
    peak = float(scores[best_idx])
    if peak < COARSE_MIN_CORRELATION:
        return None
    env_lag_sec = float(-lags[best_idx] * coarse_hop)
    if abs(env_lag_sec) < MAX_LAG_SEC - coarse_hop:
        return None
    excl = max(1, round(MAX_LAG_SEC / coarse_hop))
    bg_mask = np.ones(scores.size, dtype=bool)
    bg_mask[max(0, best_idx - excl) : min(scores.size, best_idx + excl + 1)] = False
    bg = scores[bg_mask]
    bg_std = float(np.std(bg)) if bg.size else 0.0
    z_score = (peak - float(np.mean(bg))) / max(bg_std, 1e-6) if bg.size else 0.0
    if z_score < COARSE_MIN_Z_SCORE:
        return None
    return round(env_lag_sec / HOP_SEC)


def _coarse_bleed_shift_hops(
    source: np.ndarray, mic: np.ndarray, *, mic_over_source_db: float
) -> int | None:
    """Fast FFT coarse lag estimate on ``0.05 s`` envelopes when ``|lag| > MAX_LAG_SEC``."""
    count = min(source.size, mic.size)
    n_blocks = count // COARSE_STRIDE
    if n_blocks < _MIN_COARSE_BLOCKS:
        return None
    coarse_hop = HOP_SEC * COARSE_STRIDE
    limit_sec = min(MAX_COARSE_LAG_SEC, n_blocks * coarse_hop * 0.25)
    if limit_sec < MAX_LAG_SEC:
        return None
    sc = source[: n_blocks * COARSE_STRIDE].reshape(n_blocks, COARSE_STRIDE).mean(axis=1)
    mc = mic[: n_blocks * COARSE_STRIDE].reshape(n_blocks, COARSE_STRIDE).mean(axis=1)
    ceilings = [-DOMINANCE_DB]
    if mic_over_source_db < 0.0:
        # Leave at least 0.5 dB (DOMINANCE_DB / 12) below 0 dB voice level so own-speech peaks stay masked.
        relaxed = min(-(DOMINANCE_DB / 12.0), -DOMINANCE_DB - mic_over_source_db)
        if relaxed > ceilings[0]:
            ceilings.append(relaxed)
    for ceiling_db in ceilings:
        found = _coarse_peak_shift_hops(
            sc, mc, ceiling_db, coarse_hop=coarse_hop, limit_sec=limit_sec
        )
        if found is not None:
            return found
    return None


def measure_pair(
    source: np.ndarray,
    mic: np.ndarray,
    *,
    source_track_id: str,
    mic_track_id: str,
    mic_over_source_db: float,
    tolerance_sec: float = TOLERANCE_SEC,
    deadband_sec: float = DEADBAND_SEC,
    by_level: bool = False,
) -> PairLag:
    """Windowed lag of ``source``'s level envelope behind its copy in ``mic``'s.

    Each envelope is read at its own track's voice level (``LevelProfile.voice_gain``), and
    ``mic_over_source_db`` is the mic's reference level less the source's. Frames count
    where the source is open within reach and out-levels the mic, as recorded, by
    ``DOMINANCE_DB``: the source talks and the mic carries only its copy. The
    neighbourhood maximum keeps that mask the same at every candidate lag. When no bleed
    is found within ``±MAX_LAG_SEC``, a coarse ``50 ms`` envelope sweep up to
    ``±MAX_COARSE_LAG_SEC`` proposes a macro lag verified by the same windowed scorer.
    A window counts when it settles (:func:`_settled`); the lag is their median and drift
    is a trend inside the runs between steps beyond ``deadband_sec``, so a latency that
    steps and holds is not drift.

    ``by_level`` also reads a pair the time-ordered fit calls ``drifting`` by plateau level on
    one drift line (``_drift_levels``) when it has ``MIN_LEVEL_WINDOWS`` inlier windows (a
    thinner pair stays ``drifting`` and is dropped). A real drift (over the tolerance across
    the span, 20 ppm or more) is ``stepped`` when two levels hold ``MIN_SUPPORTED_WINDOWS``
    windows each, over the tolerance apart; anything else is ``steps_only`` and stays ``drifting``.
    """
    rows = _fine_window_lags(source, mic, mic_over_source_db=mic_over_source_db)
    if len(rows) < MIN_SUPPORTED_WINDOWS:
        coarse_hops = _coarse_bleed_shift_hops(source, mic, mic_over_source_db=mic_over_source_db)
        if coarse_hops is not None:
            coarse_rows = _fine_window_lags(
                source,
                mic,
                mic_over_source_db=mic_over_source_db,
                shift_hops=coarse_hops,
            )
            if len(coarse_rows) >= MIN_SUPPORTED_WINDOWS:
                rows = coarse_rows
    if len(rows) < MIN_SUPPORTED_WINDOWS:
        return PairLag(source_track_id, mic_track_id, None, len(rows), 0, None, None, "no_bleed")
    times, lags = (np.array(column) for column in zip(*rows, strict=True))
    keep = _settled(times, lags, tolerance_sec)
    inliers = int(keep.sum())
    if inliers < MIN_SUPPORTED_WINDOWS or inliers < MIN_INLIER_SHARE * len(rows):
        return PairLag(
            source_track_id, mic_track_id, None, len(rows), inliers, None, None, "scattered"
        )
    times, lags = times[keep], lags[keep]
    # Sustained plateaus between latency steps; transient > deadband jitter stays in one run.
    runs = _step_runs(lags, deadband_sec)
    slope = _theil_sen(times, lags, runs)
    stepped = steps_only = False
    fit = _line_fit(times, lags, runs, slope, tolerance_sec, deadband_sec)
    if by_level and fit.reason == "drifting" and inliers >= MIN_LEVEL_WINDOWS:
        levels = _drift_levels(times, lags, deadband_sec)
        leveled = levels and _line_fit(
            times, lags, levels[0], levels[1], tolerance_sec, deadband_sec, stepped_ok=True
        )
        if (
            levels
            and leveled
            and leveled.reason == "consistent"
            and _drifts(leveled, levels[1], tolerance_sec)
        ):
            slope, fit = levels[1], leveled
            stepped = _has_steps(times, lags, levels, tolerance_sec)
        else:
            steps_only = True
    return PairLag(
        source_track_id,
        mic_track_id,
        float(np.median(lags)),
        len(rows),
        inliers,
        fit.spread,
        fit.trend,
        fit.reason,
        drift_rate_sec_per_sec=slope,
        intercept_sec=_centre_intercept(times, lags, slope),
        stepped=stepped,
        steps_only=steps_only,
    )


def _drifts(fit: _LineFit, slope: float, tolerance_sec: float) -> bool:
    """Whether a fitted line really drifts: over the tolerance across the span, at a real rate."""
    return abs(fit.trend) > tolerance_sec and abs(slope) >= MIN_LEVEL_DRIFT_RATE


def _centre_intercept(times: np.ndarray, lags: np.ndarray, slope: float) -> float:
    """The lag line at second 0; a window's lag holds at its centre, not its first frame."""
    return float(np.median(lags - slope * (times + WINDOW_SEC / 2)))


def _drift_levels(
    times: np.ndarray, lags: np.ndarray, deadband_sec: float
) -> tuple[np.ndarray, float] | None:
    """Windows labelled by their plateau level, and the drift rate that lines them up.

    A latency that steps and holds, on a clock that drifts, draws parallel sloped
    plateaus. The rate is the one that puts the most window pairs within ``deadband_sec``
    of each other once the slope is taken out (the smallest on a tie, so a steady lane
    keeps none); the windows are then grouped into levels, the rate is refined from pairs
    inside one level, and the grouping is redone. ``None`` unless the levels are few and
    long-lived: each holds at least ``MIN_SUPPORTED_WINDOWS`` windows on average, so a
    scatter of lags does not become a staircase of one-window levels that fits anything.
    """
    rates = np.linspace(-MAX_LINEAR_DRIFT_RATE, MAX_LINEAR_DRIFT_RATE, 301)
    gap = lags[:, None] - lags[None, :]
    span = times[:, None] - times[None, :]
    close = np.array([(np.abs(gap - rate * span) <= deadband_sec).sum() for rate in rates])
    best = np.flatnonzero(close == close.max())
    rate = float(rates[best[np.argmin(np.abs(rates[best]))]])
    labels = _level_labels(lags - rate * times, deadband_sec)
    same = (labels[:, None] == labels[None, :]) & (span > 0)
    if same.any():
        rate = float(np.median((gap / np.where(span == 0, 1.0, span))[same]))
        labels = _level_labels(lags - rate * times, deadband_sec)
    if labels.max() + 1 > times.size / MIN_SUPPORTED_WINDOWS:
        return None
    return labels, rate


def _has_steps(
    times: np.ndarray, lags: np.ndarray, levels: tuple[np.ndarray, float], tolerance_sec: float
) -> bool:
    """Whether two levels each hold ``MIN_SUPPORTED_WINDOWS`` windows and sit over the tolerance apart."""
    labels, rate = levels
    held = np.flatnonzero(np.bincount(labels) >= MIN_SUPPORTED_WINDOWS)
    centres = [float(np.median((lags - rate * times)[labels == k])) for k in held]
    return len(centres) >= 2 and max(centres) - min(centres) > tolerance_sec


def _level_labels(values: np.ndarray, deadband_sec: float) -> np.ndarray:
    """Label ``values`` by level: sorted neighbours more than ``deadband_sec`` apart split."""
    order = np.argsort(values)
    labels = np.empty(values.size, dtype=int)
    labels[order] = np.concatenate([[0], np.cumsum(np.diff(values[order]) > deadband_sec)])
    return labels


class _LineFit(NamedTuple):
    spread: float
    trend: float
    reason: PairReason


def _line_fit(
    times: np.ndarray,
    lags: np.ndarray,
    runs: np.ndarray,
    slope: float,
    tolerance_sec: float,
    deadband_sec: float,
    *,
    stepped_ok: bool = False,
) -> _LineFit:
    """How well ``slope`` plus one offset per run explains the windows, and what it says."""
    predicted = np.empty_like(lags)
    for run in np.unique(runs):
        mask_r = runs == run
        predicted[mask_r] = np.median(lags[mask_r] - slope * times[mask_r]) + slope * times[mask_r]
    residuals = lags - predicted
    spread = float(np.median(np.abs(residuals)))
    trend = slope * float(np.ptp(times))
    line_inliers = int((np.abs(residuals) <= tolerance_sec).sum())
    clean_linear_drift = (
        abs(trend) > tolerance_sec
        and (stepped_ok or int(runs[-1]) == 0)
        and abs(slope) <= MAX_LINEAR_DRIFT_RATE
        and spread <= deadband_sec
        and line_inliers >= MIN_SUPPORTED_WINDOWS
        and line_inliers >= MIN_INLIER_SHARE * times.size
    )
    reason: PairReason = (
        "consistent" if abs(trend) <= tolerance_sec or clean_linear_drift else "drifting"
    )
    return _LineFit(spread, trend, reason)


def _least_squares(
    edges: list[PairLag],
    track_ids: list[str],
    reference_track_id: str,
    *,
    value_fn: Callable[[PairLag], float] | None = None,
) -> dict[str, float]:
    """Solve one scalar per track connected to the reference (weight = inlier windows)."""
    read_value = value_fn or (lambda p: float(p.lag_sec or 0.0))
    reached = {reference_track_id}
    grew = True
    while grew:
        grew = False
        for p in edges:
            ends = {p.source_track_id, p.mic_track_id}
            if len(ends & reached) == 1:
                reached |= ends
                grew = True
    unknowns = [t for t in track_ids if t in reached and t != reference_track_id]
    used = [p for p in edges if {p.source_track_id, p.mic_track_id} <= reached]
    latency = {reference_track_id: 0.0}
    if unknowns:
        column = {t: i for i, t in enumerate(unknowns)}
        design = np.zeros((len(used), len(unknowns)))
        target = np.zeros(len(used))
        for row, p in enumerate(used):
            weight = np.sqrt(p.inlier_windows)
            if p.source_track_id in column:
                design[row, column[p.source_track_id]] = weight
            if p.mic_track_id in column:
                design[row, column[p.mic_track_id]] = -weight
            target[row] = weight * read_value(p)
        solved = np.linalg.lstsq(design, target, rcond=None)[0]
        latency.update({t: float(solved[i]) for t, i in column.items()})
    return latency


def _latency_lines(
    edges: list[PairLag],
    track_ids: list[str],
    reference_track_id: str,
    settings: LatencySettings,
    modeled: bool,
) -> tuple[dict[str, tuple[float, float]], dict[str, tuple[float, float]]]:
    """Each track's latency line ``(at second 0, rate)`` over all and latency-only pairs.

    Solved as the latencies are, from each pair's line at second 0 instead of its median
    lag, so a drifting lane's line holds at every second, not only near the middle of the
    windows that measured it. Each line's two terms come from the same pairs. Empty
    without a modeled drift.
    """
    if not modeled:
        return {}, {}

    def at_zero(p: PairLag) -> float:
        return float(p.intercept_sec if p.intercept_sec is not None else p.lag_sec or 0.0)

    def rate(p: PairLag) -> float:
        return float(p.drift_rate_sec_per_sec or 0.0)

    def lines(subset: list[PairLag]) -> dict[str, tuple[float, float]]:
        zero = _least_squares(subset, track_ids, reference_track_id, value_fn=at_zero)
        rates = _least_squares(subset, track_ids, reference_track_id, value_fn=rate)
        return {t: (zero[t], rates.get(t, 0.0)) for t in zero}

    latency_only = [p for p in edges if float(p.lag_sec or 0.0) >= -settings.deadband_sec]
    return lines(edges), lines(latency_only)


def _steps_belong_to_one_lane(pairs: list[PairLag], track_count: int) -> bool:
    """Whether the stepped pairs share exactly one lane, the one whose buffer steps (not two tracks)."""
    stepped = [{p.source_track_id, p.mic_track_id} for p in pairs if p.stepped]
    return track_count == 2 or not stepped or len(set.intersection(*stepped)) == 1


def _stepped_lanes(pairs: list[PairLag], track_count: int) -> set[str]:
    """The lane a stepping buffer belongs to: the one in more stepped pairs than any other.

    A tie cannot say which track steps; with two tracks both count and the note lands on
    the lane that is not the reference.
    """
    counts = collections.Counter(
        t for p in pairs if p.stepped for t in (p.source_track_id, p.mic_track_id)
    )
    most = max(counts.values(), default=0)
    top = {t for t, count in counts.items() if count == most}
    return top if len(top) == 1 or track_count == 2 else set()


def _without_thin_dissent(edges: list[PairLag], tolerance_sec: float) -> list[PairLag]:
    """``edges`` without a thin pair that contradicts a well-heard reverse (it would conflict both)."""
    by_lanes = {(p.source_track_id, p.mic_track_id): p for p in edges}

    def thin(p: PairLag) -> bool:
        other = by_lanes.get((p.mic_track_id, p.source_track_id))
        return (
            other is not None
            and p.inlier_windows < MIN_LEVEL_WINDOWS
            and other.inlier_windows >= 3 * p.inlier_windows
            and abs(float(p.lag_sec or 0.0) + float(other.lag_sec or 0.0)) > tolerance_sec
        )

    return [p for p in edges if not thin(p)]


def solve_latency(
    pairs: list[PairLag],
    track_ids: list[str],
    reference_track_id: str,
    settings: LatencySettings = DEFAULT_SETTINGS,
) -> LatencySolution:
    """Solve every consistent pair for conflicts, then latency-only pairs for what to apply."""
    edges = _without_thin_dissent(
        [p for p in pairs if p.reason == "consistent" and p.lag_sec is not None],
        settings.tolerance_sec,
    )
    latency = _least_squares(edges, track_ids, reference_track_id)
    # Lag >= -deadband: the direct track trails its copy (or is co-timed within noise).
    latency_only = _least_squares(
        [p for p in edges if float(p.lag_sec or 0.0) >= -settings.deadband_sec],
        track_ids,
        reference_track_id,
    )
    used = [p for p in edges if {p.source_track_id, p.mic_track_id} <= latency.keys()]
    residual = {
        id(p): float(p.lag_sec or 0.0) - (latency[p.source_track_id] - latency[p.mic_track_id])
        for p in used
    }
    conflicted = {
        t
        for p in used
        if abs(residual[id(p)]) > settings.tolerance_sec
        for t in (p.source_track_id, p.mic_track_id)
    }
    drifting = {
        t for p in pairs if p.reason == "drifting" for t in (p.source_track_id, p.mic_track_id)
    }
    has_modeled_drift = any(abs(p.trend_sec or 0.0) > settings.tolerance_sec for p in used)
    drift_rates = (
        _least_squares(
            used,
            track_ids,
            reference_track_id,
            value_fn=lambda p: float(p.drift_rate_sec_per_sec or 0.0),
        )
        if has_modeled_drift
        else {}
    )
    lines = _latency_lines(edges, track_ids, reference_track_id, settings, has_modeled_drift)
    stepped_lanes = _stepped_lanes(used, len(track_ids))
    tracks: list[TrackLatency] = []
    for track_id in track_ids:
        value = latency.get(track_id)
        reason: TrackReason
        if track_id == reference_track_id:
            reason = "conflict" if track_id in conflicted else "reference"
        elif value is None:
            reason = "drifting" if track_id in drifting else "no_bleed_evidence"
        elif track_id in conflicted:
            reason = "conflict"
        else:
            value = latency_only.get(track_id, value)
            if abs(value) <= settings.deadband_sec:
                reason = "aligned"
            else:
                reason = "latency" if track_id in latency_only else "copy_later"
        touching = sum(track_id in (p.source_track_id, p.mic_track_id) for p in used)
        rate = drift_rates.get(track_id) if reason not in ("conflict", "drifting") else None
        line = (lines[1] if track_id in latency_only else lines[0]).get(track_id)
        tracks.append(
            TrackLatency(
                track_id,
                value,
                reason,
                touching,
                drift_rate_sec_per_sec=rate if rate else None,
                latency_at_zero_sec=line[0] if rate and line else None,
                line_rate_sec_per_sec=line[1] if rate and line else None,
                stepped=track_id in stepped_lanes,
            )
        )
    return LatencySolution(
        reference_track_id,
        settings,
        tuple(replace(p, residual_sec=residual.get(id(p))) for p in pairs),
        tuple(tracks),
    )


def measure_bleed_latency(
    levels: dict[str, np.ndarray],
    reference_track_id: str,
    settings: LatencySettings = DEFAULT_SETTINGS,
    moved: Mapping[str, float] | None = None,
    *,
    references: Mapping[str, float],
) -> LatencySolution:
    """Every ordered pair of level envelopes (``HOP_SEC`` grid), then the per-track solve.

    Each envelope is read at its track's voice level; ``references`` holds each track's
    ``LevelProfile.path_reference_db``, so a pair compares its two tracks as recorded.

    ``moved`` is how far each envelope was shifted later from where its lane sits (a
    planned move, measured near its target). Lags and latencies are reported where the
    lanes sit, and direction is judged there: a scorer's planned move is a guess, not
    the recording.
    """
    shift = moved or {}
    track_ids = list(levels)

    def read(s: str, m: str, *, by_level: bool) -> PairLag:
        return measure_pair(
            levels[s],
            levels[m],
            source_track_id=s,
            mic_track_id=m,
            mic_over_source_db=references[m] - references[s],
            tolerance_sec=settings.tolerance_sec,
            deadband_sec=settings.deadband_sec,
            by_level=by_level,
        )

    ordered = list(itertools.permutations(track_ids, 2))
    plain = [read(s, m, by_level=False) for s, m in ordered]
    levelled = [read(s, m, by_level=True) for s, m in ordered]
    one_lane = _steps_belong_to_one_lane(levelled, len(track_ids))
    deaf = {
        (p.source_track_id, p.mic_track_id)
        for p in levelled
        if p.reason == "scattered" and p.inlier_windows >= MIN_LEVEL_WINDOWS
    }
    read_pairs = [
        base
        if (lev.stepped and not one_lane)
        or (lev.reason != base.reason and (lev.mic_track_id, lev.source_track_id) in deaf)
        else lev
        for base, lev in zip(plain, levelled, strict=True)
    ]

    def solve(read_pairs: list[PairLag]) -> LatencySolution:
        pairs = []
        for pair in read_pairs:
            if pair.lag_sec is not None:
                late = shift.get(pair.mic_track_id, 0.0) - shift.get(pair.source_track_id, 0.0)
                pair = replace(
                    pair,
                    lag_sec=pair.lag_sec + late,
                    intercept_sec=None if pair.intercept_sec is None else pair.intercept_sec + late,
                )
            pairs.append(pair)
        return solve_latency(pairs, track_ids, reference_track_id, settings)

    solution = solve(read_pairs)
    merge_base = solve(plain)
    fewer, more = (sum(t.decision == "flag" for t in s.tracks) for s in (solution, merge_base))
    gained = [
        t.track_id
        for t, base in zip(solution.tracks, merge_base.tracks, strict=True)
        if t.decision == "apply" and (base.decision == "flag" or len(track_ids) == 2)
    ]
    stepped = any(p.stepped for p in read_pairs)
    steady = stepped or all(t.reason != "conflict" for t in solution.tracks)
    if steady and (fewer < more or (fewer == more and gained)):
        return replace(solution, levelled=tuple(gained) if len(track_ids) > 2 else ())
    return merge_base
