from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request

from podcast_mcp.gui.response_schemas import (
    CommentActionItemResult,
    CommentDeletedResult,
    CommentReplyResult,
    CommentResponse,
)
from podcast_mcp.gui.routes.deps import (
    coded_exception_error,
    coded_http_error,
    host_gate_for_client,
    resolve_project,
)
from podcast_mcp.gui.schemas import (
    CommentActionDoneRequest,
    CommentCreateRequest,
    CommentPatchRequest,
    CommentReplyRequest,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import CommentService
from podcast_mcp.services.document_sync import (
    DocumentCommandType,
    DocumentConflictError,
    submit_host_command_result,
)

router = APIRouter()
_HOST_GATE = [Depends(host_gate_for_client)]


def _submit_comment_command(
    path: Path,
    command_type: DocumentCommandType,
    payload: dict[str, Any],
) -> dict[str, Any]:
    try:
        return dict(
            submit_host_command_result(
                path,
                command_type,
                payload,
                client_id="host-gui",
                role="viewer",
            )
        )
    except DocumentConflictError as exc:
        if exc.code in ("comment_not_found", "action_item_not_found"):
            raise coded_exception_error(404, exc, code="comment_not_found") from exc
        if exc.code in ("track_not_found", "edit_not_found"):
            raise coded_exception_error(400, exc, code="comment_invalid") from exc
        raise coded_exception_error(409, exc, code="document_conflict") from exc
    except ValueError as exc:
        raise coded_exception_error(400, exc, code="comment_invalid") from exc


@router.post("/api/comments", dependencies=_HOST_GATE, response_model=CommentResponse)
def create_comment(
    req: CommentCreateRequest,
    request: Request,
) -> dict[str, Any]:
    path = resolve_project(req.path, request)
    comment = _submit_comment_command(
        path,
        "AddComment",
        {
            "body": req.body,
            "author": req.author,
            "timeline_start": req.timeline_start,
            "timeline_end": req.timeline_end,
            "track_ids": req.track_ids or None,
            "action_texts": req.action_texts or None,
            "edit_decision_id": req.edit_decision_id,
        },
    )
    return {"comment": comment}


@router.patch(
    "/api/comments/{comment_id}",
    dependencies=_HOST_GATE,
    response_model=CommentResponse,
)
def patch_comment(
    comment_id: str,
    req: CommentPatchRequest,
    request: Request,
) -> dict[str, Any]:
    path = resolve_project(req.path, request)
    if req.resolved is not None:
        if not req.by:
            raise coded_http_error(
                400, "by is required when setting resolved", code="comment_resolver_required"
            )
        comment = _submit_comment_command(
            path,
            "ResolveComment",
            {
                "comment_id": comment_id,
                "by": req.by,
                "resolved": req.resolved,
            },
        )
        return {"comment": comment}
    if (
        req.body is not None
        or req.track_ids is not None
        or req.timeline_start is not None
        or req.timeline_end is not None
    ):
        comment = _submit_comment_command(
            path,
            "UpdateComment",
            {
                "comment_id": comment_id,
                "body": req.body,
                "track_ids": req.track_ids,
                "timeline_start": req.timeline_start,
                "timeline_end": req.timeline_end,
            },
        )
        return {"comment": comment}
    ws = ProjectWorkspace.open(path)
    try:
        comment = CommentService(ws).get(comment_id).model_dump()
    except KeyError as exc:
        raise coded_exception_error(404, exc, code="comment_not_found") from exc
    return {"comment": comment}


@router.post(
    "/api/comments/{comment_id}/actions/{action_id}/done",
    dependencies=_HOST_GATE,
    response_model=CommentActionItemResult,
)
def action_done(
    comment_id: str,
    action_id: str,
    req: CommentActionDoneRequest,
    request: Request,
) -> dict[str, Any]:
    path = resolve_project(req.path, request)
    return _submit_comment_command(
        path,
        "SetActionDone",
        {
            "comment_id": comment_id,
            "action_id": action_id,
            "done": req.done,
            "by": req.by,
        },
    )


@router.post(
    "/api/comments/{comment_id}/replies",
    dependencies=_HOST_GATE,
    response_model=CommentReplyResult,
)
def create_reply(
    comment_id: str,
    req: CommentReplyRequest,
    request: Request,
) -> dict[str, Any]:
    path = resolve_project(req.path, request)
    return _submit_comment_command(
        path,
        "AddReply",
        {
            "comment_id": comment_id,
            "body": req.body,
            "author": req.author,
        },
    )


@router.delete(
    "/api/comments/{comment_id}",
    dependencies=_HOST_GATE,
    response_model=CommentDeletedResult,
)
def remove_comment(
    comment_id: str,
    request: Request,
    path: str,
) -> dict[str, Any]:
    project_path = resolve_project(path, request)
    return _submit_comment_command(
        project_path,
        "DeleteComment",
        {"comment_id": comment_id},
    )
