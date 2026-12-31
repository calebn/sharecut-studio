"""Orchestration and wire-envelope helpers for host MCP edit and cut tools."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from typing_extensions import TypedDict

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EditService, with_audio_check
from podcast_mcp.services.document_sync.host_submit import (
    host_command_result,
    submit_host_command_result,
    submit_host_document_command,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.tracks import dialogue_track_ids

log = logging.getLogger(__name__)


class TimeRangeCutWire(TypedDict):
    track_id: str
    start: float
    end: float
    status: str
    edit_ids: list[str]


class UtteranceCutWire(TypedDict):
    operation: Literal["cut_utterance"]
    utterance_index: int
    text: str
    use_inaudible_opt: bool | None
    status: str
    edit_ids: list[str]


class WordsCutWire(TypedDict):
    operation: Literal["cut_words"]
    track_id: str
    source_id: str | None
    start_word_index: int
    end_word_index: int
    text: str
    use_inaudible_opt: bool | None
    status: str
    edit_ids: list[str]


class RejectEditsWire(TypedDict):
    operation: Literal["reject_edits"]
    rejected_count: int
    rejected_ids: list[str]
    unknown_ids: list[str]


class UpdatePendingEditWire(TypedDict):
    operation: Literal["update_pending_edit"]
    edit: Any


class ApplyEditsWire(TypedDict):
    operation: str
    applied_count: int


def submit_range_cut_proposal(
    project_path: str | Path,
    start: float,
    end: float,
    command_id: str,
    *,
    track_ids: list[str] | None = None,
    mode: Literal["gap", "ripple"] = "gap",
) -> Mapping[str, Any]:
    """Build an exact-range cut target and submit ``EditSelectedRange`` for host review."""
    ws = ProjectWorkspace.open(project_path)
    lanes = track_ids if track_ids is not None else dialogue_track_ids(ws.project)
    target = EditService(ws).selected_range_target(start, end, lanes)
    reply = submit_host_document_command(
        project_path,
        "EditSelectedRange",
        {"targets": [target.model_dump(mode="json")], "action": "cut", "mode": mode},
        command_id=command_id,
    )
    return host_command_result(reply)


def submit_time_range_cut(
    project_path: str | Path,
    track_id: str,
    start: float,
    end: float,
    *,
    reason: str,
    use_inaudible_opt: bool | None = None,
) -> TimeRangeCutWire:
    """Stage ``StageTimeRangeCut`` and format the wire summary."""
    result = submit_host_command_result(
        project_path,
        "StageTimeRangeCut",
        {
            "track_id": track_id,
            "start": start,
            "end": end,
            "reason": reason,
            "use_inaudible_opt": use_inaudible_opt,
        },
    )
    return {
        "track_id": track_id,
        "start": start,
        "end": end,
        "status": str(result["status"]),
        "edit_ids": list(result["edit_ids"]),
    }


def submit_utterance_cut(
    project_path: str | Path,
    utterance_index: int,
    *,
    expected_text: str | None = None,
    use_inaudible_opt: bool | None = None,
) -> UtteranceCutWire:
    """Stage ``StageUtteranceCut`` and format the wire summary."""
    result = submit_host_command_result(
        project_path,
        "StageUtteranceCut",
        {
            "utterance_index": utterance_index,
            "expected_text": expected_text,
            "use_inaudible_opt": use_inaudible_opt,
        },
    )
    return {
        "operation": "cut_utterance",
        "utterance_index": utterance_index,
        "text": str(result["text"]),
        "use_inaudible_opt": use_inaudible_opt,
        "status": str(result["status"]),
        "edit_ids": list(result["edit_ids"]),
    }


def submit_words_cut(
    project_path: str | Path,
    track_id: str,
    start_word_index: int,
    end_word_index: int,
    *,
    expected_text: str | None = None,
    use_inaudible_opt: bool | None = None,
    source_id: str | None = None,
) -> WordsCutWire:
    """Stage ``StageWordsCut`` and format the wire summary."""
    result = submit_host_command_result(
        project_path,
        "StageWordsCut",
        {
            "track_id": track_id,
            "start_word_index": start_word_index,
            "end_word_index": end_word_index,
            "source_id": source_id,
            "expected_text": expected_text,
            "use_inaudible_opt": use_inaudible_opt,
        },
    )
    return {
        "operation": "cut_words",
        "track_id": track_id,
        "source_id": source_id,
        "start_word_index": start_word_index,
        "end_word_index": end_word_index,
        "text": str(result["text"]),
        "use_inaudible_opt": use_inaudible_opt,
        "status": str(result["status"]),
        "edit_ids": list(result["edit_ids"]),
    }


def submit_reject_edits(project_path: str | Path, ids: list[str]) -> RejectEditsWire:
    """Submit ``RejectEdits`` and format the wire summary; refused when no id is pending."""
    result = submit_host_command_result(project_path, "RejectEdits", {"ids": ids})
    unknown = list(result["unknown_ids"])
    rejected = [i for i in dict.fromkeys(ids) if i not in unknown]
    if unknown and not rejected:
        raise CodedValueError(
            f"No pending edit has the id {', '.join(unknown)}, so nothing was rejected. "
            "List the pending edits again.",
            code="edit_not_found",
        )
    return {
        "operation": "reject_edits",
        "rejected_count": int(result["count"]),
        "rejected_ids": rejected,
        "unknown_ids": unknown,
    }


def submit_update_pending_edit(
    project_path: str | Path,
    edit_id: str,
    start: float,
    end: float,
    expected: Mapping[str, Any],
    *,
    snap: bool = True,
    override_audio_checks: bool = False,
) -> UpdatePendingEditWire:
    """Submit ``UpdatePendingEdit`` as ``mcp:host`` and format the wire summary."""
    result = submit_host_command_result(
        project_path,
        "UpdatePendingEdit",
        {
            "id": edit_id,
            "start": start,
            "end": end,
            "expected": dict(expected),
            "snap": snap,
            "override_audio_checks": override_audio_checks,
        },
        client_id="mcp:host",
    )
    return {
        "operation": "update_pending_edit",
        "edit": result["edit"],
    }


def _audit_proposed_edits(
    project_path: str | Path, ids: list[str]
) -> tuple[dict[str, str | None], bool]:
    try:
        return EditService(ProjectWorkspace.open(project_path)).check_proposed(ids)
    except Exception:  # advisory: the proposal is committed, the check must not fail the call
        log.debug("Advisory edit audit failed", exc_info=True)
        return {}, False


def submit_propose_tighten(
    project_path: str | Path,
    *,
    edit_mode: str | None = None,
    intensity: str | None = None,
) -> Mapping[str, Any]:
    """Submit ``ProposeTighten`` and attach advisory audio-check status to each edit."""
    result = submit_host_command_result(
        project_path,
        "ProposeTighten",
        {"edit_mode": edit_mode, "intensity": intensity},
    )
    held, checked = _audit_proposed_edits(project_path, [e["id"] for e in result["edits"]])
    return with_audio_check(dict(result), held, checked)


def submit_apply_auto_edits(project_path: str | Path) -> ApplyEditsWire:
    """Submit ``ApplyAutoEdits`` and format the wire summary."""
    result = submit_host_command_result(project_path, "ApplyAutoEdits", {})
    return {
        "operation": str(result["operation"]),
        "applied_count": int(result["applied_count"]),
    }
