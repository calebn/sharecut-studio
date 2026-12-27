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
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

import numpy as np

from podcast_mcp.engines.bleed_lag_levels import MAX_LINEAR_DRIFT_RATE
from podcast_mcp.engines.bleed_lag_segments import (
    CONFIDENCE_NATS,
    EDGE_SEC,
    SEARCH_SEC,
    LagSegment,
    place_steps,
)
from podcast_mcp.engines.bleed_latency import (
    DOMINANCE_DB,
    HOP_SEC,
    MAX_LAG_SEC,
    MIN_LEVEL_WINDOWS,
    LatencySettings,
)
from podcast_mcp.engines.envelope_lag import LEVEL_FLOOR_DB, MIN_CORRELATION, PEER_OPEN_DB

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
# Share of the talk that has to trail its copy to prove latency for a lane that steps.
TRAILING_SHARE = 0.1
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
        """From the first and last open frame of each talk spurt."""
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


def _running_max(values: np.ndarray, width: int) -> np.ndarray:
    """Maximum of every full window of ``width`` along the last axis."""
    span = 1
    while span * 2 <= width:
        values = np.maximum(values[..., :-span], values[..., span:])
        span *= 2
    rest = width - span
    return np.maximum(values[..., :-rest], values[..., rest:]) if rest else values


