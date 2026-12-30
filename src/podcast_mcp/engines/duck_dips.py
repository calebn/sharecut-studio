"""The dips of an earlier ducking run, read back from the volume points that it wrote.

A run saves its points and no settings. The depth and the ramps can be read from the points, and
what is read counts only when it gives those same points again. So dips that somebody edited, and
ones that a cut went through, are left to the person. How long the bed stays low after the last
word can't be read, nor the settings that merge or skip dips: those are the usual ones.

A dip leaves no points where the bed is silent anyway, like past the end of its clip. There it is
known from the speech, so it is back when the bed is. Where the points don't tell the settings,
one that changes no level keeps them in its id.
"""

from __future__ import annotations

import itertools
import math
import statistics
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import astuple, replace
from typing import NamedTuple

from podcast_mcp.engines.ducking import (
    BASE_PREFIX,
    DEFAULT_ATTACK_SEC,
    DEFAULT_RELEASE_SEC,
    GENERATED_PREFIX,
    MIX_DUCK_BASE_PREFIX,
    MIX_DUCK_GENERATED_PREFIX,
    USER_PREFIX,
    DuckingParams,
    EnvPoint,
    base_value,
    dialogue_activity,
    generated_point_id,
    plan_envelope,
    restore_base,
    speech_regions,
)
from podcast_mcp.engines.envelope_ids import id_settings
from podcast_mcp.engines.envelope_owner import base_points, loosened
from podcast_mcp.engines.ranges import merge_timeline_ranges
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.models import EpisodeProject, TrackRole
from podcast_mcp.models.pending_ops import ENVELOPE_POINTS_MAX
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.intervals import (
    HalfOpenIntervalIndex,
    intersect_intervals,
    merge_intervals,
    subtract_intervals,
)

_EPS = 1e-9
_SAME_MOMENT = 5e-6
_SAME_LEVEL = 1e-5
_AT_DEPTH = 1e-6
_NEAR_DEPTH = 1e-3
_SAME_SETTING = 1e-4
#: A dip or a pause this short tells nothing.
_SHORT = 0.002
#: Settings are kept in an id in millionths of a second and of a decibel.
_PER_UNIT = 1_000_000
_DIP_PREFIXES = (GENERATED_PREFIX, BASE_PREFIX)
_MIX_DIP_PREFIXES = (MIX_DUCK_GENERATED_PREFIX, MIX_DUCK_BASE_PREFIX)
_MADE_PREFIXES = (GENERATED_PREFIX, MIX_DUCK_GENERATED_PREFIX)

Spans = Sequence[tuple[float, float]]


def has_own_dips(points: Sequence[EnvPoint]) -> bool:
    """Whether someone ran ducking on the track, which the mix's own dips don't replace."""
    return any(point.id.startswith(_DIP_PREFIXES) for point in points)


def _renamed(
    points: Sequence[EnvPoint], old: tuple[str, str], new: tuple[str, str]
) -> list[EnvPoint]:
    return [
        next(
            (
                p._replace(id=b + p.id[len(a) :])
                for a, b in zip(old, new, strict=True)
                if p.id.startswith(a)
            ),
            p,
        )
        for p in points
    ]


def as_mix_dips(points: Sequence[EnvPoint]) -> list[EnvPoint]:
    """Dips as the mix's own, which its next run replaces."""
    return _renamed(points, _DIP_PREFIXES, _MIX_DIP_PREFIXES)


class DipRun(NamedTuple):
    params: DuckingParams
    #: Where the bed is seen all the way down, from the first word until the hold after the last.
    low: list[tuple[float, float]]
    #: The last point of a dip: past the episode's end a run writes none.
    until: float
    by_mix: bool
    #: The volume without the dips, and where that is no louder than they are.
    curve: list[EnvPoint]
    silent: list[tuple[float, float]]

    def again(self, low: Spans, base: Sequence[EnvPoint], duration: float) -> list[EnvPoint] | None:
        """``base`` with the bed all the way down at ``low``."""
        params = replace(self.params, hold_sec=0.0, min_gap_sec=0.0, min_speech_sec=0.0)
        return _laid(low, params, base, duration)


