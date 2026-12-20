"""Host-only HTTP adapter for video segment landing, continuity, and reclaim routes (VID-14)."""

from __future__ import annotations

import re
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Literal, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr

from podcast_mcp.gui.routes.deps import coded_http_error, resolve_project
from podcast_mcp.models import load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    SegmentLedgerAnchor,
    SegmentReclaimRequest,
    VideoSegmentSpec,
    audit_camera_segment_continuity,
    evaluate_segment_reclaim,
    land_video_segment,
    select_segment_landing_transport,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.redact import mentions_host_path
from podcast_mcp.util.video_gate import video_enabled

router = APIRouter()
_T = TypeVar("_T")

_NOT_FOUND_CODES = frozenset({"missing_media", "camera_absent"})
_CONFLICT_CODES = frozenset({"no_video", "conflict", "sha256_mismatch"})
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_DEFAULT_GAP_EPSILON_SEC: float = 1e-3

SyncMethodLiteral = Literal["ledger", "timecode"]
TransportKindLiteral = Literal["bucket_multipart", "direct_datachannel", "hold_on_device"]
TransportNoticeLiteral = Literal[
    "bucket_ready",
    "direct_pair_verified",
    "relay_pair_refused",
    "direct_pair_unverified",
    "no_bucket_and_no_direct_pair",
]


class ReclaimBlockReason(StrEnum):
    MISSING_FILE_ACK = "missing_file_ack"
    NOT_HOST_LANDED = "not_host_landed"
    LAND_FAILED = "land_failed"
    SHA256_UNVERIFIED = "sha256_unverified"
    MISSING_LANDED_MEDIA_ID = "missing_landed_media_id"
    SYNC_ROW_MISSING = "sync_row_missing"
    ACTIVE_CAPTURE_SEGMENT = "active_capture_segment"


class _FromAttr(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class _StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SegmentLedgerAnchorPayload(_StrictInput):
    media_pts_sec: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)
    lead_sec: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)


class SegmentLandingTransportRequest(_StrictInput):
    bucket_configured: StrictBool
    local_candidate_type: StrictStr | None = None
    remote_candidate_type: StrictStr | None = None
    pair_succeeded: StrictBool = False
    pair_nominated: StrictBool = False
    relay_pair_detected: StrictBool = False


class LandVideoSegmentRequest(_StrictInput):
    take_id: StrictStr = Field(..., min_length=1)
    participant_id: StrictStr = Field(..., min_length=1)
    camera_id: StrictStr = Field(..., min_length=1)
    segment_index: StrictInt = Field(..., ge=0)
    rung_id: StrictStr = Field(..., min_length=1)
    width: StrictInt = Field(..., ge=1)
    height: StrictInt = Field(..., ge=1)
    fps: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)
    start_session_sec: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)
    duration_sec: StrictFloat | StrictInt = Field(..., allow_inf_nan=False)
    sha256: StrictStr = Field(..., min_length=1)
    segment_path: StrictStr = Field(..., min_length=1)
    quick_fp: StrictStr | None = None
    codec: StrictStr = "h264"
    lead_source_id: StrictStr | None = None
    ledger_anchors: list[SegmentLedgerAnchorPayload] = Field(default_factory=list)
    expected_bytes: StrictInt | None = None
    expected_segment_count: StrictInt | None = None


class SegmentReclaimCheckRequest(_StrictInput):
    take_id: StrictStr = Field(..., min_length=1)
    segment_index: StrictInt = Field(..., ge=0)
    file_ack_received: StrictBool = False
    is_active_capture: StrictBool = False
    already_reclaimed: StrictBool = False
    durable_bytes: StrictInt | None = None
    verify_disk_sha256: StrictBool = True


class SegmentTransportResponse(_FromAttr):
    transport: TransportKindLiteral
    allowed_to_send: bool
    hold_bytes_on_device: bool
    notice_code: TransportNoticeLiteral
    guest_message: str
    host_notice: str
    local_candidate_type: str | None = None
    remote_candidate_type: str | None = None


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


class LandVideoSegmentResponse(_FromAttr):
    media_id: str
    source_id: str
    camera_id: str
    take_id: str
    segment_index: int
    rung_id: str
    relpath: str
    sha256: str
    quick_fp: str
    durable_bytes: int
    deduplicated: bool
    sync_method: SyncMethodLiteral
    sync_confidence: float
    synced: bool
    missing_segment_indices: list[int]
    continuity: CameraContinuityAuditResponse


class SegmentReclaimEvaluationResponse(_FromAttr):
    take_id: str
    camera_id: str
    segment_index: int
    reclaimable: bool
    reclaimable_bytes: int
    blocking_reasons: list[ReclaimBlockReason]
    host_landed: bool
    sha256_verified: bool
    sync_row_recorded: bool
    landed_media_id: str | None = None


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


