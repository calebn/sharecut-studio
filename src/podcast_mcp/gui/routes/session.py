from __future__ import annotations

import logging
import sqlite3
from collections.abc import Mapping
from typing import Any, cast

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from podcast_mcp.gui.poll_meta import session_file_meta
from podcast_mcp.gui.response_schemas_host import (
    SessionCommandResponse,
    SessionMetaResponse,
    SessionStateResponse,
)
from podcast_mcp.gui.routes.deps import coded_exception_error, require_authz, resolve_project
from podcast_mcp.gui.schemas import SessionCommandRequest, ViewerSessionSnapshot
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.remote_mcp import ws_roster_request_allowed
from podcast_mcp.services.session_sync import (
    CommandType,
    SessionAccess,
    SessionApiSnapshot,
    SessionMeta,
    SessionSyncService,
    SubmitResult,
    dispatch_ws_client_message,
    publish_viewer_snapshot,
    read_session_state,
    submit_client_command,
)

router = APIRouter()
logger = logging.getLogger(__name__)

_VIEWER_STATE_ERROR_MESSAGES = {
    "invalid_viewer_state": "View state could not be updated. Refresh and try again.",
    "viewer_state_failed": "View state could not be saved just now. Try again in a moment.",
}


def _publish_viewer_blob(
    project: EpisodeProject, body: ViewerSessionSnapshot, *, heartbeat: bool = True
) -> SessionApiSnapshot:
    """Shared by ``POST /api/session/state`` and the WS ``ViewerState`` frame."""
    return publish_viewer_snapshot(project, body.model_dump(exclude_none=True), heartbeat=heartbeat)


def _viewer_state_error(code: str, exc: Exception) -> dict[str, Any]:
    logger.warning("ws viewer state error (%s): %s", code, exc)
    detail = _VIEWER_STATE_ERROR_MESSAGES.get(
        code, "View state could not be updated. Refresh and try again."
    )
    return {"type": "Error", "code": code, "detail": detail}


def apply_ws_viewer_state(
    svc: SessionSyncService,
    raw: Any,
    *,
    client_id: str,
    role: str,
    label: str | None,
) -> dict[str, Any]:
    """WS twin of ``POST /api/session/state``: viewer blob -> typed commands.

    Blocking (several sqlite writes): ``host_ws`` runs it in a worker thread.
    Only the host socket dispatches it; ``apply_ws_client_message`` (shared with
    the guest share socket) does not, so a guest frame cannot reach it.
    The socket's own ``client_id`` and ``label`` replace any value in the blob,
    so a socket cannot publish as another client or under another name. No
    ``PresenceHeartbeat``: the socket carries its own ``Presence`` frames.
    A bad blob or a service error answers with an ``Error`` frame and the
    socket stays open.
    """
    try:
        body = ViewerSessionSnapshot.model_validate(raw)
    except ValidationError as exc:
        return _viewer_state_error("invalid_viewer_state", exc)
    body = body.model_copy(update={"client_id": client_id, "label": label})
    try:
        snapshot = _publish_viewer_blob(svc.project, body, heartbeat=False)
    except ValueError as exc:
        return _viewer_state_error("invalid_viewer_state", exc)
    except sqlite3.Error as exc:
        return _viewer_state_error("viewer_state_failed", exc)
    return {
        "type": "Echo",
        "command": {"type": "ViewerState", "client_id": client_id, "role": role},
        "snapshot": snapshot,
    }


def apply_ws_client_message(
    svc: SessionSyncService,
    msg: dict[str, Any],
    *,
    client_id: str,
    role: str,
    label: str | None,
    seq: int,
    access: SessionAccess | None = None,
) -> tuple[Mapping[str, Any] | None, int]:
    """Handle one inbound WS client message. Returns (echo_or_none, next_seq).

    Shared with the guest share socket. ``ViewerState`` is host-only and handled
    by ``host_ws`` via ``apply_ws_viewer_state``; here it is ignored like any
    unknown type.
    """
    return dispatch_ws_client_message(
        svc,
        msg,
        client_id=client_id,
        role=role,
        label=label,
        seq=seq,
        access=access,
        allow_roster_request=lambda: ws_roster_request_allowed(f"host:{client_id}"),
    )


@router.get("/api/session/meta", response_model=SessionMetaResponse)
def get_session_meta(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> SessionMeta:
    require_authz(request)
    project_path = resolve_project(path, request)
    return session_file_meta(project_path)


@router.get(
    "/api/session/state",
    response_model=SessionStateResponse,
    response_model_exclude_unset=True,
)
def get_session_state(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> SessionApiSnapshot | JSONResponse:
    require_authz(request)
    project_path = resolve_project(path, request)
    ws = ProjectWorkspace.open(project_path)
    state = read_session_state(ws.project)
    if state is None:
        return JSONResponse(
            status_code=404,
            content={"available": False},
        )
    return state


@router.post(
    "/api/session/command",
    response_model=SessionCommandResponse,
    response_model_exclude_unset=True,
)
def post_session_command(
    body: SessionCommandRequest,
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> SubmitResult:
    require_authz(request, client_id=body.client_id, role=body.role)
    project_path = resolve_project(path, request)
    ws = ProjectWorkspace.open(project_path)
    svc = SessionSyncService(ws.project)
    try:
        return submit_client_command(
            svc,
            command_type=cast(CommandType, body.type),
            payload=body.payload,
            client_id=body.client_id,
            role=body.role,
            client_seq=body.client_seq,
            command_id=body.command_id,
            causation_id=body.causation_id,
        )
    except Exception as exc:
        raise coded_exception_error(400, exc, code="session_command_refused") from exc


@router.post(
    "/api/session/state",
    response_model=SessionStateResponse,
    response_model_exclude_unset=True,
)
def post_session_state(
    body: ViewerSessionSnapshot,
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> SessionApiSnapshot:
    """Viewer blob -> typed commands (Ack, presence heartbeat, durable deltas)."""
    require_authz(request)
    project_path = resolve_project(path, request)
    ws = ProjectWorkspace.open(project_path)
    return _publish_viewer_blob(ws.project, body)