def _laid(
    spans: Spans, params: DuckingParams, base: Sequence[EnvPoint], duration: float
) -> list[EnvPoint] | None:
    """``base`` with dips under ``spans``; None when they don't fit in it."""
    try:
        return plan_envelope(spans, base, params, duration, ENVELOPE_POINTS_MAX).points
    except CodedValueError:
        return None


def read_dips(points: Sequence[EnvPoint]) -> DipRun | None:
    """The run that wrote the dips of a curve; None when it has none, or not as a run wrote them."""
    if not any(p.id.startswith((*_DIP_PREFIXES, *_MIX_DIP_PREFIXES)) for p in points):
        return None
    by_mix = not has_own_dips(points)
    kept = next(filter(None, map(_kept_settings, points)), None)
    plain = _renamed(without_settings(points), _MIX_DIP_PREFIXES, _DIP_PREFIXES)
    base, _ = restore_base(plain)
    if any(p.id.startswith(USER_PREFIX) for p in base):
        return None
    dips = [p for p in plain if p.id.startswith(_DIP_PREFIXES)]
    params = kept or _seen_settings(plain, dips, base)
    if params is None:
        return None
    silent = _silent_spans(base, params.gain + _AT_DEPTH)
    low = subtract_intervals(
        [(a, b) for a, b in _low_spans(plain, params.gain, silent) if b - a > _SHORT], silent
    )
    until = dips[-1].time if dips else 0.0
    run = DipRun(params, low, until, by_mix, base, silent)
    if not low and kept is None:
        return None
    again = run.again(low, base, until)
    return run if again is not None and _same_curve(again, plain, run) else None


def _seen_settings(
    points: Sequence[EnvPoint], dips: Sequence[EnvPoint], base: Sequence[EnvPoint]
) -> DuckingParams | None:
    times = [p.time for p in base]
    lower = [p.value for p in dips if p.value < base_value(times, base, p.time) - _EPS]
    if not lower or min(lower) <= 0.0:
        return None
    # Where a dip meets a bed that was lower still, the point is a rounding error off the depth.
    lowest = statistics.mode(v for v in lower if v <= min(lower) + _AT_DEPTH)
    low = _low_spans(points, lowest)
    return DuckingParams(
        depth_db=_depth_db(lowest),
        attack_sec=_ramp(points, lowest, [a for a, _ in low], -1, DEFAULT_ATTACK_SEC),
        release_sec=_ramp(points, lowest, [b for _, b in low], 1, DEFAULT_RELEASE_SEC),
    )


def _kept_settings(point: EnvPoint) -> DuckingParams | None:
    numbers = next(
        (found for prefix in _MADE_PREFIXES if (found := id_settings(prefix, point.id))), None
    )
    # One that somebody dragged or retyped is theirs.
    if numbers is None or base_points(loosened([point])):
        return None
    depth, attack, release, hold, gap, speech = (int(number) / _PER_UNIT for number in numbers)
    return DuckingParams(-depth, attack, hold, release, min_gap_sec=gap, min_speech_sec=speech)


def with_settings(points: Sequence[EnvPoint], params: DuckingParams) -> list[EnvPoint]:
    """``points`` of a run with ``params``, and one that keeps those if the rest doesn't tell them.

    It is right on the first point, so it changes no level.
    """
    seen = read_dips(points)
    if (seen is not None and _alike(params, seen.params)) or len(points) >= ENVELOPE_POINTS_MAX:
        return list(points)
    settings = (
        *(-params.depth_db, params.attack_sec, params.release_sec, params.hold_sec),
        *(params.min_gap_sec, params.min_speech_sec),
    )
    numbers = [str(round(setting * _PER_UNIT)) for setting in settings]
    _, time, value = points[0] if points else EnvPoint("", 0.0, 1.0)
    return [EnvPoint(":".join([generated_point_id(time, value), *numbers]), time, value), *points]


