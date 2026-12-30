"""Check, write and archive one source removal."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from typing import Any, NamedTuple, cast

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import cut_effects, cut_policy, cut_safety, verdict_cache
from podcast_mcp.edits import pending_ops as _pending_ops
from podcast_mcp.edits.audio_cache import TrackAudioCache, source_jump_caches
from podcast_mcp.edits.audio_check_override import is_human_intent
from podcast_mcp.edits.cut_holds import CompletedHoldContext, _completed_holds
from podcast_mcp.edits.cut_inspect import source_cut_placement
from podcast_mcp.edits.cut_pads import _apply_replace_gap_pad, implicit_full_span_clips
from podcast_mcp.edits.cut_placement import CutScopeHold
from podcast_mcp.edits.cut_proof import (
    CarriedTimelineRms,
    TimelineRms,
    base_profile_stamp,
    shared_source_audio_caches,
    shared_timeline_rms_caches,
)
from podcast_mcp.edits.cut_speech import (
    CutSpeechConfirmation,
    SourceExtent,
    UnconfirmedCutSpeech,
    cut_speech_params,
)
from podcast_mcp.edits.decisions import _source_extents
from podcast_mcp.edits.edit_log import archive_decision
from podcast_mcp.edits.join_modes import automatic_fade_ms
from podcast_mcp.edits.padded_cut import settle_padded_cut
from podcast_mcp.edits.project_copy import cut_copy as _cut_copy
from podcast_mcp.edits.reinsert import writes_pad
from podcast_mcp.edits.ripple import RippledSpan, RippleRemoval, ripple_track_ids
from podcast_mcp.edits.tighten_reasons import is_pause_reason
from podcast_mcp.edits.timeline_ops import _write_punch_delete, _write_ripple_delete
from podcast_mcp.engines.pcm_cache import TrackRmsCache, TrackRmsCacheSet
from podcast_mcp.engines.windowed_rms import WindowMiss
from podcast_mcp.models import (
    ClipJoinMode,
    CutIntent,
    CutSpeech,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
)
from podcast_mcp.util.batch_scope import batch_scope, frozen_state, unscoped
from podcast_mcp.util.timebase import TimelineSec
from podcast_mcp.util.tracks import dialogue_track_ids


class SourceRemoved(NamedTuple):
    """What a source removal wrote: the first span, its tracks and params, and every span's cut."""

    timeline_start: float
    timeline_end: float
    track_ids: list[str]
    params: dict[str, Any]
    cuts: list[RippledSpan]

    @property
    def cut(self) -> tuple[Any, ...]:
        """The part a cached verdict must reproduce; the cuts carry ids minted per run."""
        return tuple(self[:4])


_Decided = tuple[EpisodeProject, SourceRemoved] | CutSpeechConfirmation | CutScopeHold


@dataclass(frozen=True, slots=True)
class _CheckOptions:
    defaults: EffectiveConfig
    manual: bool
    batch: Sequence[SourceExtent]
    record_log: bool
    override_peer_holds: set[str] | None
    measured: cut_safety.MeasuredSources | None
    timeline: TimelineRms | None
    placed: tuple[CutScopeHold | None, tuple[TimelineSec, TimelineSec]]
    key: str | None


@dataclass(frozen=True, slots=True)
class _WritePlan:
    actual: EditDecision
    span: tuple[TimelineSec, TimelineSec]
    prepared_pause: cut_safety.HeldPause | None
    removal: RippleRemoval | None
    speech: CutSpeech | None
    jumps: Mapping[str, TrackRmsCache]


def _apply_source_remove(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    defaults: EffectiveConfig,
    application_intent: CutIntent = CutIntent.PROGRAMMATIC,
    batch: Sequence[SourceExtent],
    record_log: bool = False,
    override_peer_holds: set[str] | None = None,
    measured: cut_safety.MeasuredSources | None = None,
    timeline: TimelineRms | None = None,
) -> _Decided:
    """Assess and write an ordinary source removal against current playback.

    Trusted human application intent can override acoustic peer evidence;
    ``override_peer_holds`` records those overrides for the caller's summary.
    Measurements share frozen state only until the first mutation. ``measured`` carries
    held-source measurements between cuts while ``project`` stays the same object.
    This writer completes every source, pad and edge write before policy can publish the copy.
    With the verdict cache on (#1958), a cut whose neighbourhood was already checked reuses
    that check; see ``verdict_cache``.
    """

    manual = is_human_intent(application_intent) or is_human_intent(edit.boundary_intent)
    key = entry = None
    placed = source_cut_placement(project, edit)
    stamp = base_profile_stamp(project, timeline, defaults) if verdict_cache.enabled() else None
    if stamp is not None:
        key = verdict_cache.verdict_key(
            project,
            edit,
            defaults=defaults,
            manual=manual,
            batch=batch,
            span=placed[1],
            base_profile=stamp,
        )
        entry = verdict_cache.lookup(key)
    check_opts = _CheckOptions(
        defaults=defaults,
        manual=manual,
        batch=batch,
        record_log=record_log,
        override_peer_holds=override_peer_holds,
        measured=measured,
        timeline=timeline,
        placed=placed,
        key=key,
    )
    if entry is not None and not verdict_cache.verifying():
        if entry.outcome is not None:
            return entry.outcome
        reused = _check_source_remove(
            project,
            edit,
            opts=check_opts,
            cached=entry,
        )
        if reused is not None:
            return reused
        entry = None
    decided = _check_source_remove(
        project,
        edit,
        opts=check_opts,
        cached=None,
        verify=entry,
    )
    return cast(_Decided, decided)  # only a reused check can return None


