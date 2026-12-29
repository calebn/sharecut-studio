"""Edge gating: waveform snap, join gates and peer-bleed checks for a cut."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from podcast_mcp.edits import cut_safety
from podcast_mcp.edits.audio_cache import TrackAudioCache
from podcast_mcp.edits.breath_detect import (
    PauseAirSkip,
    pause_air_span,
)
from podcast_mcp.edits.cut_placement import CutRejected
from podcast_mcp.edits.cut_safety import ResolvedCutScope
from podcast_mcp.edits.inaudible_cuts import CutWordIndex
from podcast_mcp.edits.session_air import SessionAir
from podcast_mcp.edits.tighten_reasons import (
    ACOUSTIC_FILLER_REASON,
)
from podcast_mcp.engines.level_profile import LEVEL_FRAME_SEC
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import (
    EpisodeProject,
)
from podcast_mcp.util.dsp import rms_db
from podcast_mcp.util.timebase import SourceSec

if TYPE_CHECKING:
    from podcast_mcp.edits.speech_energy_guard import SpeechEnergyGuardResult
    from podcast_mcp.engines.pcm_cache import TrackRmsCacheSet
from podcast_mcp.edits.cut_safety import CutScopeUnavailable, resolve_cut_scope
from podcast_mcp.edits.tighten.acoustic_scan import (
    _peer_audio_caches,
)
from podcast_mcp.edits.tighten.candidate import (
    _CutCandidate,
    _SpeakerCutContext,
)
from podcast_mcp.edits.tighten.plan import (
    _accept_nudge,
    _between_kept_voices,
    _covered_kept_word,
    _cut_minimum_sec,
    _CutPlan,
    _shrink_to_next_onset,
    _start_at_filler_onset,
)
from podcast_mcp.edits.tighten.repeats import (
    _cut_covers_reparandum,
)

# Labels a pause trim that moved off the span pacing proposed (onto the air inside the
# pause); unlike the other edge flags it raises no review.
_AIR_EDGES_FLAG = "air_edges"


def _moved_off(air_span: tuple[float, float], paced: tuple[float, float]) -> bool:
    """Whether the air moved either edge of the span pacing proposed by over a frame."""
    return any(abs(a - b) > LEVEL_FRAME_SEC + 1e-9 for a, b in zip(air_span, paced, strict=True))


@dataclass(frozen=True)
class _GatedCut:
    """A cut that passed its edge checks: the plan with its final span."""

    plan: _CutPlan
    guard: SpeechEnergyGuardResult | None
    # Review flags the edge checks raised, in the order they go on the reason.
    flags: tuple[str, ...]
    # A pause trim: how long nobody speaks around it (``PauseAir.silence_sec``).
    heard_pause: float | None = None


def _cut_scope(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    peer_scoped: bool,
    defaults: dict[str, Any],
    caches: TrackRmsCacheSet | None = None,
    speaker_context: _SpeakerCutContext | None = None,
    _admissible_spans: Sequence[tuple[float, float]] | None = None,
) -> ResolvedCutScope | CutRejected:
    if not peer_scoped:
        return ResolvedCutScope("intentional_track")

    resolved = resolve_cut_scope(
        project,
        track_id,
        start,
        end,
        defaults=defaults,
        caches=caches,
        speaker=speaker_context.scope_snapshot() if speaker_context is not None else None,
        _admissible_spans=_admissible_spans,
    )
    if isinstance(resolved, CutScopeUnavailable):
        return CutRejected("scope_unavailable")
    return resolved


@dataclass(frozen=True)
class _GateEnv:
    project: EpisodeProject
    candidate: _CutCandidate
    defaults: dict[str, Any]
    audio_cache: TrackAudioCache | None
    audio_caches: Mapping[str, TrackAudioCache] | None
    word_index: CutWordIndex | None
    words: CutWordIndex
    session_air: SessionAir | None
    timeline_caches: TrackRmsCacheSet | None
    speaker_context: _SpeakerCutContext | None


@dataclass(frozen=True)
class _PauseGateOutcome:
    plan: _CutPlan
    cut_start: float
    cut_end: float
    voiced_flag: str | None
    off_proposal: bool
    heard_pause: float | None


def _assess_cut_voiced_edges(
    env: _GateEnv,
    audio_cache: TrackAudioCache,
    cut_start: float,
    cut_end: float,
    *,
    peer_scoped: bool,
    end_in_valley: bool = False,
) -> cut_safety.VoicedEdgeAssessment:
    track_id = env.candidate.track_id
    peer_caches = _peer_audio_caches(
        env.project, track_id, peer_scoped, env.audio_caches, cut_start, cut_end
    )
    return cut_safety.assess_voiced_edges(
        cut_start,
        cut_end,
        audio_cache=audio_cache,
        word_index=env.words,
        peer_caches=peer_caches,
        selected_start=env.candidate.start,
        selected_end=env.candidate.end,
        pause=env.candidate.cut_kind == "pause",
        accept_nudge=lambda before, start, end: _accept_nudge(env.candidate, before, start, end),
        end_in_valley=end_in_valley,
    )


def _prepare_non_pause_plan(env: _GateEnv, plan: _CutPlan) -> _CutPlan | CutRejected:
    audio_cache = env.audio_cache
    candidate = env.candidate
    # Every join starts a word filler at its voice, not its word time; acoustic runs
    # are bounded by audio already.
    if (
        audio_cache is not None
        and candidate.cut_kind == "filler"
        and not candidate.strictly_bounded
    ):
        started = _start_at_filler_onset(
            env.project, plan, candidate, audio_cache=audio_cache, defaults=env.defaults
        )
        if isinstance(started, CutRejected):
            return started
        plan = started
    if audio_cache is not None and candidate.cut_kind != "pause":
        between = _between_kept_voices(
            env.project, plan, candidate, audio_cache=audio_cache, defaults=env.defaults
        )
        if isinstance(between, CutRejected):
            return between
        plan = between
    if (
        plan.checks.end_before_next_onset
        and audio_cache is not None
        and candidate.cut_kind != "pause"
    ):
        shrunk = _shrink_to_next_onset(
            plan, candidate, audio_cache=audio_cache, defaults=env.defaults
        )
        if isinstance(shrunk, CutRejected):
            return shrunk
        plan = shrunk
    return plan


def _gate_pause_cut(
    env: _GateEnv,
    plan: _CutPlan,
    *,
    paced: tuple[float, float],
    voiced_flag: str | None,
) -> _PauseGateOutcome | CutRejected:
    candidate = env.candidate
    audio_cache = env.audio_cache
    # A pause trim removes only air: it shrinks to the longest stretch of air
    # inside it on every track the ripple cuts, so no edge sits in a sound. It is
    # reviewed or applied by the same risk checks as a filler (#1055); ``:air_edges``
    # only labels one that moved off the span pacing proposed.
    air = pause_air_span(
        env.project,
        candidate.track_id,
        plan.start,
        plan.end,
        defaults=env.defaults,
        audio_caches={
            **(env.audio_caches or {}),
            **({candidate.track_id: audio_cache} if audio_cache else {}),
        },
        session_air=env.session_air,
    )
    if isinstance(air, PauseAirSkip):
        return CutRejected(air.value)
    off_proposal = _moved_off(air.span, paced)
    cut_start, cut_end = air.span
    if audio_cache is not None:
        protected_plan = replace(plan, start=cut_start, end=cut_end)
        between = _between_kept_voices(
            env.project, protected_plan, candidate, audio_cache=audio_cache, defaults=env.defaults
        )
        if isinstance(between, CutRejected):
            return between
        if plan.checks.end_before_next_onset:
            between = _shrink_to_next_onset(
                between, candidate, audio_cache=audio_cache, defaults=env.defaults
            )
            if isinstance(between, CutRejected):
                return between
        plan = between
        cut_start, cut_end = plan.start, plan.end
        settled = _assess_cut_voiced_edges(
            env, audio_cache, cut_start, cut_end, peer_scoped=plan.checks.peer_scoped
        )
        if (settled.start, settled.end) != (cut_start, cut_end):
            if bool(
                env.defaults.get("tighten", {}).get("breath_handling", {}).get("enabled", True)
            ):
                return CutRejected("unsettled_edges")
            cut_start, cut_end = settled.start, settled.end
        voiced_flag = settled.flag
    return _PauseGateOutcome(
        plan=plan,
        cut_start=cut_start,
        cut_end=cut_end,
        voiced_flag=voiced_flag,
        off_proposal=off_proposal,
        heard_pause=air.silence_sec,
    )


def _validate_protected_span(
    env: _GateEnv,
    plan: _CutPlan,
    cut_start: float,
    cut_end: float,
) -> ResolvedCutScope | CutRejected:
    candidate = env.candidate
    checks = plan.checks
    audio_cache = env.audio_cache
    if cut_end - cut_start + 1e-9 < _cut_minimum_sec(candidate):
        return CutRejected("too_short")
    if candidate.cut_kind != "pause" and not _cut_covers_reparandum(candidate, cut_start, cut_end):
        return CutRejected("reparandum")
    if checks.keep_whole_words:
        covered = _covered_kept_word(env.project, candidate, cut_start, cut_end)
        if covered is not None:
            return CutRejected(f"kept_word:{covered}")
    if (
        checks.audible_only
        and audio_cache is not None
        and rms_db(
            audio_cache.window(cut_start, cut_end), floor_db=audio_cache.profile.voice_floor_db
        )
        < audio_cache.profile.voice_floor_db
    ):
        return CutRejected("inaudible")
    admissible_spans = None
    if checks.peer_scoped and candidate.cut_kind != "pause":
        st = (env.session_air.timeline if env.session_air else None) or SessionTimeline(env.project)
        span = st.exact_source_span(candidate.track_id, SourceSec(cut_start), SourceSec(cut_end))
        if span is None:
            return CutRejected("source_geometry")
        admissible_spans = ((float(span[0]), float(span[1])),)
    try:
        resolved = _cut_scope(
            env.project,
            candidate.track_id,
            cut_start,
            cut_end,
            peer_scoped=checks.peer_scoped,
            defaults=env.defaults,
            caches=env.timeline_caches,
            speaker_context=env.speaker_context,
            _admissible_spans=admissible_spans,
        )
    except ValueError:
        return CutRejected("scope")
    if isinstance(resolved, CutRejected):
        return resolved
    guard = resolved.guard
    if candidate.cut_kind != "pause" and guard is not None and guard.action == "skip":
        return CutRejected("scope")
    return resolved


def _gate_cut_edges(
    project: EpisodeProject,
    candidate: _CutCandidate,
    plan: _CutPlan,
    *,
    defaults: dict[str, Any],
    audio_cache: TrackAudioCache | None,
    audio_caches: Mapping[str, TrackAudioCache] | None,
    word_index: CutWordIndex | None,
    session_air: SessionAir | None,
    timeline_caches: TrackRmsCacheSet | None = None,
    speaker_context: _SpeakerCutContext | None = None,
) -> _GatedCut | CutRejected:
    """Run the edge checks ``plan.checks`` selects, then read who speaks over the final span."""
    paced = plan.start, plan.end
    words = word_index or CutWordIndex.from_transcript(
        project.transcript_for_source(candidate.track_id, None), candidate.track_id
    )
    env = _GateEnv(
        project=project,
        candidate=candidate,
        defaults=defaults,
        audio_cache=audio_cache,
        audio_caches=audio_caches,
        word_index=word_index,
        words=words,
        session_air=session_air,
        timeline_caches=timeline_caches,
        speaker_context=speaker_context,
    )
    prepared = _prepare_non_pause_plan(env, plan)
    if isinstance(prepared, CutRejected):
        return prepared
    plan = prepared
    cut_start, cut_end = plan.start, plan.end
    voiced_flag: str | None = None
    if audio_cache is not None and candidate.cut_kind != "pause":
        voiced = _assess_cut_voiced_edges(
            env,
            audio_cache,
            cut_start,
            cut_end,
            peer_scoped=plan.checks.peer_scoped,
            end_in_valley=plan.end_in_valley,
        )
        cut_start, cut_end, voiced_flag = voiced.start, voiced.end, voiced.flag
    before_protection = cut_start, cut_end
    off_proposal = False
    heard_pause: float | None = None
    if candidate.cut_kind == "pause":
        pause_out = _gate_pause_cut(env, plan, paced=paced, voiced_flag=voiced_flag)
        if isinstance(pause_out, CutRejected):
            return pause_out
        plan = pause_out.plan
        cut_start, cut_end = pause_out.cut_start, pause_out.cut_end
        voiced_flag = pause_out.voiced_flag
        off_proposal = pause_out.off_proposal
        heard_pause = pause_out.heard_pause
    elif candidate.cut_kind != "pause":
        breath_safe = cut_safety.protect_cut_edges(
            project,
            candidate.track_id,
            cut_start,
            cut_end,
            join=plan.join,
            defaults=defaults,
            audio_cache=audio_cache,
            word_index=word_index,
        )
        if breath_safe is None:
            return CutRejected("breath")
        cut_start, cut_end = breath_safe
    protected = cut_start, cut_end
    resolved = _validate_protected_span(env, plan, cut_start, cut_end)
    if isinstance(resolved, CutRejected):
        return resolved
    plan = replace(plan, start=cut_start, end=cut_end)
    if audio_cache is not None and protected != before_protection and candidate.cut_kind != "pause":
        settled = _assess_cut_voiced_edges(
            env,
            audio_cache,
            cut_start,
            cut_end,
            peer_scoped=plan.checks.peer_scoped,
            end_in_valley=plan.end_in_valley,
        )
        if (settled.start, settled.end) != protected:
            return CutRejected("unsettled_edges")
        voiced_flag = settled.flag
    if (
        plan.checks.refuse_attached_runs
        and candidate.reason == ACOUSTIC_FILLER_REASON
        and voiced_flag == "voiced_edge"
    ):
        return CutRejected("voiced_edge")
    raised = (voiced_flag, _AIR_EDGES_FLAG if off_proposal else None)
    return _GatedCut(plan, resolved.guard, tuple(flag for flag in raised if flag), heard_pause)
