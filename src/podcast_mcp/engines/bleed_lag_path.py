"""One lane's latency over a whole recording: a clock rate plus steps at its silences (#5589).

A drift makes a staircase look like more steps and steps hide a drift, so the two are solved
together. The lane's file is cut into blocks at its own silences and each block is scored at
every lag within reach of the other recording's bleed (:func:`block_fits`). A clock rate only
slides each block's scores along the lag axis, so the scores are computed once and every rate
is tried on them (:func:`solve_path`): for each rate a Viterbi pass finds the cheapest sequence
of lags, which may change only at a silence that holds the change, by more than the deadband,
at a cost. The cost is the description length of a step (which silence, which lag), so it
follows from the size of the search and not from how any one buffer behaves.

Everything is in file time of the two recordings, never where clips sit, so a second run reads
the same path. A path counts only when it explains the audio far better than the same search
does at lags where no copy can be (:data:`NULL_SHIFTS`).
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass

import numpy as np

from podcast_mcp.engines.bleed_lag_levels import MAX_LINEAR_DRIFT_RATE
from podcast_mcp.engines.bleed_lag_segments import (
    CONFIDENCE_NATS,
    EDGE_SEC,
    place_steps,
)
from podcast_mcp.engines.bleed_latency import (
    DOMINANCE_DB,
    HOP_SEC,
    MIN_LEVEL_WINDOWS,
    LatencySettings,
)
from podcast_mcp.engines.envelope_lag import LEVEL_FLOOR_DB, PEER_OPEN_DB

# Speech levels carry about one independent sample in this long: the Bartlett correlation time
# (sum of squared autocorrelation) of 30 ms levels over 3 s phrases, 0.11-0.16 s on nine readers.
INDEPENDENT_SEC = 0.12
# Longest stretch scored as one block: over it the fastest rate moves the lag half a hop.
MAX_BLOCK_SEC = HOP_SEC / 2 / MAX_LINEAR_DRIFT_RATE
# Talk a block needs to carry a lag of its own, about three times what its correlation spends.
MIN_TALK_SEC = 1.0
PAUSE_SEC = 1.0
# The search is this many reaches away for the null: no copy can be there.
NULL_SHIFTS = (-3, 3)
NULL_MARGIN = 2.0
# How a stepping lane's levels show its rate: talk summed over chunks this long, at most this
# many of them, compared a minute or more apart. On the dev sessions of #5589 the true rate
# scores over twice any rate this far from it when levels recur, and no rate does otherwise.
LEVEL_CHUNK_SEC = 15.0
MAX_LEVEL_CHUNKS = 200
LEVEL_APART_SEC = 60.0
LEVEL_RATE_WIDTH = 40e-6
LEVEL_MARGIN = 2.0
# The fastest a recorder's crystal runs off (50-150 ppm is usual): over it, a rate fitted
# next to free steps is more often steps nobody could place.
MAX_STEPPING_RATE = 150e-6
_MID_DB = PEER_OPEN_DB / 2


def _pooled_spurts(firsts: np.ndarray, lasts: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Talk spurts joined across their narrowest gaps until each holds ``MIN_TALK_SEC`` of talk.

    A gate that closes between syllables leaves spurts too short to carry a lag of their own.
    Pauses of ``PAUSE_SEC`` are never bridged: that is where a buffer re-times a lane.
    """
    gaps = firsts[1:] - lasts[:-1] - 1
    talk = (lasts - firsts + 1).tolist()
    # Each run of joined spurts keeps its talk at both ends, with the other end's index.
    other_end = list(range(len(talk)))
    least = MIN_TALK_SEC / HOP_SEC
    kept = np.ones(gaps.size, dtype=bool)
    for i in np.argsort(gaps, kind="stable").tolist():
        if gaps[i] * HOP_SEC >= PAUSE_SEC:
            break
        if min(talk[i], talk[i + 1]) < least:
            kept[i] = False
            left, right = other_end[i], other_end[i + 1]
            other_end[left], other_end[right] = right, left
            talk[left] = talk[right] = talk[i] + talk[i + 1]
    return firsts[np.r_[True, kept]], lasts[np.r_[kept, True]]