def _observe(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    defaults: EffectiveConfig,
    manual: bool,
    batch: Sequence[SourceExtent],
    audio_caches: dict[str, TrackAudioCache],
    timeline: TimelineRms | None,
    placed: tuple[CutScopeHold | None, tuple[TimelineSec, TimelineSec]],
) -> cut_safety.SourceCutObservations:
    """Observe the cut on the timeline caches ``timeline`` gives it, else on the project's own.

    A check on a windowed cache that reads outside its window (a word longer than the margin)
    is made again on caches built whole, never answered from a hole (#2357).
    """

    def observe(timeline_caches: TrackRmsCacheSet) -> cut_safety.SourceCutObservations:
        return cut_safety.observe_source_cut(
            project,
            edit,
            defaults=defaults,
            manual=manual,
            batch=batch,
            audio_caches=audio_caches,
            timeline_caches=timeline_caches,
            placed=placed,
        )

    if timeline is None:
        return observe(shared_timeline_rms_caches(project, defaults=defaults))
    reach = verdict_cache.check_reach_sec(project, edit, placed[1], defaults)
    try:
        return observe(timeline.caches_for(project, placed[1], reach=reach, defaults=defaults))
    except WindowMiss:
        return observe(timeline.whole(project, defaults=defaults))


def precompute_verdicts(
    project: EpisodeProject,
    ids: Iterable[str],
    *,
    defaults: EffectiveConfig,
    application_intent: CutIntent = CutIntent.PROGRAMMATIC,
    yield_to_approval: bool = False,
) -> int:
    """Check each pending source remove of ``ids`` now so a later approval can reuse the check.

    With ``yield_to_approval`` (the idle warm) it stops as soon as an approval is running: the
    checks already made stay cached and the approval does the rest rather than duplicating them.

    Nothing in ``project`` changes; every cut is checked on a copy, as ``approve_edits`` does.
    Returns how many cuts were checked; 0 while the verdict cache is off.
    """

    if not verdict_cache.enabled():
        return 0
    wanted = set(ids)
    removes = [
        e
        for e in project.edit_decisions
        if e.id in wanted
        and not e.applied
        and e.type == EditDecisionType.REMOVE
        and e.exact_range is None
        and e.timebase == "source"
    ]
    batch = _source_extents(removes)
    working = _cut_copy(project)
    measured: cut_safety.MeasuredSources = {}
    timeline = CarriedTimelineRms(working)
    checked = 0
    # Its own scope, never the caller's: what a check parks there (a consumed room-tone bed,
    # pad origins) belongs to one batch and must not leak from a trial into the real one.
    with unscoped(), batch_scope():
        # In approval order, each cut on the project as the earlier ones left it, so the
        # neighbourhood a check sees (and so its key) is the one the approval will see.
        for edit in sorted(removes, key=lambda e: e.start, reverse=True):
            if yield_to_approval and verdict_cache.approval_running():
                break
            checked += 1
            applied = _apply_source_remove(
                working,
                edit,
                defaults=defaults,
                application_intent=application_intent,
                batch=tuple(batch.values()),
                measured=measured,
                timeline=timeline,
            )
            if isinstance(applied, (CutSpeechConfirmation, CutScopeHold)):
                batch.pop(edit.id)  # held: the approval drops it from the batch too
                continue
            working = applied[0]
            measured.clear()
            timeline.applied(applied[1].timeline_start)
    return checked


