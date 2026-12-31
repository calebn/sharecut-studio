from __future__ import annotations

from typing import Any, Literal

from podcast_mcp.mcp.args import JsonObject, JsonObjectList
from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.models import EditMode
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    EditService,
    RollBoundaryTarget,
    TimelineService,
    TrimBoundaryTarget,
)
from podcast_mcp.services.document_sync import (
    host_command_result,
    submit_host_command_result,
    submit_host_document_command,
    submit_paste_segment,
)


def move_segment_tool(
    project_path: str,
    source_start: float,
    source_end: float,
    insert_at: float,
) -> str:
    """Cut a timeline segment and reinsert it at a new time (ripple move)."""
    return to_json(
        submit_host_command_result(
            project_path,
            "MoveSegment",
            {"source_start": source_start, "source_end": source_end, "insert_at": insert_at},
        )
    )


def move_clips_tool(project_path: str, clips: JsonObjectList) -> str:
    """Move clips in session time and/or onto another track (no neighbor ripple).

    ``clips`` is a list of ``{clip_id, timeline_start, track_id}``.
    The volume points over a clip go along, and the other clips keep their levels.
    Inter-track moves keep the originating media via ``source_id``. Unlike
    ``move_segment_tool``, this does not cut a range on every dialogue lane.
    """
    result = submit_host_document_command(project_path, "MoveClips", {"clips": clips})
    return to_json(
        host_command_result(result) or {"ok": result.get("ok"), "operation": "move_clips"}
    )


def move_by_text_tool(
    project_path: str,
    source_query: str,
    destination_query: str,
    position: Literal["before", "after"] = "after",
) -> str:
    """Move a transcript-matched segment before or after another transcript match."""
    result = submit_host_command_result(
        project_path,
        "MoveByText",
        {
            "source_query": source_query,
            "destination_query": destination_query,
            "position": position,
        },
    )
    return to_json(result)


def insert_gap_tool(
    project_path: str,
    at_time: float,
    duration_sec: float = 1.0,
) -> str:
    """Open pure silence on the timeline (split + shift).

    Do not use to fake a beat after a tight handoff unless the user asks —
    prefer keeping existing room tone via ``suggest_handoff_cut_tool`` bounds.
    """
    result = submit_host_command_result(
        project_path, "InsertGap", {"at_time": at_time, "duration_sec": duration_sec}
    )
    return to_json(result)


def trim_clip_edge_tool(
    project_path: str,
    clip_id: str,
    edge: Literal["in", "out"],
    source_sec: float,
    mode: Literal["ripple", "gap"] = "ripple",
    override_audio_checks: bool = False,
) -> str:
    """Move one clip's ``in`` or ``out`` edge to ``source_sec`` (source-media seconds).

    ``mode="ripple"`` moves every dialogue track by the duration change, so speakers
    stay in sync: a track with a clip edge at the same instant (a session-wide cut)
    moves that edge too, and every other track loses or gains the same span.
    ``mode="gap"`` moves only the grabbed edge and leaves silence or fills the gap to
    the neighbouring clip; nothing else moves. Expansion is clamped to unused source
    between the neighbouring clips. A timing correction inside the clip can stop the edge
    short of ``source_sec``; the reply then carries ``step_stop`` with where it stopped
    and why. The fix for a ``speech_crosses_cut`` hypothesis
    from ``audition_context_tool`` is its ``evidence.fix`` (clip, edge, source_sec,
    mode). Same operation as the DAW trim handle (``TrimClipEdge``); undoable. Follow
    with ``render_preview``.
    The automatic audio checks hold a harsh edge or another speaker's speech and name the
    finding; ``override_audio_checks=true`` moves the edge to exactly ``source_sec`` anyway
    and records the override.
    """
    edit_mode = EditMode(mode)
    ws = ProjectWorkspace.open(project_path)
    with ws.transaction():
        revision = (
            EditService(ws)
            .boundary_context(TrimBoundaryTarget(clip_id=clip_id, edge=edge, mode=edit_mode))
            .token
        )
    return to_json(
        submit_host_command_result(
            project_path,
            "TrimClipEdge",
            {
                "clip_id": clip_id,
                "edge": edge,
                "source_sec": source_sec,
                "mode": edit_mode.value,
                "expected_token": revision,
                "override_audio_checks": override_audio_checks,
            },
            client_id="mcp:host",
        )
    )


def roll_clip_join_tool(
    project_path: str,
    left_clip_id: str,
    right_clip_id: str,
    delta_sec: float,
) -> str:
    """Roll the join between two neighbouring clips by ``delta_sec`` source seconds.

    Positive moves the join later: the left clip gains material and the right clip
    starts later in its source, so the pair keeps its length and later clips stay put.
    Same operation as the Studio roll seam (``RollClipJoin``); undoable. The clips must
    abut (touch within the join tolerance, see ``clips_abut``); across a gap the call is
    refused with ``error_code`` ``roll_needs_abutting_clips`` and nothing changes. Use
    ``trim_clip_edge_tool`` to move one edge and ripple instead. A timing correction
    inside either clip can stop the roll short; the reply then carries ``step_stop``
    with where it stopped and why.
    """
    ws = ProjectWorkspace.open(project_path)
    token = (
        EditService(ws)
        .boundary_context(
            RollBoundaryTarget(left_clip_id=left_clip_id, right_clip_id=right_clip_id)
        )
        .token
    )
    reply = submit_host_document_command(
        project_path,
        "RollClipJoin",
        {
            "left_clip_id": left_clip_id,
            "right_clip_id": right_clip_id,
            "delta_sec": delta_sec,
            "expected_token": token,
        },
    )
    return to_json(host_command_result(reply))