def without_settings(points: Sequence[EnvPoint]) -> list[EnvPoint]:
    """The curve without the point that keeps the settings of a run, which plays nothing."""
    return [p for p in points if _kept_settings(p) is None]


def keep_settings(points: Sequence[EnvPoint], saved: Sequence[EnvPoint]) -> list[EnvPoint]:
    """``points`` after an edit, with the settings that ``saved`` kept right on the first of them.

    Left where it was, their point would be heard once the one under it changed or went.
    """
    params = next(filter(None, map(_kept_settings, saved)), None)
    if params is None:
        return list(points)
    kept = with_settings(without_settings(points), params)
    return kept if has_own_dips(saved) else as_mix_dips(kept)


def _same_curve(a: Sequence[EnvPoint], b: Sequence[EnvPoint], run: DipRun) -> bool:
    """Whether both play the same, as far as the dips that are seen tell.

    Beside where the bed is silent, the ramp of a dip that is not seen can show.
    """
    a_times, b_times = [p.time for p in a], [p.time for p in b]
    ramps = HalfOpenIntervalIndex.build(
        span
        for start, end in run.silent
        for span in (
            (start - run.params.attack_sec - _SAME_MOMENT, start),
            (end, end + run.params.release_sec + _SAME_MOMENT),
        )
    )
    return all(
        abs(base_value(a_times, a, time) - base_value(b_times, b, time)) <= _SAME_LEVEL
        for at in {*a_times, *b_times}
        if not ramps.overlaps(at - _EPS, at + _EPS)
        for time in (math.nextafter(at, -math.inf), at)
    )


def _silent_spans(curve: Sequence[EnvPoint], level: float) -> list[tuple[float, float]]:
    """Where the curve is at ``level`` or below."""
    if not curve:
        return []
    ends = [
        curve[0]._replace(time=-math.inf),
        *curve,
        curve[-1]._replace(time=math.inf),
    ]
    spans: list[tuple[float, float]] = []
    for left, right in itertools.pairwise(ends):
        start, end = left.time, right.time
        if min(left.value, right.value) > level or start >= end:
            continue
        if max(left.value, right.value) > level:
            crossing = start + (end - start) * (left.value - level) / (left.value - right.value)
            start, end = (crossing, end) if left.value > level else (start, crossing)
        spans.append((start, end))
    return merge_intervals(spans)


def _depth_db(gain: float) -> float:
    return round(20.0 * math.log10(gain), 6)


def _low_spans(
    points: Sequence[EnvPoint], lowest: float, silent: Spans = ()
) -> list[tuple[float, float]]:
    """From the first to the last point at the depth, for each dip.

    One that begins or ends where the bed goes ``silent`` has a point there. Its time is rounded,
    and its level with it.
    """
    edges = [edge for span in silent for edge in span]

    def at_depth(point: EnvPoint) -> bool:
        off = abs(point.value - lowest)
        return off <= _AT_DEPTH or (off <= _NEAR_DEPTH and _has(edges, point.time))

    spans: list[tuple[float, float]] = []
    inside = False
    for point in points:
        if point.id.startswith(_DIP_PREFIXES) and at_depth(point):
            spans[-1:] = (
                [(spans[-1][0], point.time)] if inside else [*spans[-1:], (point.time,) * 2]
            )
            inside = True
        elif point.value > lowest + _AT_DEPTH:
            inside = False
    return spans


def _ramp(
    points: Sequence[EnvPoint], lowest: float, ends: Sequence[float], step: int, usual: float
) -> float:
    """How long the bed takes between its level and the depth, on one side of the dips."""
    at = {p.time: i for i, p in enumerate(points) if abs(p.value - lowest) <= _AT_DEPTH}
    found: list[float] = []
    for end in ends:
        index = at[end] + step
        if not 0 <= index < len(points) or points[index].value <= lowest + _AT_DEPTH:
            continue
        # The point next to the depth lies on the ramp, also where the bed was not that loud.
        beside = points[index]
        whole = (max(1.0, beside.value) - lowest) / (beside.value - lowest)
        found.append(whole * abs(beside.time - end))
    if not found:
        return usual
    length = statistics.median_low(found)
    return usual if abs(length - usual) <= _SAME_SETTING else round(length, 6)