def _check_source_remove(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    opts: _CheckOptions,
    cached: verdict_cache.CachedVerdict | None,
    verify: verdict_cache.CachedVerdict | None = None,
) -> tuple[EpisodeProject, SourceRemoved] | CutSpeechConfirmation | CutScopeHold | None:
    """One full check and write; with ``cached``, reuse its observation and skip the check.

    Returns ``None`` only for a reused check whose written cut differs from the recorded one.
    """

    candidate = _cut_copy(project)
    pads: list[cut_effects.PadEffect] = []
    with verdict_cache.recording() as marks, ExitStack() as proof:
        proof.enter_context(frozen_state())
        caches = (
            shared_source_audio_caches(project)
            if cached is None
            and not opts.manual
            and (is_pause_reason(edit.reason) or writes_pad(edit))
            else {}
        )
        observation = (
            cached.observation
            if cached is not None
            else _observe(
                project,
                edit,
                defaults=opts.defaults,
                manual=opts.manual,
                batch=opts.batch,
                audio_caches=caches,
                timeline=opts.timeline,
                placed=opts.placed,
            )
        )
        pause = observation.pause if isinstance(observation.pause, cut_safety.HeldPause) else None
        actual = (
            edit.model_copy(update={"replace_gap_sec": None})
            if is_pause_reason(edit.reason) and not opts.manual
            else edit
        )
        pad_ids = dialogue_track_ids(project) if writes_pad(actual) else []
        jumps = {t: c.jump for t, c in caches.items()} or source_jump_caches(project, pad_ids)
        result = _write_source_remove(
            candidate,
            edit,
            proof=proof,
            plan=_WritePlan(
                actual=actual,
                span=observation.span,
                prepared_pause=pause,
                removal=observation.removal,
                speech=observation.peers.removed,
                jumps=jumps,
            ),
            record_log=opts.record_log,
            pads=pads,
            defaults=opts.defaults,
        )
        written = verdict_cache.written_digest(result.cut)
        padded = verdict_cache.pads_digest(pads)
        if cached is not None and (written, padded) != (cached.written, cached.pads):
            return None
        outcome: CutSpeechConfirmation | CutScopeHold | None = None
        if cached is None:
            ids = frozenset({edit.id})
            try:
                held = _completed_holds(
                    project,
                    candidate,
                    ids,
                    defaults=opts.defaults,
                    context=CompletedHoldContext(
                        manual_ids=ids if opts.manual else frozenset(),
                        pauses={edit.id: observation.pause},
                        join=cut_policy.CutJoin.PADDED
                        if actual.replace_gap_sec
                        else cut_policy.CutJoin.SPLICE,
                        observation=observation,
                        pads=pads,
                        peers=observation.peers,
                        owned=observation.removal is not None
                        and bool(observation.removal.selected),
                        measured=opts.measured,
                    ),
                )
            except UnconfirmedCutSpeech as asked:
                outcome = asked.confirmation
            else:
                outcome = held[0] if held else None
    if cached is None:
        if verify is not None:
            fresh = verdict_cache.written_digest((outcome, observation))
            known = verdict_cache.written_digest((verify.outcome, verify.observation))
            if (fresh, written, padded) != (known, verify.written, verify.pads):
                raise AssertionError(f"verdict cache entry differs from a full check ({edit.id})")
        verdict_cache.store(
            opts.key, verdict_cache.CachedVerdict(observation, outcome, written, padded), marks
        )
    if outcome is not None:
        return outcome
    if (
        opts.manual
        and opts.override_peer_holds is not None
        and isinstance(observation.peers.mapped, cut_safety.ResolvedCutScope)
        and observation.peers.mapped.cause in {"peer_speech", "speaker_bleed"}
    ):
        opts.override_peer_holds.add(edit.id)
    return candidate, result


def _apply_pause_edge_fades(
    project: EpisodeProject,
    edit: EditDecision,
    prepared_pause: cut_safety.HeldPause | None,
    defaults: EffectiveConfig,
) -> tuple[cut_effects.PauseEdgeFade, ...]:
    effects = prepared_pause.effects if prepared_pause is not None else ()
    matches = [
        (edge, clips[0])
        for edge in effects
        if (clips := cut_effects.pause_edge_clips(project, edge))
    ]
    for edge, clip in matches:
        left = edge.side == "left"
        fade_ms = automatic_fade_ms(
            project,
            clip.fade_out_ms if left else clip.fade_in_ms,
            edge.milliseconds,
            defaults,
            splice_fade_ms=edit.crossfade_ms,
        )
        if left:
            clip.fade_out_ms = fade_ms
        else:
            clip.fade_in_ms, clip.join_in_mode = fade_ms, ClipJoinMode.FADE
    return effects


