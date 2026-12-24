"""Held writes to what review links play, reviewers' approvals and a person's recording track.

The payload is the plan the host read, so a changed plan is refused.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict
from typing import Any

from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.history.session import run_pending_epilogue
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.util.coded_error import CodedValueError


def _require_same(
    p: Mapping[str, Any], fresh: Mapping[str, Any], *, code: str, message: str
) -> None:
    if any(p[key] != value for key, value in fresh.items()):
        raise DocumentConflictError(message, code=code)


def _settle(ws: ProjectWorkspace, project: EpisodeProject) -> None:
    run_pending_epilogue(project)
    ws.save()


def _write_in_command(
    ws: ProjectWorkspace,
    label: str,
    fn: Callable[[EpisodeProject], object],
    *,
    operation: str,
    params: dict[str, Any],
) -> object:
    """``submit_record_mutation`` inside a command: a second submit would journal twice."""
    return ws.mutate(f"before {label}", f"after {label}", fn, operation=operation, params=params)


def assign_record_track(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    from podcast_mcp.services.record import RecordSessionService, RecordTrackService

    with ws.transaction() as project:
        if RecordSessionService.active_session_id(project, bypass_cache=True) != p["session_id"]:
            raise DocumentConflictError(
                "The open record room changed after this was asked for.",
                code="record_room_changed",
            )
        service = RecordTrackService(ws, p["session_id"])
        plan = service.plan(p["participant_id"], p["track"])
        _require_same(
            p,
            asdict(plan),
            code="track_assignment_changed",
            message="Who records where changed after this was asked for.",
        )
        result = service.assign(p["participant_id"], p["track"], write=_write_in_command)
        if not plan.staged:
            _settle(ws, ws.project)
        return result


def set_active_review_version(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    from podcast_mcp.services.collaboration import ReviewService

    with ws.transaction() as project:
        _require_same(
            p,
            ReviewService.version_plan(project, p["version_id"]),
            code="review_version_changed",
            message="The review versions changed after this was asked for.",
        )
        ReviewService.choose_version(project, p["version_id"])
        _settle(ws, project)
        return {"active_version_id": p["version_id"]}


def clear_review_approval(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    from podcast_mcp.services.collaboration import LiveApprovalService

    with ws.transaction() as project:
        try:
            cleared = LiveApprovalService.clear_pinned(ws, p["approvals"])
        except CodedValueError as exc:
            raise DocumentConflictError.wrapping(exc, code=exc.code) from exc
        _settle(ws, project)
        return {"cleared": cleared}
