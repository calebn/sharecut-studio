"""Per-candidate preparation, finishing and the analyze_candidates driver."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Any

from podcast_mcp.edits import cut_placement, cut_policy, cut_safety
from podcast_mcp.edits.audio_cache import TrackAudioCache
from podcast_mcp.edits.boundary_snap import (
    opt_was_reanchored,
    resolved_boundary_mode,
    sync_optimized_cut_range,
)
from podcast_mcp.edits.breath_detect import (
    detect_adjacent_breath,
    extend_cut_for_breaths,
)
from podcast_mcp.edits.cut_placement import CutRejected
from podcast_mcp.edits.cut_proof import shared_timeline_rms_caches
from podcast_mcp.edits.cut_quality import (
    CutRisk,
    CutRiskOptions,
    assess_cut_risk,
    optimize_and_assess,
    recommend_cut_fade_ms,
)
from podcast_mcp.edits.cut_safety import ResolvedCutScope
from podcast_mcp.edits.filler_pacing import (
    PacedPad,
    apply_filler_pacing,
    pause_trim_is_imperceptible,
)
from podcast_mcp.edits.inaudible_cuts import CutWordIndex, OptimizedCutRange
from podcast_mcp.edits.session_air import MeasuredPause, SessionAir
from podcast_mcp.edits.tighten_reasons import (
    LIKELY_LAUGH_FLAG,
    is_part_of_pause_reason,
)
from podcast_mcp.models import (
    EpisodeProject,
)
from podcast_mcp.util.batch_scope import frozen_state
from podcast_mcp.util.intervals import merge_intervals, subtract_intervals
from podcast_mcp.util.parallel import run_parallel
from podcast_mcp.util.timebase import SourceSec

if TYPE_CHECKING:
    from podcast_mcp.engines.pcm_cache import TrackRmsCacheSet
from podcast_mcp.edits.join_continuity import JoinContinuityConfig
from podcast_mcp.edits.pause_floor import PeerTrackSpeechIndex, retained_pause_floor_sec
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent
from podcast_mcp.edits.tighten.candidate import (
    _AnalyzedCut,
    _clamp_to_candidate,
    _cut_span_is_bleed_not_owner,
    _CutCandidate,
    _edit_mode,
    _PrepareContext,
    _SpeakerCutContext,
)
from podcast_mcp.edits.tighten.gate import (
    _AIR_EDGES_FLAG,
    _cut_scope,
    _gate_cut_edges,
    _GatedCut,
)
from podcast_mcp.edits.tighten.pause_trim import (
    _observe_pause,
    _ObservedPause,
    _pause_geometry,
    _PauseGeometry,
    _retention_trials,
)
from podcast_mcp.edits.tighten.plan import _CutPlan
from podcast_mcp.edits.timeline_ops import LaneUnavailable, bind_pause_effects

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class _PreparedCut:
    candidate: _CutCandidate
    opt: Any
    jump_cache: dict[tuple[str, float], float | None]
    plan: _CutPlan
    scope: str
    reason: str
    review_required: bool
    heard_pause: float | None = None
    pause_verified_for_coalesce: bool = False
    peer_observation_span: tuple[float, float] | None = None
    peers_speaking: bool = False


def _late_peer_checks(
    project: EpisodeProject,
    candidate: _CutCandidate,
    *,
    guard_span: tuple[float, float],
    scope_span: tuple[float, float],
    mute_mode: bool,
    defaults: dict[str, Any],
    timeline_caches: TrackRmsCacheSet | None,
    speaker_context: _SpeakerCutContext | None,
    word_index: CutWordIndex | None,
) -> ResolvedCutScope | CutRejected:
    """Bleed-owner guard, then the first cut scope, on the spans captured early in prepare.

    Both embed peer speech, so an accepted candidate pays for them once, after every
    cheaper rejection. The spans differ (breath-extended versus paced) and must not be
    re-derived from the later, gated plan.
    """
    track_id = candidate.track_id
    if _cut_span_is_bleed_not_owner(
        project,
        track_id,
        *guard_span,
        speaker_context=speaker_context,
        word_index=word_index,
    ):
        return CutRejected("not_owner")
    try:
        resolved = _cut_scope(
            project,
            track_id,
            *scope_span,
            peer_scoped=not mute_mode,
            defaults=defaults,
            caches=timeline_caches,
            speaker_context=speaker_context,
        )
    except ValueError:
        return CutRejected("scope")
    if isinstance(resolved, CutRejected):
        return resolved
    if candidate.cut_kind != "pause" and resolved.guard and resolved.guard.action == "skip":
        return CutRejected("scope")
    return resolved


def _sync_cut_opt(
    opt: OptimizedCutRange,
    candidate: _CutCandidate,
    span: tuple[float, float],
    defaults: dict[str, Any],
    *,
    pacing: bool = False,
) -> OptimizedCutRange:
    return sync_optimized_cut_range(
        opt,
        orig_start=candidate.start,
        orig_end=candidate.end,
        final_start=span[0],
        final_end=span[1],
        defaults=defaults,
        pacing_reanchored=pacing,
    )


def _compose_review_state(
    candidate: _CutCandidate,
    *,
    mute_mode: bool,
    flags: tuple[str, ...],
    guard: Any,
) -> tuple[str, bool]:
    reason = (
        f"{candidate.reason}:{LIKELY_LAUGH_FLAG}" if candidate.likely_laugh else candidate.reason
    )
    policy = cut_policy.sound_policy(candidate.reason, "mute" if mute_mode else "ripple")
    assert policy is not None
    review_required = candidate.review_only or policy.proposal_review
    for flag in flags:
        review_required = review_required or flag != _AIR_EDGES_FLAG
        reason = f"{reason}:{flag}"
    if guard is not None and guard.blocked:
        peers = ",".join(guard.blocking_track_ids)
        review_required = True
        reason = f"{reason}:other_speaking:{peers}"
    return reason, review_required


@dataclass(frozen=True)
class _SnappedCut:
    opt: OptimizedCutRange
    span: tuple[float, float]
    risk: CutRisk


@dataclass(frozen=True)
class _PacedCut:
    opt: OptimizedCutRange
    span: tuple[float, float]
    pad: PacedPad | None


@dataclass(frozen=True)
class _PauseTrim:
    gated: _GatedCut
    pause_verified_for_coalesce: bool = False
    peer_observation_span: tuple[float, float] | None = None
    measured: ResolvedCutScope | None = None


def _snap_cut(
    project: EpisodeProject,
    candidate: _CutCandidate,
    ctx: _PrepareContext,
    jump_cache: dict[tuple[str, float], float | None],
) -> _SnappedCut | CutRejected:
    track_id = candidate.track_id
    opt, risk = optimize_and_assess(
        project,
        track_id,
        candidate.start,
        candidate.end,
        filler_confidence=candidate.filler_confidence,
        defaults=ctx.defaults,
        cache=jump_cache,
        audio_cache=ctx.audio_cache,
        word_index=ctx.word_index,
    )
    cut_start, cut_end = opt.start, opt.end
    if candidate.strictly_bounded:
        # Acoustic evidence is local to the inter-word gap; waveform snapping
        # must never expand it back onto an ASR word.
        snapped = _clamp_to_candidate(candidate, cut_start, cut_end)
        if snapped is None:
            return CutRejected("bounds")
        cut_start, cut_end = snapped

    breaths = detect_adjacent_breath(
        project,
        track_id,
        cut_start,
        cut_end,
        defaults=ctx.defaults,
        audio_cache=ctx.audio_cache,
        word_index=ctx.word_index,
    )
    extended = _clamp_to_candidate(candidate, *extend_cut_for_breaths(cut_start, cut_end, breaths))
    if extended is None:
        return CutRejected("bounds")
    # Sync pre-pacing bounds (strictly_bounded clamp / breath extension) without tagging
    # pacing re-anchor, so unpaced cuts (e.g. pause trims) never receive +pacing_reanchor.
    opt = _sync_cut_opt(opt, candidate, extended, ctx.defaults, pacing=False)
    return _SnappedCut(opt, extended, risk)


def _pace_cut(
    project: EpisodeProject,
    candidate: _CutCandidate,
    ctx: _PrepareContext,
    snapped: _SnappedCut,
    *,
    mute_mode: bool,
) -> _PacedCut | CutRejected:
    paced = apply_filler_pacing(
        project,
        candidate.track_id,
        *snapped.span,
        defaults=ctx.defaults,
        cut_kind=candidate.cut_kind,
        # Bounded candidates never widen or add a pad (pause never grows).
        allow_gap_expand=not candidate.strictly_bounded,
        keeps_time=mute_mode,
        audio_cache=ctx.audio_cache,
    )
    if paced is None:
        return CutRejected("pacing")
    paced_span = _clamp_to_candidate(candidate, paced.start, paced.end)
    if paced_span is None:
        return CutRejected("bounds")
    opt = snapped.opt
    if abs(paced_span[0] - snapped.span[0]) > 1e-9 or abs(paced_span[1] - snapped.span[1]) > 1e-9:
        opt = _sync_cut_opt(opt, candidate, paced_span, ctx.defaults, pacing=True)
    return _PacedCut(opt, paced_span, paced.pad)


def _gate_paced_cut(
    project: EpisodeProject,
    candidate: _CutCandidate,
    ctx: _PrepareContext,
    paced: _PacedCut,
    *,
    mute_mode: bool,
) -> _GatedCut | CutRejected:
    plan = _CutPlan.for_cut(*paced.span, mute=mute_mode, pad=paced.pad, reason=candidate.reason)
    gated = _gate_cut_edges(
        project,
        candidate,
        plan,
        defaults=ctx.defaults,
        audio_cache=ctx.audio_cache,
        audio_caches=ctx.audio_caches,
        word_index=ctx.word_index,
        session_air=ctx.session_air,
        timeline_caches=ctx.timeline_caches,
        speaker_context=ctx.speaker_context,
    )
    if not isinstance(gated, _GatedCut):
        return gated
    final = (gated.plan.start, gated.plan.end)
    if _clamp_to_candidate(candidate, *final) != final:
        return CutRejected("bounds")
    return gated


def _trim_pause(
    project: EpisodeProject,
    candidate: _CutCandidate,
    ctx: _PrepareContext,
    gated: _GatedCut,
    jump_cache: dict[tuple[str, float], float | None],
    *,
    late_peer_checks: Callable[[], ResolvedCutScope | CutRejected],
    retention_retry: bool,
) -> _PauseTrim | _PreparedCut | CutRejected:
    track_id = candidate.track_id
    plan = gated.plan
    geometry = _pause_geometry(project, candidate, ctx, plan)
    if isinstance(geometry, CutRejected):
        return geometry
    splice_fade_ms = recommend_cut_fade_ms(
        project,
        track_id,
        plan.start,
        plan.end,
        cut_kind="pause",
        defaults=ctx.defaults,
        cache=jump_cache,
        audio_cache=ctx.audio_cache,
    )
    observed = _observe_pause(project, candidate, ctx, plan, geometry, splice_fade_ms)
    if isinstance(observed, CutRejected):
        return observed
    original = cut_placement.original_pause_support(
        project, track_id, geometry.words, observed.observation, timeline=geometry.timeline
    )
    if isinstance(original, CutRejected):
        return original
    quiet = merge_intervals(
        (float(piece.source_start), float(piece.source_end)) for piece in original.pieces
    )
    retained = sum(hi - lo for lo, hi in subtract_intervals(quiet, [(plan.start, plan.end)]))
    before, after = geometry.words
    floor, _solo = retained_pause_floor_sec(
        project,
        track_id,
        before.end,
        after.start,
        ctx.defaults,
        ctx.peer_indexes,
        timeline=geometry.timeline,
    )
    shortfall = max(0.0, floor - retained)
    if shortfall > 1e-6:
        if retention_retry or original.seconds < floor - 1e-6:
            return CutRejected("no_air")
        return _retry_narrower_trim(
            project,
            candidate,
            replace(ctx, session_air=observed.air),
            _retention_trials(candidate, plan, quiet, floor, shortfall),
            late_peer_checks=late_peer_checks,
        )
    trim = _bind_pause_trim(project, candidate, ctx, gated, geometry, observed)
    if isinstance(trim, CutRejected) or not isinstance(observed.observation, MeasuredPause):
        return trim
    return _measure_pause_scope(project, candidate, ctx, trim, geometry, observed)


def _retry_narrower_trim(
    project: EpisodeProject,
    candidate: _CutCandidate,
    ctx: _PrepareContext,
    trials: list[tuple[float, float]],
    *,
    late_peer_checks: Callable[[], ResolvedCutScope | CutRejected],
) -> _PreparedCut | CutRejected:
    for start, end in trials:
        preserved = replace(
            candidate,
            start=start,
            end=end,
            min_start=start,
            max_end=end,
            decision_id=candidate.hit_id,
        )
        retry = _prepare_candidate(project, preserved, ctx, _retention_retry=True)
        if isinstance(retry, CutRejected):
            continue
        finished = _finish_candidate(project, retry, ctx.defaults, audio_cache=ctx.audio_cache)
        if not isinstance(finished, CutRejected):
            # The retry only vouches for its narrower span; the parent still owes
            # the checks it would have failed before the retry existed.
            late = late_peer_checks()
            if isinstance(late, CutRejected):
                return late
            return replace(retry, candidate=candidate)
    return CutRejected("no_air")


def _bind_pause_trim(
    project: EpisodeProject,
    candidate: _CutCandidate,
    ctx: _PrepareContext,
    gated: _GatedCut,
    geometry: _PauseGeometry,
    observed: _ObservedPause,
) -> _PauseTrim | CutRejected:
    plan, span = gated.plan, geometry.span
    removal = RippleRemoval.of([TrackExtent(candidate.track_id, float(span[0]), float(span[1]))])
    loss = float(span[1] - span[0]) - (plan.replace_gap_sec or 0.0)
    session_silence = observed.air.silence_around(float(span[0]), float(span[1]))
    heard = gated.heard_pause or session_silence or candidate.pause_sec
    pause_verified_for_coalesce = session_silence is not None and heard == session_silence
    if loss <= 0:
        return CutRejected("pause_not_shorter")
    part = is_part_of_pause_reason(candidate.reason)
    if heard is not None and pause_trim_is_imperceptible(loss, 0.0 if part else heard):
        return CutRejected("imperceptible")
    effects = bind_pause_effects(
        project,
        float(span[0]),
        removal,
        observation=observed.observation,
        splice_fade_ms=observed.splice_fade_ms,
        defaults=ctx.defaults,
    )
    if isinstance(effects, LaneUnavailable):
        return CutRejected("pause_effects", (effects,))
    gated = replace(gated, plan=replace(plan, effects=effects), heard_pause=heard)
    return _PauseTrim(gated, pause_verified_for_coalesce)


def _measure_pause_scope(
    project: EpisodeProject,
    candidate: _CutCandidate,
    ctx: _PrepareContext,
    trim: _PauseTrim,
    geometry: _PauseGeometry,
    observed: _ObservedPause,
) -> _PauseTrim | CutRejected:
    track_id = candidate.track_id
    plan = trim.gated.plan
    st = geometry.timeline
    observation_span = observed.observation_span
    final_span = st.exact_source_span(track_id, SourceSec(plan.start), SourceSec(plan.end))
    if final_span is None or not (
        observation_span[0] <= final_span[0] < final_span[1] <= observation_span[1]
    ):
        return CutRejected("source_geometry")
    support = tuple(
        (float(s), float(e))
        for s, e in st.map_source_span(track_id, SourceSec(plan.start), SourceSec(plan.end))
    )
    try:
        outcome = _cut_scope(
            project,
            track_id,
            plan.start,
            plan.end,
            peer_scoped=True,
            defaults=ctx.defaults,
            caches=ctx.timeline_caches,
            speaker_context=ctx.speaker_context,
            _admissible_spans=support,
        )
    except ValueError:
        return CutRejected("scope")
    if isinstance(outcome, CutRejected):
        return outcome
    return replace(
        trim,
        gated=replace(trim.gated, guard=outcome.guard),
        peer_observation_span=observation_span,
        measured=outcome,
    )


def _assess_shipped_cut(
    project: EpisodeProject,
    candidate: _CutCandidate,
    ctx: _PrepareContext,
    plan: _CutPlan,
    opt: OptimizedCutRange,
    risk: CutRisk,
    jump_cache: dict[tuple[str, float], float | None],
) -> tuple[OptimizedCutRange, CutRisk]:
    span = (plan.start, plan.end)
    opt = _sync_cut_opt(opt, candidate, span, ctx.defaults)
    if not plan.checks.score_joins or span != (opt.start, opt.end) or opt_was_reanchored(opt):
        # Risk was measured on the optimized span, as a splice; re-assess the cut that ships.
        risk = assess_cut_risk(
            project,
            candidate.track_id,
            *span,
            defaults=ctx.defaults,
            options=CutRiskOptions(
                filler_confidence=candidate.filler_confidence,
                boundary_confidence=opt.confidence,
                cache=jump_cache,
                audio_cache=ctx.audio_cache,
                word_index=ctx.word_index,
                score_joins=plan.checks.score_joins,
            ),
        )
    return opt, risk


def _prepare_candidate(
    project: EpisodeProject,
    candidate: _CutCandidate,
    ctx: _PrepareContext,
    *,
    _retention_retry: bool = False,
) -> _PreparedCut | CutRejected:
    """Waveform-optimize, risk-assess and edge-check one candidate. Read-only w.r.t.
    project (no mutation) -- safe to call from multiple threads concurrently, as
    long as each call gets its own jump-measurement cache (below); ctx.audio_cache
    (one per track, decoded once) is read-only and safe to share across threads.
    """
    tighten = ctx.defaults.get("tighten", {})
    leave_in = bool(tighten.get("leave_in_if_risky", True))
    # Fresh per-candidate cache: assess_cut_risk and recommend_cut_fade_ms both
    # measure the join jump at the same boundaries in the common case (no breath
    # extension moved them) -- share one measurement instead of taking it twice.
    jump_cache: dict[tuple[str, float], float | None] = {}
    snapped = _snap_cut(project, candidate, ctx, jump_cache)
    if isinstance(snapped, CutRejected):
        return snapped
    mute_mode = _edit_mode(tighten) == "mute"
    paced = _pace_cut(project, candidate, ctx, snapped, mute_mode=mute_mode)
    if isinstance(paced, CutRejected):
        return paced
    # A ripple is a session cut whoever speaks over it: peer speech is a review flag the
    # person confirms at approval, never a narrower scope. Only a mute stays on its track.
    scope = "track" if mute_mode else "session"
    # The checks below depend on the spans as they stand here, but both cost speaker
    # embeddings, so they run only once the cheaper rejections have passed.
    late_peer_checks = partial(
        _late_peer_checks,
        project,
        candidate,
        guard_span=snapped.span,
        scope_span=paced.span,
        mute_mode=mute_mode,
        defaults=ctx.defaults,
        timeline_caches=ctx.timeline_caches,
        speaker_context=ctx.speaker_context,
        word_index=ctx.word_index,
    )
    gated = _gate_paced_cut(project, candidate, ctx, paced, mute_mode=mute_mode)
    if isinstance(gated, CutRejected):
        return gated
    trim = _PauseTrim(gated)
    if candidate.cut_kind == "pause" and not mute_mode:
        outcome = _trim_pause(
            project,
            candidate,
            ctx,
            gated,
            jump_cache,
            late_peer_checks=late_peer_checks,
            retention_retry=_retention_retry,
        )
        if not isinstance(outcome, _PauseTrim):
            return outcome
        trim = outcome
    plan, guard = trim.gated.plan, trim.gated.guard
    opt, risk = _assess_shipped_cut(
        project, candidate, ctx, plan, paced.opt, snapped.risk, jump_cache
    )

    reason, review_required = _compose_review_state(
        candidate, mute_mode=mute_mode, flags=gated.flags, guard=guard
    )

    if risk.too_risky:
        if leave_in:
            return CutRejected("risky")
        review_required = True
        reason = f"{reason}:risky"

    first_scope = late_peer_checks()
    if isinstance(first_scope, CutRejected):
        return first_scope
    # A measured pause is judged by its own, later scope; every other cut by the first.
    resolved = first_scope if trim.measured is None else trim.measured
    if not mute_mode and resolved.scope == "track":
        review_required = True

    return _PreparedCut(
        candidate=candidate,
        opt=opt,
        jump_cache=jump_cache,
        plan=plan,
        scope=scope,
        reason=reason,
        review_required=review_required,
        heard_pause=trim.gated.heard_pause,
        pause_verified_for_coalesce=trim.pause_verified_for_coalesce,
        peer_observation_span=trim.peer_observation_span,
        peers_speaking=bool(guard is not None and guard.blocked),
    )


def _finish_candidate(
    project: EpisodeProject,
    prepared: _PreparedCut,
    defaults: dict[str, Any],
    *,
    audio_cache: TrackAudioCache | None = None,
) -> _AnalyzedCut | CutRejected:
    """Score the join of a prepared cut and size its fade: the costly half of its analysis."""
    tighten = defaults.get("tighten", {})
    candidate, plan, opt = prepared.candidate, prepared.plan, prepared.opt
    track_id = candidate.track_id
    checks = plan.checks
    cut_start, cut_end = plan.start, plan.end
    reason, review_required = prepared.reason, prepared.review_required
    replace_gap = plan.replace_gap_sec
    if checks.score_joins and bool(tighten.get("join_continuity_gate", False)):
        try:
            jc_cfg = JoinContinuityConfig.from_defaults(defaults)
            jc = cut_safety.assess_proposed_cut(
                project,
                track_id,
                cut_start,
                cut_end,
                timebase="source",
                config=jc_cfg,
                defaults=defaults,
                audio_caches={track_id: audio_cache} if audio_cache is not None else None,
            )
            if jc.verdict == "fail":
                return CutRejected("join_continuity")
            if jc.verdict == "review":
                review_required = True
                reason = f"{reason}:join_review"
        except Exception as exc:
            log.debug("join continuity scoring skipped: %s", exc)
            if candidate.cut_kind == "pause":
                return CutRejected("join_continuity")

    mute = plan.join is cut_policy.CutJoin.MUTE
    if mute:
        # Approval fades the clip into the hole as a padded cut fades into its pad.
        fade_ms = int(tighten.get("filler_pre_pad_fade_out_ms", 5))
        replace_gap = None
    else:
        fade_ms = recommend_cut_fade_ms(
            project,
            track_id,
            cut_start,
            cut_end,
            cut_kind=candidate.cut_kind,
            defaults=defaults,
            cache=prepared.jump_cache,
            audio_cache=audio_cache,
        )
    return _AnalyzedCut(
        hit_id=candidate.hit_id,
        track_id=track_id,
        start=cut_start,
        end=cut_end,
        reason=reason,
        review_required=review_required,
        crossfade_ms=fade_ms,
        cut_confidence=opt.confidence,
        boundary_mode=resolved_boundary_mode(opt),
        replace_gap_sec=replace_gap,
        next_burst_sec=plan.next_burst,
        scope=prepared.scope,
        decision_type="mute" if mute else "remove",
        pause_sec=prepared.heard_pause,
        pause_verified_for_coalesce=prepared.pause_verified_for_coalesce,
        peers_speaking=prepared.peers_speaking,
    )


def _analyze_candidate(
    project: EpisodeProject,
    candidate: _CutCandidate,
    defaults: dict[str, Any],
    *,
    audio_cache: TrackAudioCache | None = None,
    speaker_context: _SpeakerCutContext | None = None,
    word_index: CutWordIndex | None = None,
    peer_indexes: dict[str, PeerTrackSpeechIndex] | None = None,
    audio_caches: Mapping[str, TrackAudioCache] | None = None,
    session_air: SessionAir | None = None,
    timeline_caches: TrackRmsCacheSet | None = None,
) -> _AnalyzedCut | CutRejected:
    ctx = _PrepareContext(
        defaults,
        audio_cache=audio_cache,
        speaker_context=speaker_context,
        word_index=word_index,
        peer_indexes=peer_indexes,
        audio_caches=audio_caches,
        session_air=session_air,
        timeline_caches=timeline_caches,
    )
    prepared = _prepare_candidate(project, candidate, ctx)
    if isinstance(prepared, CutRejected):
        return prepared
    return _finish_candidate(project, prepared, defaults, audio_cache=audio_cache)


def analyze_candidates(
    project: EpisodeProject,
    candidates: list[_CutCandidate],
    defaults: dict[str, Any],
    *,
    audio_caches: Mapping[str, TrackAudioCache],
    speaker_context: _SpeakerCutContext | None,
    peer_indexes: dict[str, PeerTrackSpeechIndex] | None,
    word_indexes: Mapping[str, CutWordIndex],
    timeline_caches: TrackRmsCacheSet | None = None,
    session_air: SessionAir | None = None,
    max_workers: int | None = None,
) -> list[_AnalyzedCut | CutRejected]:
    """Analyze ``candidates``, results in candidate order (threaded when ``max_workers`` is N >= 2, or by default with enrolled speaker profiles; 1 is serial).

    ``timeline_caches`` is the stems set the workers read; a caller that goes on to apply the
    cuts passes the same set on, and it must be built on the caller's thread (#1471).

    Duplicate pause trims are dropped after the proposals have been resolved against each
    other (:func:`_resolve_analyzed_cuts`), so a trim whose twin does not survive is not
    lost with it.
    """
    with frozen_state():
        air = session_air or SessionAir(
            project, audio_caches=audio_caches, word_indexes=word_indexes
        )
        timeline = air.timeline
        if timeline_caches is None:
            timeline_caches = shared_timeline_rms_caches(project, defaults=defaults)

        def analyze(candidate: _CutCandidate) -> _AnalyzedCut | CutRejected:
            ctx = _PrepareContext(
                defaults,
                audio_cache=audio_caches.get(candidate.track_id),
                speaker_context=speaker_context,
                word_index=word_indexes.get(candidate.track_id),
                peer_indexes=peer_indexes,
                audio_caches=audio_caches,
                session_air=air,
                timeline_caches=timeline_caches,
                timeline=timeline,
            )
            prepared = _prepare_candidate(project, candidate, ctx)
            if isinstance(prepared, CutRejected):
                return prepared
            return _finish_candidate(project, prepared, defaults, audio_cache=ctx.audio_cache)

        return run_parallel(candidates, analyze, max_workers=max_workers)
