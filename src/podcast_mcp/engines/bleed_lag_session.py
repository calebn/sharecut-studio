"""Every lane's latency behind one reference recording, from the bleed between them (#5589).

:func:`link` reads one pair of recordings in both directions and says whether the lag it finds
can only be latency or could be a loudspeaker's. :func:`solve_session` picks the reference and
joins the lanes to its clock through those links. The lag path itself, rate and steps together,
is :func:`podcast_mcp.engines.bleed_lag_path.solve_path`.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

import numpy as np

from podcast_mcp.engines.bleed_lag_levels import MAX_LINEAR_DRIFT_RATE
from podcast_mcp.engines.bleed_lag_path import (
    INDEPENDENT_SEC,
    NULL_MARGIN,
    NULL_SHIFTS,
    Blocks,
    Evidence,
    LagPath,
    block_fits,
    null_gain,
    path_gain,
    running_max,
    smallest_step,
    solve_path,
    talker_frames,
    window_of,
)
from podcast_mcp.engines.bleed_lag_segments import (
    SEARCH_SEC,
    LagSegment,
)
from podcast_mcp.engines.bleed_lag_wave import wave_fits
from podcast_mcp.engines.bleed_latency import (
    HOP_SEC,
    MAX_LAG_SEC,
    LatencySettings,
)
from podcast_mcp.engines.envelope_lag import LEVEL_FLOOR_DB, MIN_CORRELATION, PEER_OPEN_DB

# Share of the talk that has to trail its copy to prove latency for a lane that steps.
TRAILING_SHARE = 0.1


@dataclass(frozen=True)
class Recording:
    """One track's file: its level envelope at its own voice level, cut at its silences.

    ``wave`` is its whitened waveform (:func:`~podcast_mcp.engines.bleed_lag_wave.whitened`),
    a whole number of samples per envelope frame. ``shift_hops`` is how much later than in the
    file each envelope frame plays on the timeline now.
    """

    level: np.ndarray
    blocks: Blocks
    reference_db: float
    wave: np.ndarray
    shift_hops: np.ndarray


@dataclass(frozen=True)
class Link:
    """What one other recording says about a lane: pooled scores and the path they give.

    ``latency_hops`` turns the path's lag into the lane's latency; None when a loudspeaker path
    explains the lag as well as latency does. ``mutual`` is set when each voice is heard on the
    other's mic and both copies tell the same lag, which leaves no room for a loudspeaker.
    """

    evidence: Evidence
    path: LagPath
    latency_hops: int | None
    mutual: bool = False


def _middle(values: np.ndarray, weight: np.ndarray, share: float = 0.5) -> float:
    """The value ``share`` of the ``weight`` lies at or below: the weighted median by default."""
    order = np.argsort(values, kind="stable")
    total = np.cumsum(weight[order])
    return float(values[order][np.searchsorted(total, total[-1] * share)]) if total[-1] else 0.0


def _at(evidence: Evidence, lags: np.ndarray) -> np.ndarray:
    """``evidence``'s score of each block at its lags (one row per block)."""
    columns = lags - evidence.centre + evidence.reach
    inside = (columns >= 0) & (columns < evidence.fit.shape[1])
    columns = np.clip(columns, 0, evidence.fit.shape[1] - 1)
    return np.take_along_axis(evidence.fit, columns, axis=1) * inside


def _apart(
    evidence: Evidence, path: LagPath, other: Evidence, blocks: Blocks, settings: LatencySettings
) -> int:
    """How many hops later than ``evidence``, whose path is ``path``, ``other`` reads the lane.

    The shift under which one path explains both best. Two voices seldom share a block, and where
    ``evidence`` says nothing its path is a guess, so scoring ``other`` along it can settle on the
    path's own mistakes. That scoring only nominates three shifts: the best over all blocks, the
    best over the blocks both have something to say about, and the best within the deadband, where
    a room puts it.
    """
    lags = path.lag_hops(blocks.middle)[:, None]
    first = other.centre - other.reach
    shifts = np.arange(first - int(lags.max()), first + other.fit.shape[1] - int(lags.min()))
    scores = _at(other, lags + shifts)
    dead = np.abs(shifts) <= settings.deadband_sec / HOP_SEC
    nominated = {
        int(shifts[np.argmin(total)])
        for total in (
            scores.sum(axis=0),
            np.maximum(scores, _at(evidence, lags)).sum(axis=0),
            np.where(dead, scores.sum(axis=0), np.inf),
        )
    }
    return max(
        sorted(nominated, key=abs),
        key=lambda apart: path_gain(evidence.plus(other, apart), path, blocks, settings),
    )