def _window(values: np.ndarray, first: int, end: int, fill: float) -> np.ndarray:
    out = np.full(end - first, fill)
    a, b = max(first, 0), min(end, values.size)
    if b > a:
        out[a - first : b - first] = values[a:b]
    return out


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

    ``crowd[f]`` is the loudest a third talker is around the other recording's frame ``f``. Where
    it beats the talker by ``DOMINANCE_DB`` both mics carry copies of that third voice, and the
    lag between two copies says nothing about either recording's latency.

    The cost is ``w / 2 * log(1 - r^2)`` with ``r`` the block's own level correlation and ``w``
    its independent samples less the three a correlation spends, as in
    :mod:`~podcast_mcp.engines.bleed_lag_segments`. The six running sums per lag are masked
    cross-correlations, so a wide reach costs little more than a narrow one.
    """
    near = _running_max(
        _window(lane, centre - reach, centre + other.size + reach, LEVEL_FLOOR_DB), 2 * reach + 1
    )
    talker, copy = (near, other) if lane_talks else (other, near)
    copy_over_talker = other_over_lane_db if lane_talks else -other_over_lane_db
    use = (talker > PEER_OPEN_DB) & (talker - copy >= DOMINANCE_DB + copy_over_talker)
    use &= crowd - talker < DOMINANCE_DB
    width = 2 * reach + 1
    fit, weight = np.zeros((blocks.count, width)), np.zeros((blocks.count, width))
    for b, (a, e) in enumerate(zip(blocks.bounds, blocks.bounds[1:], strict=False)):
        first, end = int(a) - centre - reach, int(e) - centre + reach
        mask = _window(use, first, end, 0.0)
        if not mask.any():
            continue
        x = (_window(other, first, end, LEVEL_FLOOR_DB) - _MID_DB) * mask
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
            pad = np.full((*cost.shape[:-1], width - 1), np.inf)
            longer = -_running_max(-np.concatenate([pad, cost], axis=-1), width)
            out[..., smallest:] = np.minimum(out[..., smallest:], longer[..., :-smallest])
    return out


def _slid(fit: np.ndarray, slides: np.ndarray, block: int) -> np.ndarray:
    """The block's scores per rate, each read along that rate's line: ``[rate, lag]``."""
    at = np.arange(fit.shape[1]) + slides[:, block, None]
    inside = (at >= 0) & (at < fit.shape[1])
    return fit[block][np.clip(at, 0, fit.shape[1] - 1)] * inside


def _forward(
    fit: np.ndarray, slides: np.ndarray, holds: np.ndarray, smallest: int, step_cost: float
) -> np.ndarray:
    """``cost[block, rate, lag]`` of the cheapest path that ends there."""
    out = np.empty((fit.shape[0], slides.shape[0], fit.shape[1]))
    out[0] = _slid(fit, slides, 0)
    for b in range(1, fit.shape[0]):
        came = np.minimum(out[b - 1], _best_before(out[b - 1], int(holds[b]), smallest) + step_cost)
        out[b] = came + _slid(fit, slides, b)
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


def _tolerant(fit: np.ndarray, slack: int) -> np.ndarray:
    """Each lag scored at the best lag within ``slack`` hops of it.

    Steps are decided on these scores. Thousands of frames can prefer one hop over the next, and
    a path that may not step by less than the deadband would then detour through a short block to
    get there; within the deadband such a preference must not count.
    """
    padded = np.pad(fit, ((0, 0), (slack, slack)))
    return -_running_max(-padded, 2 * slack + 1)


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
    levels: np.ndarray,
    holds: np.ndarray,
    smallest: int,
    step_cost: float,
    far: int,
) -> np.ndarray:
    """Blocks a path ``far`` hops or more from ``levels`` explains about as well (rates removed)."""
    none = np.zeros((1, fit.shape[0]), dtype=int)
    ahead = _forward(fit, none, holds, smallest, step_cost)[:, 0]
    # Backwards in time a longer lag becomes a shorter one, so the lag axis turns over too.
    turned = np.concatenate([[0], holds[:0:-1]])
    behind = _forward(fit[::-1, ::-1], none, turned, smallest, step_cost)[::-1, 0, ::-1]
    through = ahead + behind - fit
    away = np.abs(np.arange(fit.shape[1]) - levels[:, None]) >= far
    return np.where(away, through, np.inf).min(axis=1) - ahead[-1].min() < CONFIDENCE_NATS


def _null_gain(evidence: Evidence, blocks: Blocks, smallest: int) -> float:
    """What a steady clock's best path gains on ``evidence``."""
    none = np.zeros((1, blocks.count), dtype=int)
    cost = math.log(evidence.fit.shape[1]) + math.log(blocks.count)
    fit = _tolerant(evidence.fit, smallest // 2)
    return -float(_forward(fit, none, blocks.holds, smallest, cost)[-1].min())


def _cheapest(
    fit: np.ndarray, slides: np.ndarray, holds: np.ndarray, smallest: int, step_cost: float
) -> np.ndarray:
    """Per rate, what :func:`_forward`'s cheapest path costs, holding one block at a time."""
    cost = _slid(fit, slides, 0)
    for b in range(1, fit.shape[0]):
        came = np.minimum(cost, _best_before(cost, int(holds[b]), smallest) + step_cost)
        cost = came + _slid(fit, slides, b)
    return cost.min(axis=-1)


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
        return _cheapest(raw, slides, holds, _smallest(settings), step_cost)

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
    if not drifts(rates[best]) or costs[-1] - costs[best] < math.log(2 * reach * near + 1):
        best = -1
    path = _path_at(float(rates[best]), evidence, blocks, settings)
    if not path.steps:
        return path
    level = _level_rate(path, blocks, settings.deadband_sec)
    if level is None:
        fast = abs(path.rate) > MAX_STEPPING_RATE
        return _path_at(0.0, evidence, blocks, settings) if fast else path
    trial = _path_at(level if drifts(level) else 0.0, evidence, blocks, settings)
    return trial if trial.gain + trial.step_cost >= path.gain else path


def _path_at(rate: float, evidence: Evidence, blocks: Blocks, settings: LatencySettings) -> LagPath:
    """The cheapest lag per block on a clock that runs at ``rate``.

    A step first costs its description: one of the silences, one of the lags. A lane that steps
    at many of its silences then pays for the silence only what that share says, so its short
    phrases can hold their own lag.
    """
    raw, holds = evidence.fit, blocks.holds
    origin = float(blocks.bounds[-1]) * HOP_SEC / 2
    smallest = _smallest(settings)
    slack = smallest // 2
    step_cost = math.log(raw.shape[1]) + math.log(blocks.count)
    slides = _slide(blocks.middle, rate, origin)
    level = np.stack([_slid(raw, slides[None], b)[0] for b in range(blocks.count)])
    fit = _tolerant(level, slack)
    none = np.zeros((1, blocks.count), dtype=int)
    for _ in range(2):
        cost = _forward(fit, none, holds, smallest, step_cost)[:, 0]
        levels = _trace(cost, holds, smallest, step_cost)
        chosen = step_cost
        steps = int(np.count_nonzero(np.diff(levels)))
        step_cost = math.log(raw.shape[1]) + math.log(blocks.count / (steps + 1))
    far = round(settings.tolerance_sec / HOP_SEC)
    unsure = _unsure(fit, levels, holds, smallest, chosen, far)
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
        gain=-float(cost[-1].min()),
        correlation=math.sqrt(-math.expm1(2 * total / heard)) if heard else 0.0,
        step_cost=chosen,
        weight=weight,
        unsure=unsure,
        uncut=uncut,
    )


@dataclass(frozen=True)
class Recording:
    """One track's file: its level envelope at its own voice level, cut at its silences."""

    level: np.ndarray
    blocks: Blocks
    reference_db: float