class Voice(NamedTuple):
    #: Where words are heard, on the timeline.
    spans: Spans
    muted: bool


class Talk(NamedTuple):
    voices: Sequence[Voice]
    #: How long the episode is.
    duration: float


def talk_in(project: EpisodeProject) -> Talk:
    """What the voices of an episode say now, for ``follow_speech``."""
    voices = [
        Voice(dialogue_activity(project, [track.id]), track.muted)
        for track in project.tracks
        if track.role is TrackRole.DIALOGUE
    ]
    return Talk(voices, timeline_duration_sec(project))


def follow_speech(
    points: Sequence[EnvPoint], base: Sequence[EnvPoint], talk: Talk
) -> list[EnvPoint] | None:
    """``base`` with the dips of the run that ``points`` hold, where the speech is now.

    Dips stay where they are while they sit on the speech, or when somebody took one out. The
    mix's own do too, since it lays them again itself. None when no run can be read.
    """
    run = read_dips(points)
    if run is None:
        return None
    speech = _Speech.of(run, talk)
    placed = len(speech.placed())
    told = speech.told(placed, talk.duration)
    in_place = run.low and placed == len(run.low)
    nothing_to_tell = run.by_mix or not speech.starts or not (run.low or told.heard)
    if in_place or nothing_to_tell or speech.left_out(told):
        if list(base) == run.curve:
            return list(points)
        low = merge_intervals([*run.low, *speech.unseen(told.regions)])
        laid = run.again(low, base, max(run.until, talk.duration))
    else:
        laid = _laid(told.heard, run.params, base, talk.duration) if told.heard else None
    if laid is None:
        return None
    if list(base) == run.curve and _same_curve(laid, points, run):
        return list(points)
    laid = with_settings(laid, run.params)
    return as_mix_dips(laid) if run.by_mix else laid


def _regions(spans: Spans, params: DuckingParams, duration: float) -> list[tuple[float, float]]:
    """Where a run has the bed all the way down for ``spans`` of speech."""
    return [(a, b + params.hold_sec) for a, b in speech_regions(spans, params, duration)]


def _alike(params: DuckingParams, seen: DuckingParams) -> bool:
    pairs = zip(astuple(params), astuple(seen), strict=True)
    return all(abs(a - b) <= _SAME_SETTING for a, b in pairs)


class _Pair(NamedTuple):
    """A dip and the stretch of speech that it went down for."""

    dip: int
    region: int
    #: How much later the dip is.
    by: float


class _Told(NamedTuple):
    """What the dips of an earlier run are for, as far as they tell."""

    #: The words that the bed goes down for, and where it is all the way down for them.
    heard: list[tuple[float, float]]
    regions: list[tuple[float, float]]
    #: Which of the regions each dip went down for, without the ones where a cut hides that.
    pairs: list[_Pair]


