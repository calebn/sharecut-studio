from __future__ import annotations

from dataclasses import dataclass

from podcast_mcp.edits import cut_placement
from podcast_mcp.edits.breath_detect import PauseAirSkip
from podcast_mcp.edits.cut_placement import CutRejected
from podcast_mcp.edits.session_air import GeometricPause, MeasuredPause, SessionAir
from podcast_mcp.edits.tighten.candidate import _CutCandidate, _PrepareContext
from podcast_mcp.edits.tighten.plan import _cut_minimum_sec, _CutPlan
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EditDecision, EpisodeProject, TranscriptWord
from podcast_mcp.util.timebase import SourceSec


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
    tighten = ctx.defaults.get("tighten", {})
    acoustic = bool(tighten.get("breath_handling", {}).get("enabled", True))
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