@dataclass(frozen=True)
class _Link:
    """What one other recording says about a lane: pooled scores and the path they give.

    ``latency_hops`` turns the path's lag into the lane's latency; None when a loudspeaker path
    explains the lag as well as latency does. ``mutual`` is set when each voice is heard on the
    other's mic and both copies tell the same lag, which leaves no room for a loudspeaker.
    """

    evidence: Evidence
    path: LagPath
    latency_hops: int | None
    mutual: bool = False


def _smallest(settings: LatencySettings) -> int:
    return math.floor(settings.deadband_sec / HOP_SEC + 1e-9) + 1


def _middle(values: np.ndarray, weight: np.ndarray, share: float = 0.5) -> float:
    """The value ``share`` of the ``weight`` lies at or below: the weighted median by default."""
    order = np.argsort(values, kind="stable")
    total = np.cumsum(weight[order])
    return float(values[order][np.searchsorted(total, total[-1] * share)]) if total[-1] else 0.0


def _crowd(size: int, thirds: Iterable[Recording], reach: int) -> np.ndarray:
    """The loudest any of ``thirds`` talks within ``reach`` hops of each of ``size`` frames."""
    loudest = np.full(size + 2 * reach, LEVEL_FLOOR_DB)
    for third in thirds:
        loudest = np.maximum(loudest, _window(third.level, -reach, size + reach, LEVEL_FLOOR_DB))
    return _running_max(loudest, 2 * reach + 1)