class _Speech(NamedTuple):
    """Where words begin and end, beside the dips of an earlier run."""

    run: DipRun
    voices: Sequence[Voice]
    starts: list[float]
    ends: list[float]
    #: Where any of the voices would have the bed down.
    talk: HalfOpenIntervalIndex
    silent: HalfOpenIntervalIndex

    @classmethod
    def of(cls, run: DipRun, talk: Talk) -> _Speech:
        everyone = merge_timeline_ranges(sorted(s for v in talk.voices for s in v.spans))
        return cls(
            run,
            talk.voices,
            sorted(start for voice in talk.voices for start, _ in voice.spans),
            sorted(end for voice in talk.voices for _, end in voice.spans),
            HalfOpenIntervalIndex.build(_regions(everyone, run.params, talk.duration)),
            HalfOpenIntervalIndex.build(run.silent),
        )

    def placed(self) -> list[tuple[float, float]]:
        """The dips before the first one that doesn't begin and end with words."""
        on_words = itertools.takewhile(
            lambda dip: self._begins(dip[0]) and self._stops(dip[1]) and self._goes_on(dip),
            self.run.low,
        )
        return list(on_words)

    def told(self, placed: int, duration: float) -> _Told:
        """What the dips are for, of which the first ``placed`` are still on their words.

        A voice that is muted now counts when more dips begin and end with words with it, or
        when none does without it.
        """

        def reading(with_muted: bool) -> _Told:
            spans = [s for v in self.voices if self._led(v, placed, with_muted) for s in v.spans]
            heard = merge_timeline_ranges(sorted(spans))
            regions = _regions(heard, self.run.params, duration)
            return _Told(heard, regions, self._pairs(regions, placed))

        without = reading(with_muted=False)
        if not any(voice.muted for voice in self.voices):
            return without
        counted, known = reading(with_muted=True), len(self._whole(without))
        return without if known and known >= len(self._whole(counted)) else counted

    def _led(self, voice: Voice, placed: int, with_muted: bool) -> bool:
        """Whether the bed went down for this voice, as far as the first ``placed`` dips tell.

        Ducking can be told to follow only some of the voices, and one can be muted since.
        """
        until = self.run.low[placed - 1][1] if placed else 0.0
        before = subtract_intervals([(a, b) for a, b in voice.spans if b <= until], self.run.silent)
        spoken = sum(b - a for a, b in before)
        ducked = sum(b - a for a, b in intersect_intervals(before, self.run.low))
        return ducked >= spoken / 2 if spoken else with_muted or not voice.muted

    def unseen(self, regions: Spans) -> list[tuple[float, float]]:
        """Where the bed would be down for ``regions`` of speech if it was not silent there.

        Not for speech that it plays on under where it is heard: that dip was taken out.
        """
        dips = HalfOpenIntervalIndex.build(self.run.low)
        hidden = [
            (a, b)
            for a, b in regions
            if dips.overlaps(a - _SHORT, b + _SHORT) or not self._plays_in((a, b))
        ]
        return intersect_intervals(hidden, self.run.silent)

    def _plays_in(self, region: tuple[float, float]) -> bool:
        return any(b - a > _SHORT for a, b in subtract_intervals([region], self.run.silent))

    def _whole(self, told: _Told) -> set[int]:
        """The dips that begin and end with words, also where a cut was between those."""
        low, moved = self.run.low, [pair.by for pair in told.pairs]
        return {
            pair.dip
            for n, pair in enumerate(told.pairs)
            if 0 <= pair.dip < len(low)
            and all(
                _has(sorted(at + by for by in moved[n - 1 : n + 2]), end)
                for at, end in zip(told.regions[pair.region], low[pair.dip], strict=True)
            )
        }

    def left_out(self, told: _Told) -> bool:
        """Whether somebody took a dip out, so that the bed plays on under speech.

        No dip can have been for that speech, wherever between the known ones it was before the
        cut. A dip that begins and ends with other words was not either.
        """
        low, regions, pairs = self.run.low, told.regions, told.pairs
        whole = self._whole(told)
        others = HalfOpenIntervalIndex.build(d for i, d in enumerate(low) if i not in whole)
        for left, right in itertools.pairwise(pairs):
            least, most = sorted((left.by, right.by))
            for start, end in regions[left.region + 1 : right.region]:
                heard = all(self._plays_in((start + by, end + by)) for by in (least, most))
                if heard and not others.overlaps(start + least - _SHORT, end + most + _SHORT):
                    return True
        return False

    def _pairs(self, regions: Spans, placed: int) -> list[_Pair]:
        """What is known of which of ``regions`` each dip went down for, after a cut.

        Beside the first ``placed`` dips, that is told by how long they are, or by one end when
        the next dip on that side is known. One pair more stands for the start of the episode,
        and one for its end when it is known how much was cut before that.
        """
        low = self.run.low
        starts, ends = [start for start, _ in regions], [end for _, end in regions]
        found = {-1: _Pair(-1, -1, 0.0)}
        if regions:
            for dip, (start, _) in enumerate(low[:placed]):
                found[dip] = _Pair(dip, max(bisect_right(starts, start + _SHORT) - 1, 0), 0.0)
        found |= {pair.dip: pair for pair in _as_long(low, regions, found[max(found)])}
        if (cut := self._cut_by_the_end(starts, ends, found[max(found)])) is not None:
            found[len(low)] = _Pair(len(low), len(regions), cut)
        for dips, step in ((range(placed, len(low)), -1), (range(len(low) - 1, placed - 1, -1), 1)):
            for dip in dips:
                if dip in found or (known := found.get(dip + step)) is None:
                    continue
                region = _index(starts, low[dip][0] - known.by)
                if region is None:
                    region = _index(ends, low[dip][1] - known.by)
                if region is not None:
                    found[dip] = _Pair(dip, region, known.by)
        return [found[dip] for dip in sorted(found)]

    def _cut_by_the_end(
        self, starts: Sequence[float], ends: Sequence[float], known: _Pair
    ) -> float | None:
        """How much earlier the words are now at the last dip, the least that fits it.

        ``known`` is the last dip whose words are known.
        """
        low = self.run.low
        if known.dip == len(low) - 1:
            return known.by if low else None
        start, end = low[-1]
        times, time = (starts, start) if self._cut_off(end) else (ends, end)
        region = bisect_right(times, time - known.by + _SAME_MOMENT) - 1
        return time - times[region] if region > known.region else None

    def _goes_on(self, dip: tuple[float, float]) -> bool:
        """Whether a dip that is cut off by silence is still under speech there."""
        return all(
            self.talk.overlaps(time - _SAME_MOMENT, time + _SAME_MOMENT)
            for time in dip
            if self._silent(time)
        )

    def _begins(self, time: float) -> bool:
        return time <= _EPS or self._silent(time) or _has(self.starts, time)

    def _stops(self, time: float) -> bool:
        return self._cut_off(time) or _has(self.ends, time - self.run.params.hold_sec)

    def _cut_off(self, time: float) -> bool:
        """Whether a dip ends because the episode or the bed does."""
        return time >= self.run.until - _EPS or self._silent(time)

    def _silent(self, time: float) -> bool:
        # The bed itself was lower there, so the dip shows only from where that ends.
        return self.silent.overlaps(time - _SAME_MOMENT, time + _SAME_MOMENT)