def _crowd(size: int, thirds: Iterable[Recording], reach: int) -> np.ndarray:
    """The loudest any of ``thirds`` talks within ``reach`` hops of each of ``size`` frames."""
    loudest = np.full(size + 2 * reach, LEVEL_FLOOR_DB)
    for third in thirds:
        loudest = np.maximum(loudest, window_of(third.level, -reach, size + reach, LEVEL_FLOOR_DB))
    return running_max(loudest, 2 * reach + 1)


def link(
    lane: Recording,
    other: Recording,
    thirds: Iterable[Recording],
    settings: LatencySettings,
    check: Callable[[], None] = lambda: None,
) -> Link | None:
    """The lane's lag path behind ``other``, from the bleed in both directions; None without a copy.

    With path delays ``d`` the lane's voice on the other mic reads latency less ``d``, and the
    other's voice on the lane's mic reads latency plus ``d``. When both are heard and agree
    within the deadband there is no path to speak of. Otherwise only a direct track that
    trails its copy proves latency (:mod:`~podcast_mcp.engines.bleed_latency`), and it has to trail
    both in file time and where the clips play. A file that merely starts early trails in file time
    alone, and a lane an earlier run put in place no longer leads where it plays. A path delay does
    not step, so trailing for ``TRAILING_SHARE`` of the talk proves it for all of it.

    The first search is wide; the second covers the lags the first one used, or would with steps
    allowed anywhere, so fewer frames are lost to a talker who is merely near. ``check`` runs
    before each solve and raises to stop.
    """
    blocks, smallest = lane.blocks, smallest_step(settings)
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

    def waves(talks: bool, levels: Evidence) -> Evidence:
        check()
        use = talker_frames(
            lane.level,
            other.level,
            lane_talks=talks,
            other_over_lane_db=other.reference_db - lane.reference_db,
            crowd=crowd[talks],
            centre=levels.centre,
            reach=levels.reach,
        )
        lane_open = (lane.level > PEER_OPEN_DB) | (not talks)
        return wave_fits(lane.wave, other.wave, blocks, levels, lane_open=lane_open, use=use)

    heard: dict[bool, tuple[Evidence, LagPath]] = {}
    for talks in (True, False):
        whole = fits(talks, 0, wide)
        found = solve_path(whole, blocks, settings)
        if found.correlation < MIN_CORRELATION or found.gain <= 0:
            continue
        noise = (null_gain(fits(talks, n * wide, wide), blocks, smallest) for n in NULL_SHIFTS)
        if found.gain <= NULL_MARGIN * max(noise):
            continue
        free = solve_path(whole, blocks.anywhere(), settings)
        lags = np.append(found.lag_hops(blocks.middle), free.lag_hops(blocks.middle))
        near = fits(talks, *_around(lags))
        read = max(
            ((found, solve_path(found, blocks, settings)) for found in (near, waves(talks, near))),
            key=lambda read: read[1].gain,
        )
        if _tells(read[1]):
            heard[talks] = read
    if len(heard) == 1:
        # A few phrases are too little for levels to show a copy in; their waveforms may.
        talks = not next(iter(heard))
        centre, reach = _around(heard[not talks][1].lag_hops(blocks.middle))
        copy = waves(talks, fits(talks, centre, reach))
        path = solve_path(copy, blocks, settings)
        shifts = (centre + n * wide for n in NULL_SHIFTS)
        nulls = [null_gain(waves(talks, fits(talks, at, reach)), blocks, smallest) for at in shifts]
        if path.gain > max(2 * path.step_cost, NULL_MARGIN * max(nulls)):
            heard[talks] = copy, path
    if not heard:
        return None
    talks = max(heard, key=lambda t: heard[t][1].gain)
    evidence, path = heard[talks]
    lags = path.lag_hops(blocks.middle)
    # Read in the talk: a block's middle can lie in the pause before it, ahead of a clip's step.
    talk = _loudest(lane.level, blocks)
    heard_at = path.lag_hops(talk)
    played = heard_at + _shift_at(lane, talk) - _shift_at(other, talk - heard_at)
    dead = settings.deadband_sec / HOP_SEC
    # Latency reads from the lane's own voice when it trails, from the other's when it leads.
    sign = 1 if talks else -1

    def trails(sign: int, later: int = 0) -> bool:
        return all(_trails(sign * (lag + later), path.weight, dead) for lag in (lags, played))

    latency = 0 if trails(sign) else None
    if (not talks) not in heard:
        return Link(evidence, path, latency)
    second, _path = heard[not talks]
    apart = _apart(evidence, path, second, blocks, settings)
    mutual = abs(apart) <= dead
    if mutual:
        latency = round(apart / 2)
    elif latency is None and trails(-sign, apart):
        latency = apart
    pooled = evidence.plus(second, apart)
    return Link(pooled, solve_path(pooled, blocks, settings), latency, mutual)


