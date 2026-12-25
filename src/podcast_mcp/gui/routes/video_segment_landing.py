"""Host-only HTTP adapter for the video segment continuity route (VID-14)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from podcast_mcp.gui.routes.deps import coded_http_error, resolve_project
from podcast_mcp.models import load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import audit_camera_segment_continuity
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.redact import mentions_host_path
from podcast_mcp.util.video_gate import video_enabled

router = APIRouter()
_T = TypeVar("_T")

_NOT_FOUND_CODES = frozenset({"missing_media", "camera_absent"})
_CONFLICT_CODES = frozenset({"no_video", "conflict", "sha256_mismatch"})
_DEFAULT_GAP_EPSILON_SEC: float = 1e-3


class _FromAttr(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class SegmentContinuitySpanResponse(_FromAttr):
    segment_index: int
    media_id: str
    rung_id: str
    width: int
    height: int
    fps: float
    timeline_start_sec: float
    timeline_end_sec: float
    is_rung_transition: bool
    gap_before_sec: float


class CameraContinuityAuditResponse(_FromAttr):
    visible: bool = False
    take_id: str = ""
    camera_id: str = ""
    spans: list[SegmentContinuitySpanResponse] = Field(default_factory=list)
    rung_sequence: list[str] = Field(default_factory=list)
    rung_transition_count: int = 0
    missing_segment_indices: list[int] = Field(default_factory=list)
    has_gaps: bool = False
    total_playable_duration_sec: float = 0.0
    remux_required: bool = False


def _coded_error(exc: CodedValueError) -> HTTPException:
    raw = str(exc)
    detail = "Request failed" if mentions_host_path(raw) else raw
    status = 404 if exc.code in _NOT_FOUND_CODES else 409 if exc.code in _CONFLICT_CODES else 400
    return coded_http_error(status, detail, code=exc.code)


def _call(fn: Callable[[], _T]) -> _T:
    try:
        return fn()
    except CodedValueError as exc:
        raise _coded_error(exc) from exc


def _active_project_path(request: Request, path: str | None) -> Path | None:
    if path is not None:
        return resolve_project(path, request)
    served = getattr(request.app.state, "served_project", None)
    return resolve_project(str(served), request) if served is not None else None


class _ContinuityQuery:
    def __init__(
        self,
        take_id: str | None = Query(None),
        expected_segment_count: int | None = Query(None),
        gap_epsilon_sec: float = Query(_DEFAULT_GAP_EPSILON_SEC, allow_inf_nan=False),
        verify_disk: bool = Query(False),
    ) -> None:
        self.take_id = take_id
        self.expected_segment_count = expected_segment_count
        self.gap_epsilon_sec = gap_epsilon_sec
        self.verify_disk = verify_disk


@router.get(
    "/api/video/cameras/{camera_id}/segments/continuity",
    response_model=CameraContinuityAuditResponse,
)
def video_camera_segments_continuity_get(
    camera_id: str,
    request: Request,
    path: str | None = Query(None),
    query: _ContinuityQuery = Depends(),
) -> CameraContinuityAuditResponse:
    if not video_enabled():
        return CameraContinuityAuditResponse(visible=False)
    project_path = _active_project_path(request, path)
    if project_path is None:
        return CameraContinuityAuditResponse(visible=False)
    project = load_project(project_path)
    if not project.timeline.cameras:
        return CameraContinuityAuditResponse(visible=False)
    ws = ProjectWorkspace.open(project_path)
    result = _call(
        lambda: audit_camera_segment_continuity(
            ws,
            camera_id=camera_id,
            take_id=query.take_id,
            expected_segment_count=query.expected_segment_count,
            gap_epsilon_sec=query.gap_epsilon_sec,
            verify_disk=query.verify_disk,
        )
    )
    model = CameraContinuityAuditResponse.model_validate(result)
    return model.model_copy(update={"visible": True})
