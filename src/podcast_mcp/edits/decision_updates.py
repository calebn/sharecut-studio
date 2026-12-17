"""Pending edit decision retiming above the cut-application and decision layers."""

from __future__ import annotations

from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import cut_application
from podcast_mcp.edits.audio_check_override import active_override
from podcast_mcp.edits.command_proposals import require_editable
from podcast_mcp.edits.inaudible_cuts import CutWordIndex, optimize_source_cut_range
from podcast_mcp.edits.pending_ops import is_pending_op
from podcast_mcp.models import CutIntent, EditDecision, EditDecisionType, EpisodeProject
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError


def _clear_triage_if_moved(
    edit: EditDecision,
    original: EditDecision,
    req_start: float,
    req_end: float,
    req_track_ids: list[str] | None,
) -> None:
    if (
        req_start != original.start
        or req_end != original.end
        or edit.start != original.start
        or edit.end != original.end
        or (req_track_ids is not None and list(req_track_ids) != original.track_ids)
    ):
        edit.triage_source = None
        edit.triage_rationale = None


def _update_split_edit(
    edit: EditDecision,
    at_time: float,
    track_ids: list[str] | None,
    boundary_intent: CutIntent,
) -> EditDecision:
    bounds_changed = at_time != edit.start or at_time != edit.end
    tracks_changed = track_ids is not None and list(track_ids) != edit.track_ids
    edit.start = at_time
    edit.end = at_time
    edit.timebase = "timeline"
    edit.boundary_intent = boundary_intent
    if track_ids is not None:
        edit.track_ids = list(track_ids)
        if track_ids:
            edit.track_id = track_ids[0]
    if bounds_changed or tracks_changed:
        edit.triage_source = None
        edit.triage_rationale = None
    return edit


def update_pending_edit(
    project: EpisodeProject,
    edit_id: str,
    *,
    start: float,
    end: float,
    snap: bool = True,
    track_ids: list[str] | None = None,
    boundary_intent: CutIntent = CutIntent.PROGRAMMATIC,
    defaults: EffectiveConfig,
) -> EditDecision:
    """Update a pending edit decision's range; optionally inaudible-snap.

    Under the owner's audio-check override the bounds stay exactly as given: no snapping,
    and the edit records them as chosen boundaries so approval does not re-hold them.
    """
    if active_override() is not None:
        snap = False
        boundary_intent = CutIntent.HUMAN_BOUNDARIES
    edit = next((e for e in project.edit_decisions if e.id == edit_id), None)
    if edit is None:
        raise CodedKeyError(f"edit decision not found: {edit_id}", code="edit_not_found")
    require_editable(edit)

    if edit.exact_range is not None:
        raise CodedValueError(
            "Exact ranges cannot change source timing. Select the range again.",
            code="exact_range_locked",
        )

    if edit.type == EditDecisionType.SPLIT:
        return _update_split_edit(edit, float(start), track_ids, boundary_intent)

    if is_pending_op(edit):
        raise CodedValueError(
            "Pending chapter, ducking, and envelope proposals cannot be retimed directly; "
            "reject and propose again.",
            code="pending_op_not_retimed",
        )

    if edit.track_id is None:
        raise CodedValueError(
            "Pending operation has no track to retime.",
            code="pending_op_not_retimed",
        )

    if end <= start:
        raise CodedValueError(
            "end must be after start. Pick an end later than the start.",
            code="range_end_before_start",
        )

    original = edit
    if (
        edit.type == EditDecisionType.REMOVE
        and edit.timebase == "source"
        and edit.source_timeline_span is not None
    ):
        edit = cut_application.resize_source_remove(project, edit, start=start, end=end)
    else:
        edit = edit.model_copy(deep=True)
        edit.start = start
        edit.end = end
    cut_application.require_source_remove(project, edit)
    if snap:
        track_id = edit.track_id
        assert track_id is not None
        optimizer_kwargs: dict[str, Any] = {"defaults": defaults}
        if edit.source_id is not None:
            selected_transcript = project.transcript_for_source(track_id, edit.source_id)
            optimizer_kwargs["word_index"] = CutWordIndex.from_transcript(
                selected_transcript, track_id
            )
        opt = optimize_source_cut_range(
            project,
            track_id,
            start,
            end,
            source_id=edit.source_id,
            **optimizer_kwargs,
        )
        if edit.type == EditDecisionType.REMOVE and edit.source_timeline_span is not None:
            edit = cut_application.resize_source_remove(
                project, original, start=opt.start, end=opt.end
            )
        else:
            edit.start = opt.start
            edit.end = opt.end
        edit.boundary_mode = opt.mode
        edit.cut_confidence = opt.confidence
    else:
        if start != original.start or end != original.end:
            edit.boundary_mode = None
            edit.cut_confidence = None
        edit.start = start
        edit.end = end
    _clear_triage_if_moved(edit, original, start, end, track_ids)
    edit.boundary_intent = boundary_intent
    cut_application.assess_source_offer(project, edit, defaults=defaults)
    cut_application.require_source_remove(project, edit)
    project.edit_decisions = [edit if row is original else row for row in project.edit_decisions]
    return edit
