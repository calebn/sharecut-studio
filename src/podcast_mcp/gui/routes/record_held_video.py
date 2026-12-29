"""Host routes for camera video this computer holds that the project does not use."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from fastapi import APIRouter, Request
from pydantic import BaseModel

from podcast_mcp.gui.host_reveal import REVEAL_UNAVAILABLE, reveal_in_file_manager
from podcast_mcp.gui.response_schemas_record_held_video import (
    RecordVideoAddResponse,
    RecordVideoDeleteResponse,
    RecordVideoRevealResponse,
)
from podcast_mcp.gui.routes.deps import (
    coded_exception_error,
    coded_http_error,
    require_loopback_peer,
    resolve_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.record import (
    RecordUploadError,
    add_unused_video,
    delete_unused_video,
    unused_video_path,
)
from podcast_mcp.util.coded_error import CodedValueError

router = APIRouter()

_T = TypeVar("_T")


class SegmentRefBody(BaseModel):
    take_index: int
    segment_index: int


class HeldVideoBody(BaseModel):
    path: str
    participant_id: str
    #: The segments the host saw listed; nothing else is touched.
    segments: list[SegmentRefBody]


class HeldVideoRevealBody(SegmentRefBody):
    path: str
    participant_id: str


def _answer(action: Callable[[], _T]) -> _T:
    try:
        return action()
    except CodedValueError as exc:
        raise coded_exception_error(409, exc, code="invalid_record_request") from exc
    except RecordUploadError as exc:
        raise coded_exception_error(400, exc, code="invalid_record_request") from exc


def _on_listed(
    action: Callable[..., Any], session_id: str, body: HeldVideoBody, request: Request
) -> dict[str, Any]:
    ws = ProjectWorkspace.open(resolve_project(body.path, request))
    segments = [(ref.take_index, ref.segment_index) for ref in body.segments]
    return dict(_answer(lambda: action(ws, session_id, body.participant_id, segments=segments)))


@router.post("/api/record/sessions/{session_id}/video/add", response_model=RecordVideoAddResponse)
def post_record_session_video_add(
    session_id: str, body: HeldVideoBody, request: Request
) -> dict[str, Any]:
    return _on_listed(add_unused_video, session_id, body, request)


@router.post(
    "/api/record/sessions/{session_id}/video/delete", response_model=RecordVideoDeleteResponse
)
def post_record_session_video_delete(
    session_id: str, body: HeldVideoBody, request: Request
) -> dict[str, Any]:
    return _on_listed(delete_unused_video, session_id, body, request)


@router.post(
    "/api/record/sessions/{session_id}/video/reveal", response_model=RecordVideoRevealResponse
)
def post_record_session_video_reveal(
    session_id: str, body: HeldVideoRevealBody, request: Request
) -> dict[str, bool]:
    """Show the file in this computer's file manager; loopback peers only."""
    require_loopback_peer(request)
    ws = ProjectWorkspace.open(resolve_project(body.path, request))
    segment = (body.take_index, body.segment_index)
    path = _answer(lambda: unused_video_path(ws, session_id, body.participant_id, segment))
    if not reveal_in_file_manager(path):
        raise coded_http_error(409, REVEAL_UNAVAILABLE, code="reveal_unavailable")
    return {"revealed": True}
