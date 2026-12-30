"""Placement and pause checks of a source remove that write no audio edit."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import cut_placement
from podcast_mcp.edits import pending_ops as _pending_ops
from podcast_mcp.edits.audio_cache import TrackAudioCache
from podcast_mcp.edits.cut_placement import CutScopeHold
from podcast_mcp.edits.cut_speech import assess_cut_speech
from podcast_mcp.edits.filler_pacing import pause_trim_is_imperceptible
from podcast_mcp.edits.placement_spans import played_span, whole_span
from podcast_mcp.edits.session_air import SessionAir
from podcast_mcp.edits.source_removals import ScopeChangedAtApproval, cut_label
from podcast_mcp.edits.tighten_reasons import is_part_of_pause_reason, is_pause_reason
from podcast_mcp.edits.timeline_ops import plan_ripple_delete
from podcast_mcp.engines.clip_origin import lane_player
from podcast_mcp.engines.pcm_cache import TrackRmsCacheSet
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EditDecision, EditDecisionType, EpisodeProject
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.util.timebase import SourceSec, TimelineSec

_ACTIVE_SESSION_TIMELINE: ContextVar[SessionTimeline | None] = ContextVar(
    "_ACTIVE_SESSION_TIMELINE", default=None
)


@contextmanager
def _scoped_session_timeline(st: SessionTimeline | None) -> Iterator[None]:
    if st is None:
        yield
        return
    token = _ACTIVE_SESSION_TIMELINE.set(st)
    try:
        yield
    finally:
        _ACTIVE_SESSION_TIMELINE.reset(token)


def source_cut_placement(
    project: EpisodeProject, edit: EditDecision
) -> tuple[CutScopeHold | None, tuple[TimelineSec, TimelineSec]]:
    """The placement hold (if any) and the timeline span of a source remove; cheap."""
    st = _ACTIVE_SESSION_TIMELINE.get()
    placement = cut_placement.inspect_source_remove_placement(project, edit, timeline=st)
    if not isinstance(placement, CutScopeHold):
        return None, placement
    witness = edit.source_timeline_span
    spans = (st or SessionTimeline(project)).map_source_span(
        _pending_ops.require_track_id(edit), SourceSec(edit.start), SourceSec(edit.end)
    )
    span = (
        (TimelineSec(witness.start), TimelineSec(witness.end))
        if witness
        else spans[0]
        if spans
        else (TimelineSec(edit.start), TimelineSec(edit.end))
    )
    return placement, span


def resize_source_remove(
    project: EpisodeProject, saved: EditDecision, *, start: float, end: float
) -> EditDecision:
    current = cut_placement.inspect_source_remove_placement(project, saved)
    if isinstance(current, CutScopeHold):
        raise ScopeChangedAtApproval([current], {}, {saved.id: cut_label(project, saved)})
    candidate = saved.model_copy(deep=True, update={"start": start, "end": end})
    placement = cut_placement.inspect_source_remove_placement(
        project, candidate, check_witness=False
    )
    if isinstance(placement, CutScopeHold):
        raise ScopeChangedAtApproval([placement], {}, {saved.id: cut_label(project, saved)})
    expected_start = float(current[0]) + (start - saved.start)
    expected_end = float(current[1]) + (end - saved.end)
    if (
        abs(float(placement[0]) - expected_start) > 1e-6
        or abs(float(placement[1]) - expected_end) > 1e-6
    ):
        hold = CutScopeHold(saved.id, (), "source_geometry")
        raise ScopeChangedAtApproval([hold], {}, {saved.id: cut_label(project, saved)})
    candidate.source_timeline_span = RangeInterval(
        start=float(placement[0]), end=float(placement[1])
    )
    return candidate


def record_suggested_cut_speech(
    project: EpisodeProject,
    decision: EditDecision,
    *,
    defaults: EffectiveConfig,
    timeline_caches: TrackRmsCacheSet | None = None,
    timeline: SessionTimeline | None = None,
) -> None:
    """Record on a suggested session ripple the other speech it would cut.

    Programmatic approval holds that speech for trusted interactive review as changed.
    """
    if decision.type != EditDecisionType.REMOVE:
        return
    span = cut_placement.inspect_source_remove_placement(project, decision, timeline=timeline)
    if isinstance(span, CutScopeHold):
        return
    decision.cut_speech = assess_cut_speech(
        project,
        plan_ripple_delete(
            project,
            float(span[0]),
            float(span[1]),
            edited_track_ids=[_pending_ops.require_track_id(decision)],
            use_inaudible_opt=False,
            timeline=timeline,
            defaults=defaults,
        ),
        defaults=defaults,
        timeline_caches=timeline_caches,
    )


def inspect_source_remove(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    heard_pause_sec: float | None = None,
    audio_caches: Mapping[str, TrackAudioCache] | None = None,
    placement: tuple[TimelineSec, TimelineSec] | None = None,
    pause_air: Callable[[], SessionAir] | None = None,
    timeline: SessionTimeline | None = None,
) -> tuple[float, float] | CutScopeHold:
    """Assess final SOURCE bounds, optionally sharing pause evidence from the same project state."""
    span: tuple[TimelineSec, TimelineSec] | CutScopeHold = (
        placement
        if placement is not None
        else cut_placement.inspect_source_remove_placement(project, edit, timeline=timeline)
    )
    if isinstance(span, CutScopeHold):
        return span
    if is_pause_reason(edit.reason):
        st = timeline or SessionTimeline(project)
        loss = float(span[1] - span[0]) - (edit.replace_gap_sec or 0.0)
        if loss <= 0:
            return CutScopeHold(edit.id, (), "pause_not_shorter")
        heard = 0.0 if is_part_of_pause_reason(edit.reason) else heard_pause_sec
        if heard is None:
            air = pause_air() if pause_air else SessionAir(project, audio_caches=audio_caches)
            heard = air.silence_around(float(span[0]), float(span[1]))
        if heard is None:
            tid = _pending_ops.require_track_id(edit)
            transcript = project.transcript_for_track(tid)
            words = (
                [w for w in transcript.words if not w.suppressed and not w.ignored]
                if transcript
                else []
            )
            before = max((w.end for w in words if w.end <= edit.start), default=None)
            after = min((w.start for w in words if w.start >= edit.end), default=None)
            if before is not None and after is not None:
                heard = sum(
                    float(e - s)
                    for s, e in st.map_source_span(tid, SourceSec(before), SourceSec(after))
                )
            else:
                heard = float(span[1] - span[0])
        if pause_trim_is_imperceptible(loss, heard):
            return CutScopeHold(edit.id, (), "pause_imperceptible")
    return float(span[0]), float(span[1])


def require_requested_source_span(project: EpisodeProject, edit: EditDecision) -> None:
    placement = cut_placement.inspect_source_remove_placement(project, edit)
    if isinstance(placement, CutScopeHold):
        raise ScopeChangedAtApproval([placement], {})


def require_source_remove(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    heard_pause_sec: float | None = None,
    timeline: SessionTimeline | None = None,
) -> None:
    if edit.type != EditDecisionType.REMOVE or edit.exact_range is not None or edit.applied:
        return
    assessment = inspect_source_remove(
        project,
        edit,
        heard_pause_sec=heard_pause_sec,
        timeline=timeline or _ACTIVE_SESSION_TIMELINE.get(),
    )
    if isinstance(assessment, CutScopeHold):
        raise ScopeChangedAtApproval([assessment], {}, {edit.id: cut_label(project, edit)})


def coalesced_timeline_span(
    project: EpisodeProject,
    survivor: EditDecision,
    *,
    requested: bool,
    timeline: SessionTimeline,
    skip_counts: dict[str, int] | None,
) -> RangeInterval | None:
    """Resolve the merged ``source_timeline_span`` for a coalesced decision, or record hold."""
    tid = _pending_ops.require_track_id(survivor)
    plays = lane_player(project)
    has_lane_clips = any(plays(clip, tid) for clip in project.clips)
    selected_source_ids = project.equivalent_source_ids(tid, survivor.source_id)
    s_lo, s_hi = SourceSec(survivor.start), SourceSec(survivor.end)
    if None in selected_source_ids and not has_lane_clips:
        merged_spans = timeline.map_source_span(tid, s_lo, s_hi)
    elif has_lane_clips:
        merged_spans = timeline.map_placements_source_span(tid, selected_source_ids, s_lo, s_hi)
    else:
        merged_spans = []
    whole = survivor.start, survivor.end
    find = played_span if requested else whole_span
    merged_span = find(project, tid, survivor.source_id, whole, merged_spans, timeline=timeline)
    if merged_span is None:
        if skip_counts is None:
            raise ScopeChangedAtApproval([CutScopeHold(survivor.id, (), "source_geometry")], {})
        skip_counts["source_geometry"] = skip_counts.get("source_geometry", 0) + 1
        return None
    return RangeInterval(start=float(merged_span[0]), end=float(merged_span[1]))