def link(
    lane: Recording,
    other: Recording,
    thirds: Iterable[Recording],
    settings: LatencySettings,
    check: Callable[[], None] = lambda: None,
) -> _Link | None:
    """The lane's lag path behind ``other``, from the bleed in both directions; None without a copy.

    With path delays ``d`` the lane's voice on the other mic reads latency less ``d``, and the
    other's voice on the lane's mic reads latency plus ``d``. When both are heard and agree
    within the deadband there is no path to speak of. Otherwise only a direct track that
    trails its copy proves latency (:mod:`~podcast_mcp.engines.bleed_latency`). A path delay
    does not step, so trailing for ``TRAILING_SHARE`` of the talk proves it for all of it.

    The first search is wide; the second covers the lags the first one used, or would with steps
    allowed anywhere, so fewer frames are lost to a talker who is merely near. ``check`` runs
    before each solve and raises to stop.
    """
    blocks, smallest = lane.blocks, _smallest(settings)
    wide = _wide_reach(max(lane.level.size, other.level.size))
    thirds = list(thirds)
    # A loudspeaker's echo rings on after its talker pauses. The lane is only heard talking where
    # the other recording's own talker is not louder close by.
    crowd = {
        talks: _crowd(other.level.size, [*thirds, other] if talks else thirds, wide)
        for talks in (True, False)
    }

    def fits(talks: bool, centre: int, reach: int) -> Evidence:
        check()
        return block_fits(
            lane.level,
            other.level,
            blocks,
            lane_talks=talks,
            other_over_lane_db=other.reference_db - lane.reference_db,
            crowd=crowd[talks],
            centre=centre,
            reach=reach,
        )

    heard: dict[bool, tuple[Evidence, LagPath]] = {}
    for talks in (True, False):
        whole = fits(talks, 0, wide)
        found = solve_path(whole, blocks, settings)
        if found.correlation < MIN_CORRELATION or found.gain <= 0:
            continue
        nulls = (_null_gain(fits(talks, n * wide, wide), blocks, smallest) for n in NULL_SHIFTS)
        if found.gain <= NULL_MARGIN * max(nulls):
            continue
        free = solve_path(whole, blocks.anywhere(), settings)
        lags = np.append(found.lag_hops(blocks.middle), free.lag_hops(blocks.middle))
        low, high = int(lags.min()), int(lags.max())
        margin = round(SEARCH_SEC / HOP_SEC)
        near = fits(talks, (low + high) // 2, (high - low + 1) // 2 + margin)
        heard[talks] = near, solve_path(near, blocks, settings)
    if not heard:
        return None
    talks = max(heard, key=lambda t: heard[t][1].gain)
    evidence, path = heard[talks]
    lags = path.lag_hops(blocks.middle)
    dead = settings.deadband_sec / HOP_SEC
    # Latency reads from the lane's own voice when it trails, from the other's when it leads.
    sign = 1 if talks else -1

    def trails(behind: np.ndarray) -> bool:
        """Later than its copy at times, or never ahead of it: a path delay does neither."""
        most, least = (
            _middle(behind, path.weight, q) for q in (1 - TRAILING_SHARE, TRAILING_SHARE)
        )
        return most > dead or least >= -dead

    latency = 0 if trails(sign * lags) else None
    if (not talks) not in heard:
        return _Link(evidence, path, latency)
    second, reverse = heard[not talks]
    apart = round(_middle(reverse.lag_hops(blocks.middle) - lags, reverse.weight))
    mutual = abs(apart) <= dead
    if mutual:
        latency = round(apart / 2)
    elif latency is None and trails(-sign * (lags + apart)):
        latency = apart
    pooled = evidence.plus(second, apart)
    return _Link(pooled, solve_path(pooled, blocks, settings), latency, mutual)


def _wide_reach(size: int) -> int:
    """Hops searched either side of zero: a lag, a step as large, and half the fastest drift."""
    return round((2 * MAX_LAG_SEC + MAX_LINEAR_DRIFT_RATE * size * HOP_SEC / 2) / HOP_SEC)


@dataclass(frozen=True)
class LaneClock:
    """A lane's latency behind the reference recording over its whole file.

    ``unsure_sec`` is the talk whose lag another path tells about as well, ``uncut_sec`` the talk
    that steps with no silence to cut in. ``mutual`` is set when the lane and a recording on
    the clock hear each other and agree.
    """

    path: LagPath
    blocks: Blocks
    unsure_sec: float
    uncut_sec: float
    mutual: bool

    @property
    def heard_sec(self) -> float:
        """How much talk the path was measured on."""
        return float(self.path.weight.sum()) * INDEPENDENT_SEC

    def latency_sec(self, source_sec: float) -> float:
        """The latency at a file second."""
        block = np.searchsorted(self.blocks.bounds, source_sec / HOP_SEC, side="right") - 1
        level = self.path.levels[int(np.clip(block, 0, self.blocks.count - 1))]
        return float(level) * HOP_SEC + self.path.rate * (source_sec - self.path.origin_sec)

    def segments(self) -> tuple[LagSegment, ...]:
        """The levels as pieces of the file, each step mid-silence, clear of the voice either side.

        The shift leaves the rate out (it is the timing map's ``drift_ppm``).
        """
        levels, weight = self.path.levels, self.path.weight
        firsts = np.flatnonzero(np.diff(levels, prepend=levels[0] - 1))
        out = []
        for a, b in itertools.pairwise([*firsts.tolist(), levels.size]):
            quiet = start = None
            if a:
                first, end = (self.blocks.quiet[a] * HOP_SEC).tolist()
                later = float(levels[a] - levels[a - 1]) * HOP_SEC
                skip = max(0.0, later)
                at = (first + end - skip) / 2
                quiet = first, end
                # A timing step of ``-later`` starts at the segment's start less half of it.
                start = at + later / 2
            out.append(
                LagSegment(
                    start_sec=start or 0.0,
                    shift_sec=-float(levels[a]) * HOP_SEC,
                    frames=round(float(weight[a:b].sum()) * INDEPENDENT_SEC / HOP_SEC),
                    correlation=round(self.path.correlation, 3),
                    gap_sec=quiet,
                )
            )
        return tuple(out)


def _on_clock(lane: Recording, path: LagPath) -> Recording:
    """The lane's envelope where the reference's clock puts it."""
    lags = np.repeat(path.lag_hops(lane.blocks.middle), np.diff(lane.blocks.bounds))
    at = np.arange(lane.level.size) - lags
    level = np.full(max(int(at.max()) + 1, 1), LEVEL_FLOOR_DB)
    level[at[at >= 0]] = lane.level[at >= 0]
    return replace(lane, level=level)


def _pooled(
    anchor: _Link, links: Sequence[_Link], blocks: Blocks, settings: LatencySettings
) -> LagPath:
    """The lane's latency from every link: one buffer moves all of them alike, so scores add.

    A link that sits elsewhere than the anchor by more than the tolerance, both telling the
    latency, contradicts it and is left out.
    """
    lags = anchor.path.lag_hops(blocks.middle)
    evidence, path = anchor.evidence, anchor.path
    for found in links:
        if found is anchor:
            continue
        apart = round(_middle(found.path.lag_hops(blocks.middle) - lags, found.path.weight))
        if found.latency_hops is not None:
            off = apart + found.latency_hops - (anchor.latency_hops or 0)
            if abs(off) * HOP_SEC > settings.tolerance_sec:
                continue
        evidence = evidence.plus(found.evidence, apart)
    if evidence is not anchor.evidence:
        path = solve_path(evidence, blocks, settings)
    # A step under someone else's voice has no silence to go in. Allowed anywhere, the same
    # search shows where that leaves the lane off.
    free = solve_path(evidence, blocks.anywhere(), settings)
    off = np.abs(free.lag_hops(blocks.middle) - path.lag_hops(blocks.middle))
    uncut = path.uncut | (off * HOP_SEC > settings.tolerance_sec)
    return replace(path, levels=path.levels + (anchor.latency_hops or 0), uncut=uncut)


@dataclass(frozen=True)
class SessionClock:
    """The recording the others are measured against and each lane's latency behind it.

    ``stepping`` is set when the reference had to stay although its own latency steps,
    ``set_aside`` names the usual reference when another recording took its place.
    """

    reference: str
    lanes: dict[str, LaneClock]
    stepping: bool
    set_aside: str | None


def solve_session(
    recordings: Mapping[str, Recording],
    preferred: Sequence[str],
    settings: LatencySettings,
    *,
    pinned: bool,
    full_band: Callable[[str], Blocks],
    check: Callable[[], None] = lambda: None,
) -> SessionClock | None:
    """Every lane's latency when any lane steps or drifts, else None.

    ``preferred`` lists the recordings, the usual reference first. A buffer that steps does so
    against every other recording while the others hold steady among themselves, so the usual
    reference keeps the job unless it steps and another recording holds steady with more
    (always when ``pinned``). ``full_band`` gives a stepping lane's silences
    with the sibilants a low decode rate hides, since its steps have to fall in them. ``check``
    runs between solves and raises to stop.

    Lanes join the clock outward from the reference. A lane that moves is then read against
    every other lane on the clock.
    """
    links: dict[tuple[str, str], _Link | None] = {}
    lanes = dict(recordings)

    def thirds(*pair: str) -> list[Recording]:
        return [recordings[track] for track in recordings if track not in pair]

    def between(lane: str, other: str) -> _Link | None:
        key = other if other == reference else f"{other} placed"
        if (lane, key) not in links:
            links[lane, key] = link(lanes[lane], clock[other], thirds(lane, other), settings, check)
        return links[lane, key]

    steady = dict.fromkeys(preferred, 0)
    steps: set[str] = set()
    moving: set[frozenset[str]] = set()
    for first, second in itertools.combinations(preferred, 2):
        # The other track's steps fall anywhere in this lane's speech, so none is ruled out.
        free = replace(lanes[second], blocks=lanes[second].blocks.anywhere())
        found = link(free, lanes[first], thirds(first, second), settings, check)
        if found is None:
            continue
        if found.path.steady:
            links[second, first] = found
        else:
            moving.add(frozenset((first, second)))
        if found.path.steps:
            steps |= {first, second}
        else:
            steady[first] += 1
            steady[second] += 1
    if not moving:
        return None
    reference = calmest = preferred[0]
    if reference in steps:
        calmest = max(preferred, key=lambda track: steady[track])
        reference = reference if pinned else calmest
    stepping = steady[reference] < steady[calmest]
    clock = {reference: lanes[reference]}
    for track in preferred[1:] if reference == preferred[0] else preferred:
        pairs = [pair for pair in moving if track in pair]
        if track != reference and pairs and links.get((track, reference)) is None:
            lanes[track] = replace(lanes[track], blocks=full_band(track))
    solved: dict[str, LaneClock] = {}
    used: dict[str, set[str]] = {}

    def solve(track: str) -> bool:
        others = sorted(set(clock) - {track}, key=lambda t: (t != reference, t))
        found = [one for other in others if (one := between(track, other))]
        anchor = next((one for one in found if one.latency_hops is not None), None)
        if anchor is None:
            return False
        check()
        path = _pooled(anchor, found, lanes[track].blocks, settings)
        talk = np.add.reduceat(lanes[track].level > PEER_OPEN_DB, lanes[track].blocks.bounds[:-1])
        solved[track] = LaneClock(
            path,
            lanes[track].blocks,
            unsure_sec=float(talk[path.unsure & ~path.uncut].sum()) * HOP_SEC,
            uncut_sec=float(talk[path.uncut].sum()) * HOP_SEC,
            mutual=any(one.mutual for one in found),
        )
        used[track] = set(others)
        return True

    pending = [track for track in preferred if track != reference]
    while ready := [track for track in pending if solve(track)]:
        clock |= {track: _on_clock(lanes[track], solved[track].path) for track in ready}
        pending = [track for track in pending if track not in ready]
    for track, lane in list(solved.items()):
        if not lane.path.steady and used[track] < set(clock) - {track}:
            solve(track)
    set_aside = preferred[0] if reference != preferred[0] else None
    return SessionClock(reference, solved, stepping, set_aside)