@dataclass(frozen=True)
class Blocks:
    """A lane's file cut at its silences. ``quiet[b]`` is the silence before block ``b`` (frames,
    empty inside a talk spurt longer than ``MAX_BLOCK_SEC``)."""

    bounds: np.ndarray
    quiet: np.ndarray

    @classmethod
    def of(cls, firsts: np.ndarray, lasts: np.ndarray, size: int) -> Blocks:
        """From the first and last open frame of each talk spurt; no block without talk."""
        if not firsts.size:
            return cls(np.array([0]), np.empty((0, 2), dtype=int))
        firsts, lasts = _pooled_spurts(firsts, lasts)
        cuts = [0, *((lasts[:-1] + firsts[1:] + 1) // 2).tolist(), size]
        most = round(MAX_BLOCK_SEC / HOP_SEC)
        bounds: list[int] = []
        quiet: list[tuple[int, int]] = []
        for i, (start, end) in enumerate(itertools.pairwise(cuts)):
            bounds.append(start)
            quiet.append((int(lasts[i - 1]) + 1, int(firsts[i])) if i else (0, 0))
            for at in range(max(start, int(firsts[i])) + most, end - most // 2, most):
                bounds.append(at)
                quiet.append((at, at))
        return cls(np.array([*bounds, size]), np.array(quiet))

    def anywhere(self) -> Blocks:
        """The same blocks with room for any step between any two."""
        room = np.array([-self.bounds[-1], self.bounds[-1]])
        return Blocks(self.bounds, np.broadcast_to(room, self.quiet.shape))

    @property
    def count(self) -> int:
        return self.quiet.shape[0]

    @property
    def middle(self) -> np.ndarray:
        return (self.bounds[:-1] + self.bounds[1:]) / 2

    @property
    def holds(self) -> np.ndarray:
        """The largest step (hops) each silence holds with ``EDGE_SEC`` on both sides."""
        return self.quiet[:, 1] - self.quiet[:, 0] - round(2 * EDGE_SEC / HOP_SEC)


@dataclass(frozen=True)
class Evidence:
    """``fit[block, lag]``: log-likelihood cost of the block at that lag (0 is no evidence).

    Column ``k`` is lag ``centre + k - reach`` hops: lane frame ``f + lag`` lines up with the
    other recording's frame ``f``. ``weight`` is the independent frames behind each score.
    """

    fit: np.ndarray
    weight: np.ndarray
    centre: int

    @property
    def reach(self) -> int:
        return self.fit.shape[1] // 2

    def plus(self, other: Evidence, later: int) -> Evidence:
        """The two pooled on this one's lags, where ``other`` reads every lag ``later`` hops later."""
        at = np.arange(self.fit.shape[1]) + self.centre - self.reach
        at += later - other.centre + other.reach
        inside = (at >= 0) & (at < other.fit.shape[1])
        at = np.clip(at, 0, other.fit.shape[1] - 1)
        return Evidence(
            self.fit + other.fit[:, at] * inside,
            self.weight + other.weight[:, at] * inside,
            self.centre,
        )


def _merged(extreme: np.ufunc, values: np.ndarray, shift: int) -> np.ndarray:
    """``extreme`` of each element and the one ``shift`` before it along the last axis."""
    out = values.copy()
    extreme(values[..., shift:], values[..., :-shift], out=out[..., shift:])
    return out


def _trailing(extreme: np.ufunc, values: np.ndarray, width: int) -> np.ndarray:
    """``extreme`` of each element and up to ``width - 1`` before it along the last axis."""
    span = 1
    while span * 2 <= width:
        values = _merged(extreme, values, span)
        span *= 2
    rest = width - span
    return _merged(extreme, values, rest) if rest else values


def running_max(values: np.ndarray, width: int) -> np.ndarray:
    """Maximum of every full window of ``width`` along the last axis."""
    return _trailing(np.maximum, values, width)[..., width - 1 :]


def window_of(values: np.ndarray, first: int, end: int, fill: float) -> np.ndarray:
    out = np.full(end - first, fill)
    a, b = max(first, 0), min(end, values.size)
    if b > a:
        out[a - first : b - first] = values[a:b]
    return out


def talker_frames(
    lane: np.ndarray,
    other: np.ndarray,
    *,
    lane_talks: bool,
    other_over_lane_db: float,
    crowd: np.ndarray,
    centre: int,
    reach: int,
) -> np.ndarray:
    """The ``other`` frames where the talker is open and out-levels the copy at every searched lag.

    ``crowd[f]`` is the loudest a third talker is around the other recording's frame ``f``. Where
    it beats the talker by ``DOMINANCE_DB`` both mics carry copies of that third voice, and the
    lag between two copies says nothing about either recording's latency.
    """
    near = running_max(
        window_of(lane, centre - reach, centre + other.size + reach, LEVEL_FLOOR_DB), 2 * reach + 1
    )
    talker, copy = (near, other) if lane_talks else (other, near)
    copy_over_talker = other_over_lane_db if lane_talks else -other_over_lane_db
    use = (talker > PEER_OPEN_DB) & (talker - copy >= DOMINANCE_DB + copy_over_talker)
    return use & (crowd - talker < DOMINANCE_DB)


def block_fits(
    lane: np.ndarray,
    other: np.ndarray,
    blocks: Blocks,
    *,
    lane_talks: bool,
    other_over_lane_db: float,
    crowd: np.ndarray,
    centre: int,
    reach: int,
) -> Evidence:
    """Each block's correlation cost at every lag, over frames where the talker out-levels the copy.

    The cost is ``w / 2 * log(1 - r^2)`` with ``r`` the block's own level correlation and ``w``
    its independent samples less the three a correlation spends, as in
    :mod:`~podcast_mcp.engines.bleed_lag_segments`. The six running sums per lag are masked
    cross-correlations, so a wide reach costs little more than a narrow one.
    """
    use = talker_frames(
        lane,
        other,
        lane_talks=lane_talks,
        other_over_lane_db=other_over_lane_db,
        crowd=crowd,
        centre=centre,
        reach=reach,
    )
    width = 2 * reach + 1
    fit, weight = np.zeros((blocks.count, width)), np.zeros((blocks.count, width))
    for b, (a, e) in enumerate(zip(blocks.bounds, blocks.bounds[1:], strict=False)):
        first, end = int(a) - centre - reach, int(e) - centre + reach
        mask = window_of(use, first, end, 0.0)
        if not mask.any():
            continue
        x = (window_of(other, first, end, LEVEL_FLOOR_DB) - _MID_DB) * mask
        # The copy is only there while the talker is: around a phrase it is some other voice.
        open_ = (lane[a:e] > PEER_OPEN_DB) | (not lane_talks)
        y = (lane[a:e] - _MID_DB) * open_
        size = 1 << math.ceil(math.log2(mask.size + y.size))
        m1, mx, mxx = np.fft.rfft(np.stack([mask, x, x * x]), size)
        y0, y1, y2 = np.conj(np.fft.rfft(np.stack([open_.astype(float), y, y * y]), size))
        sums = np.stack([m1 * y0, mx * y0, m1 * y1, mxx * y0, m1 * y2, mx * y1])
        # sums[j] pairs lane frame a + i with other frame first + i + j: lag centre + reach - j.
        n, sx, sy, sxx, syy, sxy = np.fft.irfft(sums, size)[:, width - 1 :: -1]
        n = np.maximum(np.round(n), 1.0)
        var_x, var_y = sxx - sx * sx / n, syy - sy * sy / n
        # Under a thousandth of a dB^2 a series is flat (a gated mic at its floor): no evidence.
        live = np.minimum(var_x, var_y) > 1e-3 * n
        r = np.where(live, sxy - sx * sy / n, 0.0) / np.sqrt(np.where(live, var_x * var_y, 1.0))
        weight[b] = np.maximum(n * HOP_SEC / INDEPENDENT_SEC - 3, 0.0)
        fit[b] = weight[b] / 2 * np.log1p(-(np.clip(r, 0.0, 0.999) ** 2))
    return Evidence(fit, weight, centre)


@dataclass(frozen=True)
class LagPath:
    """``lag(file second s) = level + rate * (s - origin_sec)``, one level per block (hops).

    ``unsure`` marks blocks where a lag more than the tolerance away fits about as well,
    ``uncut`` those that step away from the path where no silence holds the step.
    """

    levels: np.ndarray
    rate: float
    origin_sec: float
    gain: float
    correlation: float
    step_cost: float
    weight: np.ndarray
    unsure: np.ndarray
    uncut: np.ndarray

    @property
    def steps(self) -> int:
        return int(np.count_nonzero(np.diff(self.levels)))

    @property
    def steady(self) -> bool:
        return not self.steps and not self.rate

    def lag_hops(self, frames: np.ndarray) -> np.ndarray:
        """The path at each block's middle ``frames``, in whole hops."""
        return self.levels + _slide(frames, self.rate, self.origin_sec)


def _slide(frames: np.ndarray, rate: float, origin_sec: float) -> np.ndarray:
    return np.round(rate * (frames - origin_sec / HOP_SEC)).astype(int)


def _best_before(cost: np.ndarray, hold: int, smallest: int) -> np.ndarray:
    """Cheapest cost of the lags a step may come from, per lag it goes to (last axis).

    A longer lag means the file holds extra silence there to skip, so the silence must hold
    the step; a shorter lag means silence was cut from the file, and any silence takes the hole.
    """
    size = cost.shape[-1]
    out = np.full_like(cost, np.inf)
    if hold < 0:
        return out
    if size > smallest:
        shorter = np.minimum.accumulate(cost[..., ::-1], axis=-1)[..., ::-1]
        out[..., :-smallest] = shorter[..., smallest:]
        width = min(hold, size) - smallest + 1
        if width > 0:
            longer = (
                np.minimum.accumulate(cost, axis=-1)
                if width >= size - smallest
                else _trailing(np.minimum, cost, width)
            )
            np.minimum(out[..., smallest:], longer[..., :-smallest], out=out[..., smallest:])
    return out


def _slid(fit: np.ndarray, slides: np.ndarray, block: int) -> np.ndarray:
    """The block's scores per rate, each read along that rate's line: ``[rate, lag]``."""
    at = np.arange(fit.shape[1]) + slides[:, block, None]
    inside = (at >= 0) & (at < fit.shape[1])
    return fit[block][np.clip(at, 0, fit.shape[1] - 1)] * inside


def _forward(fit: np.ndarray, holds: np.ndarray, smallest: int, step_cost: float) -> np.ndarray:
    """``cost[block, lag]`` of the cheapest path that ends there."""
    out = np.empty(fit.shape)
    out[0] = fit[0]
    for b in range(1, fit.shape[0]):
        came = np.minimum(out[b - 1], _best_before(out[b - 1], int(holds[b]), smallest) + step_cost)
        out[b] = came + fit[b]
    return out


def _trace(cost: np.ndarray, holds: np.ndarray, smallest: int, step_cost: float) -> np.ndarray:
    """The levels of the cheapest path through ``cost[block, lag]``."""
    count, size = cost.shape
    lags = np.arange(size)
    path = np.empty(count, dtype=int)
    path[-1] = int(np.argmin(cost[-1]))
    for b in range(count - 1, 0, -1):
        change = path[b] - lags
        may = (holds[b] >= 0) & (np.abs(change) >= smallest) & (change <= holds[b])
        options = cost[b - 1] + np.where(change == 0, 0.0, np.where(may, step_cost, np.inf))
        path[b - 1] = int(np.argmin(options))
    return path


def _direct(fit: np.ndarray, levels: np.ndarray, smallest: int, step_cost: float) -> np.ndarray:
    """``levels`` without detours: steps out and back that only serve to end up a little beside.

    A talker who leans away moves the copy by a few hops for good. That is no step, and a path
    may not take it as one, but it can go far off for one quiet block and come back beside where
    it was. Such a run stays only when its own scores pay for both of its steps.
    """
    out = levels.copy()
    while True:
        changes = [0, *(np.flatnonzero(np.diff(out)) + 1).tolist(), out.size]
        runs = list(itertools.pairwise(changes))
        for (a, b), (_b, c), (_c, d) in zip(runs, runs[1:], runs[2:], strict=False):
            if abs(int(out[c]) - int(out[a])) >= smallest:
                continue
            sides = [int(out[a]), int(out[c])]
            own = fit[b:c].sum(axis=0)
            if own[sides].min() - own[out[b]] < 2 * step_cost:
                out[a:d] = min(sides, key=lambda lag: float(fit[a:d, lag].sum()))
                break
        else:
            return out


def _tolerant(fit: np.ndarray, slack: int) -> np.ndarray:
    """Each lag scored at the best lag within ``slack`` hops of it.

    Steps are decided on these scores. Thousands of frames can prefer one hop over the next, and
    a path that may not step by less than the deadband would then detour through a short block to
    get there; within the deadband such a preference must not count.
    """
    padded = np.pad(fit, ((0, 0), (slack, slack)))
    return -running_max(-padded, 2 * slack + 1)


def _settle(fit: np.ndarray, levels: np.ndarray, slack: int) -> np.ndarray:
    """Each run of blocks at one level, moved within ``slack`` to the lag its own scores prefer."""
    out = levels.copy()
    bounds = np.flatnonzero(np.diff(levels, prepend=-1, append=-1))
    for a, b in itertools.pairwise(bounds):
        near = np.clip(levels[a] + np.arange(-slack, slack + 1), 0, fit.shape[1] - 1)
        out[a:b] = near[int(np.argmin(fit[a:b, near].sum(axis=0)))]
    return out


def _unsure(
    fit: np.ndarray,
    ahead: np.ndarray,
    levels: np.ndarray,
    holds: np.ndarray,
    smallest: int,
    step_cost: float,
    far: int,
) -> np.ndarray:
    """Blocks a path ``far`` hops or more from ``levels`` explains about as well (rates removed).

    ``ahead`` is :func:`_forward` at these arguments.
    """
    # Backwards in time a longer lag becomes a shorter one, so the lag axis turns over too.
    turned = np.concatenate([[0], holds[:0:-1]])
    behind = _forward(fit[::-1, ::-1], turned, smallest, step_cost)[::-1, ::-1]
    through = ahead + behind - fit
    away = np.abs(np.arange(fit.shape[1]) - levels[:, None]) >= far
    return np.where(away, through, np.inf).min(axis=1) - ahead[-1].min() < CONFIDENCE_NATS


def null_gain(evidence: Evidence, blocks: Blocks, smallest: int) -> float:
    """What a steady clock's best path gains on ``evidence``."""
    cost = math.log(evidence.fit.shape[1]) + math.log(blocks.count)
    fit = _tolerant(evidence.fit, smallest // 2)
    return -float(_forward(fit, blocks.holds, smallest, cost)[-1].min())


def _cheapest(
    fit: np.ndarray, slides: np.ndarray, holds: np.ndarray, smallest: int, step_cost: float
) -> np.ndarray:
    """Per rate, what :func:`_forward`'s cheapest path costs, holding one block at a time."""
    cost = _slid(fit, slides, 0)
    for b in range(1, fit.shape[0]):
        came = np.minimum(cost, _best_before(cost, int(holds[b]), smallest) + step_cost)
        cost = came + _slid(fit, slides, b) if fit[b].any() else came
    return cost.min(axis=-1)


def path_gain(
    evidence: Evidence, path: LagPath, blocks: Blocks, settings: LatencySettings
) -> float:
    """What the best path on ``path``'s clock gains on ``evidence``."""
    slides = _slide(blocks.middle, path.rate, path.origin_sec)[None]
    smallest = smallest_step(settings)
    costs = _cheapest(evidence.fit, slides, blocks.holds, smallest, path.step_cost)
    return -float(costs[0])


def _level_rate(path: LagPath, blocks: Blocks, deadband_sec: float) -> float | None:
    """The rate that puts a path's levels on parallel lines; None when no rate stands out.

    Steps can follow a drift by themselves, so the audio alone hardly tells the two apart. A
    buffer that comes back to a level it held before does: on a drifting clock it comes back
    displaced by the drift. Each rate scores the talk that sits on one line with other talk a
    minute or more away, and the best has to score ``LEVEL_MARGIN`` times any other rate.
    """
    chunk = max(LEVEL_CHUNK_SEC, float(blocks.bounds[-1]) * HOP_SEC / MAX_LEVEL_CHUNKS)
    chunks = (blocks.middle * HOP_SEC // chunk).astype(int)
    keys, group = np.unique(np.stack([chunks, path.levels]), axis=1, return_inverse=True)
    talk = np.bincount(group.ravel(), path.weight)
    held = talk > 0
    if np.count_nonzero(held) < MIN_LEVEL_WINDOWS:
        return None
    middle = np.bincount(group.ravel(), path.weight * blocks.middle)[held] / talk[held] * HOP_SEC
    lags = keys[1, held] * HOP_SEC + path.rate * (middle - path.origin_sec)
    apart = middle[:, None] - middle
    first, second = np.nonzero(apart > LEVEL_APART_SEC)
    weight = talk[held][first] * talk[held][second]
    gap, apart = (lags[:, None] - lags)[first, second], apart[first, second]
    rates = np.linspace(-MAX_LINEAR_DRIFT_RATE, MAX_LINEAR_DRIFT_RATE, 301)
    near = deadband_sec / 2
    score = np.array(
        [weight @ np.maximum(0.0, 1 - np.abs(gap - rate * apart) / near) for rate in rates]
    )
    best = int(np.argmax(score))
    others = score[np.abs(rates - rates[best]) > LEVEL_RATE_WIDTH]
    return float(rates[best]) if score[best] > LEVEL_MARGIN * others.max() else None


def smallest_step(settings: LatencySettings) -> int:
    return math.floor(settings.deadband_sec / HOP_SEC + 1e-9) + 1


def solve_path(evidence: Evidence, blocks: Blocks, settings: LatencySettings) -> LagPath:
    """The cheapest rate and lag per block.

    Rates are tried on a grid that moves the ends of the recording by a deadband, then around
    the best one by a hop. A rate stands only when it moves the lag by more than the tolerance
    across the recording and pays for itself, or when the levels of the path line up on it
    (:func:`_level_rate`) and the audio follows it at the price of a step at most. A lane that steps without
    such levels can trade steps for rate, so there only a rate a clock really runs at stands.
    """
    raw, holds = evidence.fit, blocks.holds
    span = float(blocks.bounds[-1]) * HOP_SEC
    origin = span / 2
    step_cost = math.log(raw.shape[1]) + math.log(blocks.count)

    def totals(rates: np.ndarray) -> np.ndarray:
        slides = np.stack([_slide(blocks.middle, rate, origin) for rate in rates])
        return _cheapest(raw, slides, holds, smallest_step(settings), step_cost)

    def drifts(rate: float) -> bool:
        return settings.tolerance_sec / span < abs(rate) <= MAX_LINEAR_DRIFT_RATE

    coarse, fine = 2 * settings.deadband_sec / span, 2 * HOP_SEC / span
    reach = math.floor(MAX_LINEAR_DRIFT_RATE / coarse)
    rates = np.arange(-reach, reach + 1) * coarse
    centre = rates[int(np.argmin(totals(rates)))]
    near = math.ceil(coarse / fine)
    rates = np.append(centre + np.arange(-near, near + 1) * fine, 0.0)
    costs = totals(rates)
    best = int(np.argmin(costs))
    path = None
    if costs[-1] - costs[best] >= math.log(2 * reach * near + 1):
        path = _path_at(float(rates[best]), evidence, blocks, settings)
        if not path.steps:
            path = _path_at(_leaning(path, evidence, blocks, settings), evidence, blocks, settings)
    if path is None or not drifts(path.rate):
        path = _path_at(0.0, evidence, blocks, settings)
    if path.steps:
        # Two or three small steps shadow a slow drift to within their slack.
        rate = _leaning(path, evidence, blocks, settings)
        line = _path_at(rate, evidence, blocks, settings) if drifts(rate) else path
        path = line if line.steps < path.steps and line.gain >= path.gain else path
    if not path.steps:
        return path
    level = _level_rate(path, blocks, settings.deadband_sec)
    if level is None:
        fast = abs(path.rate) > MAX_STEPPING_RATE
        return _path_at(0.0, evidence, blocks, settings) if fast else path
    trial = _path_at(level if drifts(level) else 0.0, evidence, blocks, settings)
    return trial if trial.gain + trial.step_cost >= path.gain else path


def _leaning(path: LagPath, evidence: Evidence, blocks: Blocks, settings: LatencySettings) -> float:
    """The rate of one line through the best lag of each block beside ``path``.

    Scores sit on whole hops, so near the true rate the grid's totals rise and fall with how each
    line rounds; the slope of the best lags is good to a few ppm.
    """
    slack = smallest_step(settings) // 2
    own = np.arange(-slack, slack + 1)
    columns = path.lag_hops(blocks.middle)[:, None] + own - evidence.centre + evidence.reach
    fit = np.take_along_axis(evidence.fit, np.clip(columns, 0, evidence.fit.shape[1] - 1), axis=1)
    weight = -fit.min(axis=1)
    if np.count_nonzero(weight > 0) < MIN_LEVEL_WINDOWS:
        return path.rate
    best = columns[np.arange(fit.shape[0]), fit.argmin(axis=1)]
    return float(np.polyfit(blocks.middle, best, 1, w=np.sqrt(np.maximum(weight, 0.0)))[0])


def _path_at(rate: float, evidence: Evidence, blocks: Blocks, settings: LatencySettings) -> LagPath:
    """The cheapest lag per block on a clock that runs at ``rate``.

    A step first costs its description: one of the silences, one of the lags. A lane that steps
    at many of its silences then pays for the silence only what that share says, so its short
    phrases can hold their own lag.
    """
    raw, holds = evidence.fit, blocks.holds
    origin = float(blocks.bounds[-1]) * HOP_SEC / 2
    smallest = smallest_step(settings)
    slack = smallest // 2
    step_cost = math.log(raw.shape[1]) + math.log(blocks.count)
    slides = _slide(blocks.middle, rate, origin)
    level = np.stack([_slid(raw, slides[None], b)[0] for b in range(blocks.count)])
    fit = _tolerant(level, slack)
    for _ in range(2):
        cost = _forward(fit, holds, smallest, step_cost)
        levels = _direct(fit, _trace(cost, holds, smallest, step_cost), smallest, step_cost)
        chosen = step_cost
        steps = int(np.count_nonzero(np.diff(levels)))
        step_cost = math.log(raw.shape[1]) + math.log(blocks.count / (steps + 1))
    held = levels.copy()
    far = round(settings.tolerance_sec / HOP_SEC)
    unsure = _unsure(fit, cost, levels, holds, smallest, chosen, far)
    # A block that would pay for a step there and back has no silence to take them.
    uncut = fit[np.arange(blocks.count), levels] - fit.min(axis=1) > 2 * chosen
    changes = [0, *(np.flatnonzero(np.diff(levels)) + 1).tolist(), blocks.count]
    runs = [(a, b, int(levels[a])) for a, b in itertools.pairwise(changes)]
    for a, b, lag in place_steps(runs, fit, holds):
        levels[a:b] = lag
    levels = _settle(level, levels, slack)
    rows = np.arange(blocks.count)
    at = np.clip(levels + slides, 0, raw.shape[1] - 1)
    weight = evidence.weight[rows, at]
    total, heard = float(level[rows, levels].sum()), float(weight.sum())
    return LagPath(
        levels=levels - evidence.reach + evidence.centre,
        rate=rate,
        origin_sec=origin,
        gain=-float(fit[rows, held].sum()) - steps * chosen,
        correlation=math.sqrt(-math.expm1(2 * total / heard)) if heard else 0.0,
        step_cost=chosen,
        weight=weight,
        unsure=unsure,
        uncut=uncut,
    )