def delete_clips_tool(
    project_path: str,
    clip_ids: list[str],
    mode: Literal["ripple", "gap"] = "gap",
    override_audio_checks: bool = False,
) -> str:
    """Delete whole clips by id, as the Studio clip Delete and Ripple delete do.

    ``clip_ids`` lists the clips to delete (see ``list_clips_tool``).
    ``mode="gap"`` leaves silence where each clip was and moves nothing else;
    ``mode="ripple"`` closes the clips' spans on every dialogue track, so speakers stay
    in sync. A ripple that would cut speech outside the deleted clips (another track's,
    or an unselected clip's on the same track) changes nothing and returns
    ``needs_confirmation``; the host decides whether to apply it anyway.
    Submits ``DeleteClip`` on the document plane; undoable.
    For a time range across tracks use ``ripple_delete_tool``.
    """
    payload: dict[str, Any] = {
        "clip_ids": clip_ids,
        "mode": EditMode(mode).value,
        "override_audio_checks": override_audio_checks,
    }
    return to_json(
        host_command_result(
            submit_host_document_command(project_path, "DeleteClip", payload, client_id="mcp:host")
        )
    )


def duplicate_segment_tool(
    project_path: str,
    source_start: float,
    source_end: float,
    insert_at: float,
) -> str:
    """Duplicate a timeline segment at a new time."""
    return to_json(
        submit_host_command_result(
            project_path,
            "DuplicateSegment",
            {"source_start": source_start, "source_end": source_end, "insert_at": insert_at},
        )
    )


def copy_segment_tool(
    project_path: str,
    start: float,
    end: float,
    track_ids: list[str] | None = None,
) -> str:
    """Copy ``[start, end)`` timeline seconds the way Studio Copy / Cut fill the clipboard.

    Read-only. Returns ``{duration, extracts}``: the clips of every track in range, or
    only ``track_ids``, with ``levels`` where those tracks have volume curves. Pass it whole
    to ``paste_segment_tool``, which takes the edit mode. To cut and paste, copy first, then cut (``propose_range_cut_tool``, or
    ``delete_clips_tool`` with its ``mode``).
    """
    ws = ProjectWorkspace.open(project_path)
    clipboard = TimelineService(ws).copy_segment(start, end, track_ids)
    return to_json(clipboard.model_dump(mode="json"))


def paste_segment_tool(
    project_path: str,
    insert_at: float,
    clipboard: JsonObject,
    mode: Literal["ripple", "gap"] = "ripple",
) -> str:
    """Paste a ``copy_segment_tool`` clipboard at ``insert_at`` timeline seconds (Studio Paste).

    ``mode="ripple"`` opens ``duration`` of time on every dialogue track at
    ``insert_at``, and on a music or effect track the clipboard names beside them, then
    places each extract on its own track; it needs a dialogue extract. ``mode="gap"``
    replaces ``[insert_at, insert_at + duration)`` on the pasted dialogue, music or
    sound-effect tracks. The same clipboard can be pasted again. A clipboard naming an
    ineligible track, unknown source or impossible range is rejected with a ``paste_*``
    code. Submits ``PasteSegment`` on the document plane; an agent's paste is held for the host at agent review `required`.
    """
    return to_json(submit_paste_segment(project_path, insert_at, clipboard, mode=EditMode(mode)))


def list_clips_tool(
    project_path: str, track_id: str | None = None, include_timing_steps: bool = False
) -> str:
    """List clips in timeline order for one track or all tracks when track_id is omitted.

    A clip with `timing_steps` has timing corrections, so its timeline length is not
    `source_end - source_start`; `include_timing_steps` adds the step list.
    """
    ws = ProjectWorkspace.open(project_path)
    listing = TimelineService(ws).list_clips(track_id, include_timing_steps=include_timing_steps)
    return to_json(listing.model_dump())


def list_applied_edits_tool(
    project_path: str,
    track_id: str | None = None,
    timeline_start: float | None = None,
    timeline_end: float | None = None,
) -> str:
    """List applied edits in a timeline window."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(
        EditService(ws).list_applied_edits(
            track_id=track_id,
            timeline_start=timeline_start,
            timeline_end=timeline_end,
        )
    )


def render_status_tool(project_path: str) -> str:
    """Report stem freshness and whether dialogue balance measurements are stale.

    `reconciliation.pending` is true only while a background reconcile runs inside the Studio
    (GUI) process; this tool, run over stdio or the CLI, always reads false, so stale with
    pending false is not a failed reconcile. `reconciliation.auto` is false when policy turns
    the reconcile off.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(EditService(ws).render_status())