def _write_track_source_remove(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    tid: str,
    plan: _WritePlan,
    record_log: bool,
    defaults: EffectiveConfig,
) -> SourceRemoved:
    tl_start, tl_end = map(float, plan.span)
    report = _write_punch_delete(
        project, tid, tl_start, tl_end, record_log=record_log, defaults=defaults
    )
    return SourceRemoved(
        tl_start,
        tl_end,
        [tid],
        {
            "per_track_source": report["per_track_source"],
            "replace_gap_sec": None,
            "scope": "track",
            "use_inaudible_opt": False,
            "source_start": plan.actual.start,
            "source_end": plan.actual.end,
            **({"source_id": edit.source_id} if edit.source_timeline_span is not None else {}),
        },
        [RippledSpan(tl_start, tl_end, report["per_track_source"], None)],
    )


def _write_session_source_remove(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    plan: _WritePlan,
    tracks: list[str],
    record_log: bool,
    pads: list[cut_effects.PadEffect],
    defaults: EffectiveConfig,
) -> SourceRemoved:
    assert plan.removal is not None
    pause = plan.prepared_pause is not None
    talk = ripple_track_ids(project)  # the gap moves what the cut moved, except an edited track
    spans: list[RippledSpan] = []
    report = _write_ripple_delete(
        project,
        plan.removal,
        cut_speech=plan.speech,
        record_log=record_log,
        params={"use_inaudible_opt": False},
        defaults=defaults,
        spans_out=spans,
        pad_follows=(plan.actual.replace_gap_sec or 0) > 0,
    )
    tl_start, tl_end = report["timeline_start"], report["timeline_end"]
    per_track = report["per_track_source"]
    track_ids = list(per_track.keys()) or dialogue_track_ids(project) or [edit.track_id]
    samples, pad = _apply_replace_gap_pad(
        project,
        plan.actual,
        tl_start,
        exact_seam=pause,
        jumps=plan.jumps,
        effects=pads,
        defaults=defaults,
        removed_ripple=(tl_start, tl_end, tracks),
        talk=talk,
    )
    effects = _apply_pause_edge_fades(project, edit, plan.prepared_pause, defaults)
    cuts = settle_padded_cut(project, spans, pad) if pad is not None else spans
    return SourceRemoved(
        tl_start,
        tl_end,
        track_ids,
        {
            "per_track_source": per_track,
            "replace_gap_sec": plan.actual.replace_gap_sec,
            "scope": edit.scope or "session",
            "use_inaudible_opt": False,
            "source_start": plan.actual.start,
            "source_end": plan.actual.end,
            **({"source_id": edit.source_id} if edit.source_timeline_span is not None else {}),
            "crossfade_ms": plan.actual.crossfade_ms,
            "next_burst_sec": plan.actual.next_burst_sec,
            "pad_samples": samples,
            **(
                {
                    "loss_sec": tl_end - tl_start - (plan.actual.replace_gap_sec or 0.0),
                    "edge_fades": [
                        {
                            "track_id": edge.track_id,
                            "source_id": edge.source_id,
                            "source_sec": edge.source_sec,
                            "timeline_sec": edge.timeline_sec,
                            "side": edge.side,
                            "milliseconds": edge.milliseconds,
                            "source_start": edge.source_start,
                            "source_end": edge.source_end,
                            "inherited_ms": edge.inherited_ms,
                        }
                        for edge in effects
                    ],
                }
                if pause
                else {}
            ),
            **cut_speech_params(plan.speech),
        },
        cuts,
    )


def _write_source_remove(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    proof: ExitStack,
    plan: _WritePlan,
    record_log: bool,
    pads: list[cut_effects.PadEffect],
    defaults: EffectiveConfig,
) -> SourceRemoved:
    scope = edit.scope or "session"
    tid = _pending_ops.require_track_id(edit)
    tracks = (
        [tid] if plan.removal is None else ripple_track_ids(project, plan.removal.edited_track_ids)
    )
    implicit = implicit_full_span_clips(project, tracks)
    proof.close()
    project.clips.extend(implicit)
    if scope == "track":
        return _write_track_source_remove(
            project, edit, tid=tid, plan=plan, record_log=record_log, defaults=defaults
        )
    return _write_session_source_remove(
        project,
        edit,
        plan=plan,
        tracks=tracks,
        record_log=record_log,
        pads=pads,
        defaults=defaults,
    )


def archive_removal(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    operation: str,
    track_ids: list[str],
    params: dict[str, Any],
    cuts: Sequence[RippledSpan],
) -> None:
    """One applied-edit record per removed span, each with the inverse that puts it back.

    The latest span is written first, as :func:`_write_ripple_delete` writes its own.
    """
    for span in reversed(cuts):
        archive_decision(
            project,
            edit,
            operation=operation,
            timeline_start=span.start,
            timeline_end=span.end,
            track_ids=track_ids,
            params={**params, **span.params()},
            inverse=span.inverse,
        )
