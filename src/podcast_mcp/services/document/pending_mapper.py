"""Map pending edit decisions onto the episode timeline for the DAW view."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from typing_extensions import TypedDict

from podcast_mcp.edits.command_proposals import changes_since
from podcast_mcp.edits.cut_policy import review_fields
from podcast_mcp.edits.pending_preview import pending_suggest_reason
from podcast_mcp.edits.range_target import range_is_current
from podcast_mcp.edits.tighten_hits import (
    is_harsh_tighten_hit,
    is_listen_one_by_one_hit,
    join_risk_from_decision,
    why_line,
)
from podcast_mcp.edits.timeline_span import (
    map_source_span_fields,
    source_remove_timeline_spans,
)
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import CommandProposal, EditDecision, EditDecisionType, EpisodeProject
from podcast_mcp.util.timebase import SourceSec

_PENDING_OP_TYPES = frozenset(
    {
        EditDecisionType.ADD_CHAPTER,
        EditDecisionType.APPLY_DUCKING,
        EditDecisionType.SET_ENVELOPE,
    }
)


class _UnsureFields(TypedDict, total=False):
    unsure_words: Sequence[Mapping[str, Any]]
    unsure_count: int


class _ProposalFields(TypedDict, total=False):
    kind: str
    sound_kind: str | None
    label: str | None
    suggested_action: str | None
    chapter_title: str | None
    chapter_url: str | None
    ducking_depth_db: float | None
    ducking_region_count: int | None
    point_count: int | None
    command_type: str
    overrides_audio_checks: bool
    changes_since: int | None
    details: list[str]


class PendingEditTimelineRow(TypedDict, total=False):
    """Timeline-mapped pending edit row returned to the DAW projection."""

    exact_range: dict[str, Any] | None
    id: str
    author: str | None
    track_id: str
    track_ids: list[str]
    type: str
    reason: str | None
    source_start: float | None
    source_end: float | None
    timeline_start: float | None
    timeline_end: float | None
    source_start_timeline: float | None
    source_end_timeline: float | None
    timeline_spans: list[dict[str, float]]
    mappable: bool
    suggest_reason: str | None
    crossfade_ms: float | None
    boundary_mode: str | None
    cut_confidence: float | None
    review_required: bool
    applied: bool
    timebase: str
    scope: str
    join_risk: dict[str, Any] | None
    harsh: bool
    listen_one_by_one: bool
    unsure_words: Sequence[Mapping[str, Any]]
    unsure_count: int
    kind: str
    sound_kind: str | None
    label: str | None
    suggested_action: str | None
    chapter_title: str | None
    chapter_url: str | None
    ducking_depth_db: float | None
    ducking_region_count: int | None
    point_count: int | None
    command_type: str
    overrides_audio_checks: bool
    changes_since: int | None
    details: list[str]
    why: str | None


@dataclass(frozen=True, slots=True)
class _MappedSpan:
    mappable: bool
    timeline_spans: list[dict[str, float]]
    timeline_start: float | None
    timeline_end: float | None
    source_start: float | None
    source_end: float | None
    source_start_timeline: float | None
    source_end_timeline: float | None
    timebase: str
    exact_range_track_ids: list[str] | None = None


def _unsure_fields(
    unsure_words: Mapping[str, Sequence[Mapping[str, Any]]] | None, edit_id: str
) -> _UnsureFields:
    if unsure_words is None:
        return {}
    words = unsure_words.get(edit_id, [])
    return {"unsure_words": words, "unsure_count": len(words)}


def _resolve_track_ids(
    decision: EditDecision, exact_range_track_ids: list[str] | None
) -> tuple[str, list[str]]:
    if exact_range_track_ids is not None:
        return (decision.track_id or ""), exact_range_track_ids
    if decision.type == EditDecisionType.ADD_CHAPTER:
        return "", []
    if decision.type == EditDecisionType.APPLY_DUCKING:
        duck = decision.ducking_proposal
        raw = (
            decision.track_ids
            or (duck.target_track_ids if duck is not None else None)
            or (duck.track_ids if duck is not None else None)
            or ([decision.track_id] if decision.track_id else [])
        )
        ids = list(raw)
        return (ids[0] if ids else ""), ids
    if decision.type == EditDecisionType.COMMAND:
        ids = list(decision.track_ids or ([decision.track_id] if decision.track_id else []))
        return (ids[0] if ids else ""), ids
    if decision.type == EditDecisionType.SET_ENVELOPE:
        env = decision.envelope_proposal
        tid = env.track_id if env is not None else (decision.track_id or "")
        return tid, ([tid] if tid else [])
    ids = list(decision.track_ids or ([decision.track_id] if decision.track_id else []))
    return (decision.track_id or ""), ids


def _held_details(project: EpisodeProject, held: CommandProposal) -> list[str] | None:
    from podcast_mcp.export.held_exports import export_details
    from podcast_mcp.feed.writer import write_details
    from podcast_mcp.services.media import HeldTransfer
    from podcast_mcp.services.pipeline import export_run_details, run_details

    details: dict[str, Callable[[], list[str]]] = {
        "WriteFeed": lambda: write_details(project),
        "RunPipeline": lambda: run_details(held.payload),
        "TransferOriginals": lambda: HeldTransfer.details(held.payload),
        "ExportTranscript": lambda: export_details(project, held),
        "ExportSocialClips": lambda: export_details(project, held),
        "ExportAudio": lambda: export_run_details(project, held),
        "ExportPart": lambda: export_run_details(project, held),
        "ExportVideo": lambda: export_run_details(project, held),
    }
    build = details.get(held.command_type)
    return build() if build else None


def _proposal_fields(project: EpisodeProject, decision: EditDecision) -> _ProposalFields:
    if decision.type == EditDecisionType.COMMAND and decision.command_proposal is not None:
        held = decision.command_proposal
        command: _ProposalFields = {
            "kind": "proposal",
            "sound_kind": None,
            "label": held.summary,
            "suggested_action": None,
            "command_type": held.command_type,
            "overrides_audio_checks": held.overrides_audio_checks,
            "changes_since": changes_since(project, held),
        }
        if details := _held_details(project, held):
            command["details"] = details
        return command
    if decision.type == EditDecisionType.ADD_CHAPTER:
        ch = decision.chapter_proposal
        return {
            "kind": "proposal",
            "sound_kind": None,
            "label": "Chapter",
            "suggested_action": None,
            "chapter_title": ch.title if ch is not None else None,
            "chapter_url": ch.url if ch is not None else None,
        }
    if decision.type == EditDecisionType.APPLY_DUCKING:
        duck = decision.ducking_proposal
        depth: float | None = None
        if duck is not None:
            depth = duck.resolved_depth_db if duck.resolved_depth_db is not None else duck.depth_db
        return {
            "kind": "proposal",
            "sound_kind": None,
            "label": "Music ducking",
            "suggested_action": None,
            "ducking_depth_db": depth,
            "ducking_region_count": duck.region_count if duck is not None else None,
            "point_count": duck.point_count if duck is not None else None,
        }
    if decision.type == EditDecisionType.SET_ENVELOPE:
        env = decision.envelope_proposal
        point_count: int | None = None
        if env is not None:
            point_count = env.point_count if env.point_count is not None else len(env.points)
        return {
            "kind": "proposal",
            "sound_kind": None,
            "label": "Volume envelope",
            "suggested_action": None,
            "point_count": point_count,
        }
    fields = review_fields(decision.reason)
    return {
        "kind": fields["kind"],
        "sound_kind": fields["sound_kind"],
        "label": fields["label"],
        "suggested_action": fields["suggested_action"],
    }


def _timeline_span_for_op(decision: EditDecision) -> _MappedSpan:
    at = float(decision.start)
    raw_end = float(decision.end)
    tl_end = at if abs(raw_end - at) < 1e-9 else raw_end
    return _MappedSpan(
        mappable=True,
        timeline_spans=[{"start": at, "end": max(tl_end, at)}],
        timeline_start=at,
        timeline_end=tl_end,
        source_start=None,
        source_end=None,
        source_start_timeline=None,
        source_end_timeline=None,
        timebase="timeline",
    )


def _map_source_track_spans(
    project: EpisodeProject,
    timeline: SessionTimeline,
    decision: EditDecision,
    type_val: str,
) -> _MappedSpan:
    assert decision.track_id is not None
    source_scoped = (
        type_val == EditDecisionType.REMOVE.value
        and decision.timebase == "source"
        and (decision.source_id is not None or decision.source_timeline_span is not None)
    )
    tl_start: float | None
    tl_end: float | None
    if source_scoped:
        projected = source_remove_timeline_spans(project, decision, timeline)
        spans = projected or []
        mappable = projected is not None
        tl_start = spans[0]["start"] if spans else None
        tl_end = spans[-1]["end"] if spans else None
        src_start_tl, src_end_tl = tl_start, tl_end
    else:
        mappable, spans, tl_start, tl_end = map_source_span_fields(
            timeline, decision.track_id, decision.start, decision.end
        )
        start_pt = timeline.source_to_timeline(decision.track_id, SourceSec(float(decision.start)))
        end_pt = timeline.source_to_timeline(decision.track_id, SourceSec(float(decision.end)))
        src_start_tl = float(start_pt) if start_pt is not None else None
        src_end_tl = float(end_pt) if end_pt is not None else None
    return _MappedSpan(
        mappable=mappable,
        timeline_spans=spans,
        timeline_start=tl_start,
        timeline_end=tl_end,
        source_start=decision.start,
        source_end=decision.end,
        source_start_timeline=src_start_tl,
        source_end_timeline=src_end_tl,
        timebase=str(decision.timebase),
    )


def _unplaced_span(
    decision: EditDecision,
    *,
    source_start: float | None = None,
    source_end: float | None = None,
) -> _MappedSpan:
    return _MappedSpan(
        mappable=False,
        timeline_spans=[],
        timeline_start=None,
        timeline_end=None,
        source_start=source_start,
        source_end=source_end,
        source_start_timeline=None,
        source_end_timeline=None,
        timebase=str(decision.timebase),
    )


def _command_has_no_span(decision: EditDecision) -> bool:
    from podcast_mcp.services.document_sync import COMMANDS

    held = decision.command_proposal
    if held is None:
        return False
    spec = COMMANDS.get(held.command_type)
    if spec is None:
        return False
    return spec.describe(held.payload).span is None


def _map_decision_spans(
    project: EpisodeProject,
    timeline: SessionTimeline,
    decision: EditDecision,
    type_val: str,
) -> _MappedSpan:
    if decision.exact_range is not None:
        target = decision.exact_range
        return _MappedSpan(
            mappable=range_is_current(project, target),
            timeline_spans=[r.model_dump() for r in target.intervals],
            timeline_start=target.intervals[0].start,
            timeline_end=target.intervals[-1].end,
            source_start=None,
            source_end=None,
            source_start_timeline=None,
            source_end_timeline=None,
            timebase=str(decision.timebase),
            exact_range_track_ids=target.track_ids,
        )
    if decision.type == EditDecisionType.COMMAND:
        if _command_has_no_span(decision):
            return _unplaced_span(decision)
        return _timeline_span_for_op(decision)
    if decision.type in _PENDING_OP_TYPES:
        return _timeline_span_for_op(decision)
    if type_val == "split" or decision.timebase == "timeline":
        at = float(decision.start)
        raw_end = float(decision.end)
        tl_end = at if abs(raw_end - at) < 1e-9 else raw_end
        return _MappedSpan(
            mappable=True,
            timeline_spans=[{"start": at, "end": max(tl_end, at)}],
            timeline_start=at,
            timeline_end=tl_end,
            source_start=at,
            source_end=at,
            source_start_timeline=None,
            source_end_timeline=None,
            timebase=str(decision.timebase),
        )
    if decision.track_id is None:
        return _unplaced_span(
            decision,
            source_start=decision.start,
            source_end=decision.end,
        )
    return _map_source_track_spans(project, timeline, decision, type_val)


def _map_one_decision(
    project: EpisodeProject,
    timeline: SessionTimeline,
    speaker_names: Mapping[str, str | None],
    decision: EditDecision,
    unsure_words: Mapping[str, Sequence[Mapping[str, Any]]] | None,
) -> PendingEditTimelineRow:
    from podcast_mcp.services.document_sync import held_as_shown

    decision = held_as_shown(project, decision)
    type_val = decision.type.value if hasattr(decision.type, "value") else str(decision.type)
    span = _map_decision_spans(project, timeline, decision, type_val)
    track_id, track_ids = _resolve_track_ids(decision, span.exact_range_track_ids)
    row: PendingEditTimelineRow = {
        "exact_range": decision.exact_range.model_dump(mode="json")
        if decision.exact_range
        else None,
        "id": decision.id,
        "author": decision.author,
        "track_id": track_id,
        "track_ids": track_ids,
        "type": type_val,
        "reason": decision.reason,
        "source_start": span.source_start,
        "source_end": span.source_end,
        "timeline_start": span.timeline_start,
        "timeline_end": span.timeline_end,
        "source_start_timeline": span.source_start_timeline,
        "source_end_timeline": span.source_end_timeline,
        "timeline_spans": span.timeline_spans,
        "mappable": span.mappable,
        "suggest_reason": pending_suggest_reason(project, decision, timeline),
        "crossfade_ms": decision.crossfade_ms,
        "boundary_mode": decision.boundary_mode,
        "cut_confidence": decision.cut_confidence,
        "review_required": decision.review_required,
        "applied": decision.applied,
        "timebase": span.timebase,
        "scope": decision.scope,
        "join_risk": join_risk_from_decision(decision),
        "harsh": is_harsh_tighten_hit(decision),
        "listen_one_by_one": is_listen_one_by_one_hit(decision),
        "why": why_line(decision, speaker_name=speaker_names.get(track_id)),
    }
    row.update(_unsure_fields(unsure_words, decision.id))
    row.update(_proposal_fields(project, decision))
    return row


def map_pending_edits_to_timeline(
    project: EpisodeProject,
    decisions: list[EditDecision],
    *,
    unsure_words: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """Map pending edit decisions from source or timeline clock to timeline intervals.

    ``unsure_words`` maps an edit id to the unsure transcript words inside its cut (the
    document layer decides which; ``TranscriptService.unsure_words_for``). With it, each row
    carries ``unsure_words`` and ``unsure_count``; without it, rows omit both.
    """
    timeline = SessionTimeline(project, frozen=True)
    speaker_names = {t.id: t.speaker for t in project.tracks}
    return [
        dict(_map_one_decision(project, timeline, speaker_names, decision, unsure_words))
        for decision in decisions
    ]
