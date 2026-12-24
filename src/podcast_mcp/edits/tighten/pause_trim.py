from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from podcast_mcp.edits import cut_placement
from podcast_mcp.edits.breath_detect import PauseAirSkip
from podcast_mcp.edits.cut_placement import CutRejected
from podcast_mcp.edits.pause_air import pause_air_runs
from podcast_mcp.edits.pause_floor import PeerTrackSpeechIndex, retained_pause_floor_sec
from podcast_mcp.edits.session_air import GeometricPause, MeasuredPause, SessionAir
from podcast_mcp.edits.tighten.candidate import _CutCandidate, _PrepareContext
from podcast_mcp.edits.tighten.plan import _cut_minimum_sec, _CutPlan
from podcast_mcp.edits.tighten_reasons import PART_OF_PAUSE_FLAG
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EditDecision, EpisodeProject, TranscriptWord
from podcast_mcp.util.timebase import SourceSec

_EPS_SEC = 1e-6


@dataclass(frozen=True)
class _PauseGeometry:
    timeline: SessionTimeline
    words: tuple[TranscriptWord, TranscriptWord]
    span: tuple[float, float]


@dataclass(frozen=True)
class _ObservedPause:
    air: SessionAir
    splice_fade_ms: int
    observation_span: tuple[float, float]
    observation: GeometricPause | MeasuredPause


def _hears_air(defaults: dict[str, Any]) -> bool:
    return bool(defaults.get("tighten", {}).get("breath_handling", {}).get("enabled", True))


def pause_stretches(
    project: EpisodeProject,
    candidates: Sequence[_CutCandidate],
    defaults: dict[str, Any],
    air: SessionAir,
    peer_indexes: dict[str, PeerTrackSpeechIndex] | None,
) -> list[_CutCandidate]:
    """``candidates`` with each word gap turned into the trims of the pauses it holds.

    A trim takes one stretch of air between two sounds, so a gap gets one for its longest
    stretch and one for every other that would count as a pause by itself
    (``max_pause_sec``). Somebody else may talk in the gap. A silence between their words is
    their pause, so a trim of it from here only stands in for theirs (``yields``).
    """
    if not _hears_air(defaults):
        return list(candidates)
    timeline = air.timeline or SessionTimeline(project)
    out: list[_CutCandidate] = []
    for candidate in candidates:
        if candidate.cut_kind != "pause" or candidate.gap_end is None:
            out.append(candidate)
            continue
        floor, _solo = retained_pause_floor_sec(
            project,
            candidate.track_id,
            candidate.start,
            candidate.gap_end,
            defaults,
            peer_indexes,
            timeline=timeline,
        )
        out += _gap_trims(candidate, candidate.gap_end, defaults, air, timeline, floor)
    return out


@dataclass(frozen=True)
class _Stretch:
    """A stretch of air in a word gap, in the trim track's source seconds."""

    start: float
    end: float
    # Where a trim of it alone ends: before the floor of a word that ends the silence.
    trim_end: float
    # Whether this track's own words bound the silence. ``None``: a word lies in it.
    ours: bool | None
    middle: float


def _longest_until(found: Sequence[_Stretch], end: float) -> _Stretch | None:
    before = [s for s in found if s.start < end]
    return max(before, key=lambda s: min(s.end, end) - s.start, default=None)


def _gap_trims(
    candidate: _CutCandidate,
    gap_end: float,
    defaults: dict[str, Any],
    air: SessionAir,
    timeline: SessionTimeline,
    floor: float,
) -> list[_CutCandidate]:
    track_id, start = candidate.track_id, candidate.start
    runs = pause_air_runs(air, timeline, track_id, start, gap_end)
    if isinstance(runs, PauseAirSkip):
        return [candidate]  # The gate says why no air can be read.
    tighten = defaults.get("tighten", {})
    least = float(tighten.get("max_pause_sec", 1.2))
    solo_floor = max(floor, float(tighten.get("min_retained_solo_pause_sec", 0.55)))
    played = timeline.map_source_span(track_id, SourceSec(start), SourceSec(gap_end))
    said, says = float(played[0][0]), float(played[-1][1])
    speaking = air.speaking()

    def stretch(run: tuple[float, float], span: tuple[float, float]) -> _Stretch:
        (lo, hi), silence = speaking.quiet_within(*run)
        if silence is None:
            (lo, hi), ours, stop = run, None, says - floor
        else:
            ours = silence[0] <= said + _EPS_SEC or silence[1] >= says - _EPS_SEC
            stop = silence[1] - (floor if ours else solo_floor)
        to_source = span[0] - run[0]
        return _Stretch(
            lo + to_source, hi + to_source, min(hi, stop) + to_source, ours, sum(span) / 2
        )

    found = [stretch(run, span) for run, span in runs]
    main = max(found, key=lambda s: s.trim_end - s.start)
    rest = [s for s in found if s is not main and s.ours and s.end - s.start >= least]
    # The gate finds the longest stretch of what it is asked by itself, so a trim that it
    # would find in the candidate starts where the candidate does. The candidate stops at a
    # clip's end, so a stretch that plays on past a split keeps its own end.
    held = main.trim_end < min(main.end, candidate.end) - _EPS_SEC
    asked = main.trim_end if held else max(candidate.end, main.trim_end)
    if all(_longest_until(found, end) is main for end in (candidate.end, asked)):
        main = replace(main, start=start, trim_end=asked)
    one_trim = len(found) == 1 and len(played) == 1
    trims = []
    for s in sorted([main, *rest], key=lambda s: s.start):
        end = s.trim_end if s is main else s.end - floor
        if end <= s.start:
            continue
        # Half a second tells the stretches of a gap apart, and doesn't move with the few
        # milliseconds by which a stretch's edges do once another cut is approved.
        nth = round(s.middle * 2)
        trims.append(
            replace(
                candidate,
                start=s.start,
                end=end,
                max_end=end,
                reason=f"{candidate.reason}:{PART_OF_PAUSE_FLAG}" if rest else candidate.reason,
                decision_id=candidate.hit_id if one_trim else f"{candidate.hit_id}_{nth}",
                yields=s.ours is False,
            )
        )
    return trims