def _require_video_workspace(request: Request, path: str | None) -> ProjectWorkspace:
    if not video_enabled():
        raise coded_http_error(403, "Video editing is disabled", code="video_disabled")
    project_path = _active_project_path(request, path)
    if project_path is None:
        raise coded_http_error(400, "No active project is open.", code="no_active_project")
    project = load_project(project_path)
    if not project.timeline.cameras:
        raise _coded_error(CodedValueError("This project has no video.", code="no_video"))
    return ProjectWorkspace.open(project_path)


def _scrub_relpath(raw: str, workspace: Path) -> str:
    if not raw:
        return ""
    normalized = raw.replace("\\", "/")
    if normalized.startswith(("/", "~")) or _DRIVE_PREFIX_RE.match(normalized):
        if Path(raw).is_absolute():
            try:
                return Path(raw).resolve().relative_to(workspace.expanduser().resolve()).as_posix()
            except ValueError:
                pass
        return PurePosixPath(normalized).name
    posix = PurePosixPath(normalized)
    if ".." in posix.parts:
        return posix.name
    return posix.as_posix()


@router.post("/api/video/segments/transport", response_model=SegmentTransportResponse)
def video_segments_transport_post(
    body: SegmentLandingTransportRequest,
    request: Request,
    path: str | None = Query(None),
) -> SegmentTransportResponse:
    if not video_enabled():
        raise coded_http_error(403, "Video editing is disabled", code="video_disabled")
    if path is not None:
        resolve_project(path, request)
    result = _call(
        lambda: select_segment_landing_transport(
            bucket_configured=bool(body.bucket_configured),
            local_candidate_type=body.local_candidate_type,
            remote_candidate_type=body.remote_candidate_type,
            pair_succeeded=bool(body.pair_succeeded),
            pair_nominated=bool(body.pair_nominated),
            relay_pair_detected=bool(body.relay_pair_detected),
        )
    )
    return SegmentTransportResponse.model_validate(result)


@router.post("/api/video/segments/land", response_model=LandVideoSegmentResponse)
def video_segments_land_post(
    body: LandVideoSegmentRequest,
    request: Request,
    path: str | None = Query(None),
) -> LandVideoSegmentResponse:
    ws = _require_video_workspace(request, path)
    anchors = tuple(
        SegmentLedgerAnchor(media_pts_sec=float(a.media_pts_sec), lead_sec=float(a.lead_sec))
        for a in body.ledger_anchors
    )
    spec = VideoSegmentSpec(
        take_id=body.take_id,
        participant_id=body.participant_id,
        camera_id=body.camera_id,
        segment_index=int(body.segment_index),
        rung_id=body.rung_id,
        width=int(body.width),
        height=int(body.height),
        fps=float(body.fps),
        start_session_sec=float(body.start_session_sec),
        duration_sec=float(body.duration_sec),
        sha256=body.sha256,
        quick_fp=body.quick_fp,
        codec=body.codec,
        lead_source_id=body.lead_source_id,
        ledger_anchors=anchors,
        expected_bytes=int(body.expected_bytes) if body.expected_bytes is not None else None,
    )
    result = _call(
        lambda: land_video_segment(
            ws,
            segment=spec,
            segment_path=body.segment_path,
            expected_segment_count=(
                int(body.expected_segment_count)
                if body.expected_segment_count is not None
                else None
            ),
        )
    )
    model = LandVideoSegmentResponse.model_validate(result)
    cont = model.continuity.model_copy(update={"visible": True})
    return model.model_copy(
        update={"relpath": _scrub_relpath(model.relpath, ws.path.parent), "continuity": cont}
    )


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


@router.post(
    "/api/video/cameras/{camera_id}/segments/reclaim",
    response_model=SegmentReclaimEvaluationResponse,
)
def video_camera_segments_reclaim_post(
    camera_id: str,
    body: SegmentReclaimCheckRequest,
    request: Request,
    path: str | None = Query(None),
) -> SegmentReclaimEvaluationResponse:
    ws = _require_video_workspace(request, path)
    reclaim_req = SegmentReclaimRequest(
        file_ack_received=bool(body.file_ack_received),
        is_active_capture=bool(body.is_active_capture),
        already_reclaimed=bool(body.already_reclaimed),
        durable_bytes=int(body.durable_bytes) if body.durable_bytes is not None else None,
        verify_disk_sha256=bool(body.verify_disk_sha256),
    )
    result = _call(
        lambda: evaluate_segment_reclaim(
            ws,
            camera_id=camera_id,
            segment_index=int(body.segment_index),
            take_id=body.take_id,
            reclaim=reclaim_req,
        )
    )
    return SegmentReclaimEvaluationResponse.model_validate(result)
