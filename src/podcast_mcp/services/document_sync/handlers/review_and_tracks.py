"""Held writes to what review links play and to reviewers' approvals.

The payload is the plan the host read, so a changed plan is refused.
"""

from __future__ import annotations

from collections.abc import Mapping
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