def _pause_geometry(
    project: EpisodeProject, candidate: _CutCandidate, ctx: _PrepareContext, plan: _CutPlan
) -> _PauseGeometry | CutRejected:
    track_id = candidate.track_id
    st = (
        ctx.timeline
        or (ctx.session_air.timeline if ctx.session_air else None)
        or SessionTimeline(project)
    )
    words = cut_placement.pause_words(
        project,
        candidate.track_id,
        candidate.start,
        candidate.gap_end or candidate.end,
        timeline=st,
    )
    if isinstance(words, CutRejected):
        return words
    before, after = words
    before_span = st.exact_source_span(track_id, SourceSec(before.start), SourceSec(before.end))
    after_span = st.exact_source_span(track_id, SourceSec(after.start), SourceSec(after.end))
    span = st.exact_source_span(track_id, SourceSec(plan.start), SourceSec(plan.end))
    if before_span is None or after_span is None or span is None:
        return CutRejected("source_geometry")
    return _PauseGeometry(st, words, span)


def _observe_pause(
    project: EpisodeProject,
    candidate: _CutCandidate,
    ctx: _PrepareContext,
    plan: _CutPlan,
    geometry: _PauseGeometry,
    splice_fade_ms: int,
) -> _ObservedPause | CutRejected:
    track_id = candidate.track_id
    st = geometry.timeline
    air = ctx.session_air or SessionAir(
        project,
        audio_caches={
            **(ctx.audio_caches or {}),
            **({track_id: ctx.audio_cache} if ctx.audio_cache is not None else {}),
        },
        timeline=st,
    )
    held_edit = EditDecision(
        id=candidate.hit_id,
        track_id=track_id,
        start=plan.start,
        end=plan.end,
        crossfade_ms=splice_fade_ms,
        timebase="source",
    )
    held_args = (project, held_edit, geometry.span, geometry.words, ctx.defaults)
    held = (
        cut_placement.held_pause_observation_span(*held_args, timeline=ctx.timeline)
        if ctx.timeline is not None
        else cut_placement.held_pause_observation_span(*held_args)
    )
    acoustic = _hears_air(ctx.defaults)
    observation_span = (held.lo, held.hi)
    observation = air.pause_observation(*observation_span, acoustic=acoustic, proposing=True)
    if isinstance(observation, PauseAirSkip):
        return CutRejected(observation.value)
    return _ObservedPause(air, splice_fade_ms, observation_span, observation)


def _retention_trials(
    candidate: _CutCandidate,
    plan: _CutPlan,
    quiet: list[tuple[float, float]],
    floor: float,
    shortfall: float,
) -> list[tuple[float, float]]:
    inside = [
        (max(lo, plan.start), min(hi, plan.end))
        for lo, hi in quiet
        if min(hi, plan.end) > max(lo, plan.start)
    ]

    def reserve(amount: float, *, right: bool) -> float | None:
        remaining = amount
        for lo, hi in reversed(inside) if right else inside:
            if hi - lo >= remaining - 1e-6:
                return hi - remaining if right else lo + remaining
            remaining -= hi - lo
        return None

    trials = []
    if quiet:
        lo, hi = quiet[-1]
        preferred = hi - floor
        if lo <= preferred and plan.start < preferred < plan.end:
            trials.append((plan.start, preferred))
    right = reserve(shortfall, right=True)
    left = reserve(shortfall, right=False)
    if right is not None:
        trials.append((plan.start, right))
    if left is not None:
        trials.append((left, plan.end))
    split_left = reserve(shortfall / 2, right=False)
    split_right = reserve(shortfall / 2, right=True)
    if split_left is not None and split_right is not None:
        trials.append((split_left, split_right))
    return [
        (start, end)
        for start, end in dict.fromkeys(trials)
        if not (
            start < plan.start
            or end > plan.end
            or end - start <= _cut_minimum_sec(candidate)
            or (start, end) == (plan.start, plan.end)
        )
    ]