def _as_long(low: Spans, regions: Spans, last: _Pair) -> list[_Pair]:
    """The most dips after the ``last`` known one that are as long as speech is, in its order."""
    lengths = sorted((b - a, i) for i, (a, b) in enumerate(regions) if i > last.region)
    # For each number of pairs, the last one of those that end the soonest, and what is before it.
    ends: list[int] = []
    pairs: list[_Pair] = []
    before: dict[_Pair, _Pair] = {}
    for dip in range(last.dip + 1, len(low)):
        start, end = low[dip]
        first, stop = (
            bisect_left(lengths, (end - start + off, 0))
            for off in (-2 * _SAME_MOMENT, 2 * _SAME_MOMENT)
        )
        for region in sorted((i for _, i in lengths[first:stop]), reverse=True):
            at = bisect_left(ends, region)
            pair = _Pair(dip, region, start - regions[region][0])
            if at:
                before[pair] = pairs[at - 1]
            ends[at : at + 1], pairs[at : at + 1] = [region], [pair]
    found = pairs[-1:]
    while found and found[-1] in before:
        found.append(before[found[-1]])
    return found


def _has(times: Sequence[float], time: float) -> bool:
    return _index(times, time) is not None


def _index(times: Sequence[float], time: float) -> int | None:
    index = bisect_left(times, time - _SAME_MOMENT)
    return index if index < len(times) and times[index] <= time + _SAME_MOMENT else None