def _trails(behind: np.ndarray, weight: np.ndarray, dead: float) -> bool:
    """Later than its copy at times, or never ahead of it: a path delay does neither."""
    most, least = (_middle(behind, weight, q) for q in (1 - TRAILING_SHARE, TRAILING_SHARE))
    return most > dead or least >= -dead


def _loudest(level: np.ndarray, blocks: Blocks) -> np.ndarray:
    """The loudest frame of each block."""
    spans = itertools.pairwise(blocks.bounds.tolist())
    return np.array([first + int(np.argmax(level[first:end])) for first, end in spans])


def _shift_at(recording: Recording, frames: np.ndarray) -> np.ndarray:
    """``recording``'s shift at ``frames`` of its file, held past either end."""
    last = recording.shift_hops.size - 1
    return recording.shift_hops[np.clip(np.rint(frames).astype(int), 0, last)]


def _tells(path: LagPath) -> bool:
    """Whether a path explains enough of the talk, and more than two chance steps would."""
    return path.correlation >= MIN_CORRELATION and path.gain > 2 * path.step_cost


def _around(lags: np.ndarray) -> tuple[int, int]:
    """The centre and reach (hops) of a search over ``lags`` with ``SEARCH_SEC`` to spare."""
    low, high = int(lags.min()), int(lags.max())
    return (low + high) // 2, (high - low + 1) // 2 + round(SEARCH_SEC / HOP_SEC)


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
        """The levels as pieces of the file, each step late in its silence.

        A jitter buffer re-times a track when its talker resumes, so until just before then the
        other voices on the lane's mic still play at the old latency.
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
                at = end - skip - min(SEARCH_SEC, (end - first - skip) / 2)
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


def _on_clock(lane: Recording, path: LagPath, reference: Recording) -> Recording:
    """The lane's envelope where the reference's clock puts it, playing where the reference does."""
    lags = np.repeat(path.lag_hops(lane.blocks.middle), np.diff(lane.blocks.bounds))
    at = np.arange(lane.level.size) - lags
    level = np.full(max(int(at.max()) + 1, 1), LEVEL_FLOOR_DB)
    level[at[at >= 0]] = lane.level[at >= 0]
    hop = lane.wave.size // lane.level.size
    wave = np.zeros((level.size, hop), dtype=lane.wave.dtype)
    wave[at[at >= 0]] = lane.wave.reshape(-1, hop)[at >= 0]
    shift = _shift_at(reference, np.arange(level.size))
    return replace(lane, level=level, wave=wave.ravel(), shift_hops=shift)


def _pooled(
    anchor: Link, links: Sequence[Link], blocks: Blocks, settings: LatencySettings
) -> LagPath:
    """The lane's latency from every link: one buffer moves all of them alike, so scores add.

    A link that sits elsewhere than the anchor by more than the tolerance, both telling the
    latency, contradicts it and is left out.
    """
    evidence, path = anchor.evidence, anchor.path
    for found in links:
        if found is anchor:
            continue
        apart = _apart(anchor.evidence, anchor.path, found.evidence, blocks, settings)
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

    @property
    def steady(self) -> bool:
        """Whether no lane steps or drifts."""
        return all(lane.path.steady for lane in self.lanes.values())


def solve_session(
    recordings: Mapping[str, Recording],
    preferred: Sequence[str],
    settings: LatencySettings,
    *,
    pinned: bool,
    full_band: Callable[[str], Blocks],
    check: Callable[[], None] = lambda: None,
    report: Callable[[str, str], None] = lambda lane, other: None,
    expect: Callable[[str], None] = lambda track: None,
) -> SessionClock:
    """Every lane's latency behind one reference; a lane no copy reaches is left out.

    ``preferred`` lists the recordings, the usual reference first. A buffer that steps does so
    against every other recording while the others hold steady among themselves, so the usual
    reference keeps the job unless it steps and another recording holds steady with more
    (always when ``pinned``). ``full_band`` gives a stepping lane's silences
    with the sibilants a low decode rate hides, since its steps have to fall in them. ``check``
    runs between solves and raises to stop; ``report`` hears which two recordings are compared next.

    Lanes join the clock outward from the reference. A lane that moves is then read against
    every other lane on the clock.
    """
    links: dict[tuple[str, str], Link | None] = {}
    lanes = dict(recordings)

    def thirds(*pair: str) -> list[Recording]:
        return [recordings[track] for track in recordings if track not in pair]

    def between(lane: str, other: str) -> Link | None:
        key = other if other == reference else f"{other} placed"
        if (lane, key) not in links:
            report(lane, other)
            links[lane, key] = link(lanes[lane], clock[other], thirds(lane, other), settings, check)
        return links[lane, key]

    steady = dict.fromkeys(preferred, 0)
    steps: set[str] = set()
    moving: set[frozenset[str]] = set()
    deferred: list[str] = []
    usual_aside = False
    usual = preferred[0]

    def reached(track: str) -> bool:
        return (track, usual) in links or any(track in pair for pair in moving)

    for first, second in itertools.combinations(preferred, 2):
        if first != usual and usual not in steps and reached(first) and reached(second):
            continue
        # The other track's steps fall anywhere in this lane's speech, so none is ruled out.
        free = replace(lanes[second], blocks=lanes[second].blocks.anywhere())
        report(second, first)
        found = link(free, lanes[first], thirds(first, second), settings, check)
        if found is None:
            continue
        if found.path.steady:
            links[second, first] = found
        else:
            moving.add(frozenset((first, second)))
            if first == usual:
                if pinned or len(preferred) <= 2 or steady[usual]:
                    expect(second)
                else:
                    deferred.append(second)
        if found.path.steps:
            steps |= {first, second}
        else:
            steady[first] += 1
            steady[second] += 1
            if first == usual:
                while deferred:
                    expect(deferred.pop(0))
            elif not pinned and not usual_aside and usual in steps and not steady[usual]:
                usual_aside = True
                deferred.clear()
                expect(usual)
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
        clock |= {
            track: _on_clock(lanes[track], solved[track].path, lanes[reference]) for track in ready
        }
        pending = [track for track in pending if track not in ready]
    for track, lane in list(solved.items()):
        if not lane.path.steady and used[track] < set(clock) - {track}:
            solve(track)
    set_aside = preferred[0] if reference != preferred[0] else None
    return SessionClock(reference, solved, stepping, set_aside)
