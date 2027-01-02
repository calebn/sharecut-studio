"""Host-authenticated record session HTTP twins."""

from __future__ import annotations

import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from podcast_mcp.gui.response_schemas import RecordLandResultSummary
from podcast_mcp.gui.response_schemas_record import (
    RecordAssignTrackResponse,
    RecordDiscardTakeResponse,
    RecordIceServersResponse,
    RecordRecoveryLinkResponse,
    RecordRevokedRecoveryLinksResponse,
    RecordSessionsListResponse,
    RecordSnapshotResponse,
    RecordStateResponse,
    RecordTracksResponse,
    RecordUploadPartResponse,
    RecordUploadRevokedResponse,
    RecordUploadStatusResponse,
)
from podcast_mcp.gui.response_schemas_record_removed_send import (
    RecordRefuseRemovedAudioResponse,
)
from podcast_mcp.gui.routes.deps import (
    coded_exception_error,
    coded_http_error,
    resolve_project,
)
from podcast_mcp.gui.routes.record_upload_http import (
    RecordExclusionResponse,
    RecordUploadQuery,
    UploadKindParam,
    ingest_record_upload_request,
    status_arrival,
)
from podcast_mcp.gui.routes.record_video_upload import wake_video_landing
from podcast_mcp.models import record_artifacts_dir
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    RecordIceServersBundle,
    ShareService,
    record_ice_servers_for_host,
    share_public_origin,
)
from podcast_mcp.services.record import (
    HOST_PARTICIPANT_ID,
    UPLOAD_KIND_ROOM_TONE,
    LandBusyError,
    LandConflictMode,
    RecordAuthzError,
    RecordControlService,
    RecordExclusionRequest,
    RecordLandingError,
    RecordLandingService,
    RecordSessionService,
    RecordStateError,
    RecordTakeOpenError,
    RecordUploadError,
    RecordUploadService,
    RoomFullError,
    SessionLandResult,
    exclude_segment,
    list_record_sessions,
    parse_upload_kind,
    read_view,
    refuse_removed_audio,
    with_inbox,
    with_unsaved_takes,
)
from podcast_mcp.util.coded_error import CodedKeyError, CodedPermissionError, CodedValueError

router = APIRouter()


class RecordCommandBody(BaseModel):
    path: str
    command_type: str
    payload: dict[str, Any] = Field(default_factory=dict)


@router.get(
    "/api/record/state",
    response_model=RecordStateResponse,
    response_model_exclude_unset=True,
)
def get_record_state(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> dict[str, Any] | Response:
    project_path = resolve_project(path, request)
    ws = ProjectWorkspace.open(project_path)
    session_id = RecordSessionService.active_session_id(ws.project)
    if not session_id:
        return Response(status_code=204)
    return dict(
        with_unsaved_takes(
            ws.project, RecordSessionService(ws.project, session_id=session_id).snapshot()
        )
    )


@router.get(
    "/api/record/ice-servers",
    response_model=RecordIceServersResponse,
    response_model_exclude_unset=True,
)
def get_host_record_ice_servers(
    request: Request,
    response: Response,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> RecordIceServersBundle:
    ws = ProjectWorkspace.open(resolve_project(path, request))
    response.headers["Cache-Control"] = "no-store"
    try:
        return record_ice_servers_for_host(ws)
    except CodedKeyError as exc:
        raise coded_exception_error(404, exc, code="record_room_not_found") from exc


@router.get("/api/record/sessions", response_model=RecordSessionsListResponse)
def get_record_sessions(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> dict[str, Any]:
    ws = ProjectWorkspace.open(resolve_project(path, request))
    origin = share_public_origin(str(request.base_url))
    view = read_view(record_artifacts_dir(ws.project.workspace_dir), time.time_ns())
    sessions = list_record_sessions(ws.project, public_base_url=origin)
    return dict(with_inbox(sessions, view))


class RecordRefuseAudioBody(BaseModel):
    path: str
    participant_id: str


@router.post(
    "/api/record/sessions/{session_id}/refuse-removed-audio",
    response_model=RecordRefuseRemovedAudioResponse,
)
def post_record_session_refuse_removed_audio(
    session_id: str,
    body: RecordRefuseAudioBody,
    request: Request,
) -> dict[str, Any]:
    ws = ProjectWorkspace.open(resolve_project(body.path, request))
    try:
        return dict(refuse_removed_audio(ws.project, session_id, body.participant_id))
    except CodedKeyError as exc:
        raise coded_exception_error(404, exc, code="record_session_not_found") from exc
    except LandBusyError as exc:
        raise coded_exception_error(409, exc, code="record_land_refused") from exc
    except (CodedValueError, RecordUploadError) as exc:
        status = 409 if exc.code == "record_participant_not_removed" else 400
        raise coded_exception_error(status, exc, code="invalid_record_request") from exc


class RecordRecoveryLinkBody(BaseModel):
    path: str
    participant_id: str
    ttl_hours: int | None = None


class RecordSessionLandBody(BaseModel):
    path: str
    conflict_mode: LandConflictMode = "skip"
    participant_id: str | None = None
    take_index: int | None = None


@router.post(
    "/api/record/sessions/{session_id}/recovery-link",
    response_model=RecordRecoveryLinkResponse,
    response_model_exclude_unset=True,
)
def post_record_session_recovery_link(
    session_id: str,
    body: RecordRecoveryLinkBody,
    request: Request,
) -> dict[str, Any]:
    ws = ProjectWorkspace.open(resolve_project(body.path, request))
    origin = share_public_origin(str(request.base_url))
    try:
        link = ShareService(ws).create_record_recovery_link(
            session_id=session_id,
            participant_id=body.participant_id,
            ttl_hours=body.ttl_hours,
            public_base_url=origin,
        )
    except CodedPermissionError as exc:
        raise coded_exception_error(403, exc, code="record_recovery_forbidden") from exc
    except (CodedKeyError, KeyError) as exc:
        raise coded_exception_error(404, exc, code="record_session_not_found") from exc
    except (CodedValueError, ValueError) as exc:
        raise coded_exception_error(400, exc, code="invalid_record_request") from exc
    return {"recovery_link": dict(link)}


@router.delete(
    "/api/record/sessions/{session_id}/recovery-link/{participant_id}",
    response_model=RecordRevokedRecoveryLinksResponse,
)
def delete_record_session_recovery_link(
    session_id: str,
    participant_id: str,
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> dict[str, Any]:
    ws = ProjectWorkspace.open(resolve_project(path, request))
    try:
        out = ShareService(ws).revoke_record_recovery_link(
            session_id=session_id,
            participant_id=participant_id,
        )
    except (CodedValueError, ValueError) as exc:
        raise coded_exception_error(400, exc, code="invalid_record_request") from exc
    return dict(out)


@router.post("/api/record/sessions/{session_id}/land", response_model=SessionLandResult)
def post_record_session_land(
    session_id: str,
    body: RecordSessionLandBody,
    request: Request,
) -> dict[str, Any]:
    ws = ProjectWorkspace.open(resolve_project(body.path, request))
    try:
        out = RecordLandingService(ws, session_id=session_id).land_session(
            conflict_mode=body.conflict_mode,
            participant_id=body.participant_id,
            take_index=body.take_index,
        )
    except (FileNotFoundError, KeyError) as exc:
        raise coded_exception_error(404, exc, code="record_session_not_found") from exc
    except RecordTakeOpenError as exc:
        raise coded_http_error(409, str(exc), code=exc.code) from exc
    except (RecordLandingError, CodedValueError, ValueError) as exc:
        raise coded_exception_error(400, exc, code="record_landing_refused") from exc
    wake_video_landing(request)  # The camera of a take that was undone waits for its sound.
    return dict(out)


@router.post(
    "/api/record/command",
    response_model=RecordSnapshotResponse,
    response_model_exclude_unset=True,
)
def post_record_command(
    body: RecordCommandBody,
    request: Request,
) -> dict[str, Any]:
    project_path = resolve_project(body.path, request)
    ws = ProjectWorkspace.open(project_path)
    try:
        ctrl = RecordControlService(ws)
    except FileNotFoundError as exc:
        raise coded_http_error(404, "no active record room", code="record_room_not_found") from exc
    try:
        return dict(ctrl.submit_host(body.command_type, body.payload))
    except RecordAuthzError as exc:
        raise coded_exception_error(403, exc, code="record_command_not_allowed") from exc
    except (RecordStateError, RoomFullError, ValueError) as exc:
        raise coded_exception_error(400, exc, code="record_command_refused") from exc


def _host_upload(request: Request, path: str) -> tuple[RecordUploadService, str, ProjectWorkspace]:
    ws = ProjectWorkspace.open(resolve_project(path, request))
    session_id = RecordSessionService.active_session_id(ws.project)
    if not session_id:
        raise coded_http_error(404, "no active record room", code="record_room_not_found")
    return RecordUploadService(ws.project), session_id, ws


@router.get(
    "/api/record/upload",
    response_model=RecordUploadStatusResponse,
    response_model_exclude_unset=True,
)
def get_host_record_upload(
    request: Request,
    response: Response,
    arrival: Annotated[int, Depends(status_arrival)],
    path: str = Query(..., description="Path to episode.sharecut"),
) -> dict[str, Any]:
    uploader, session_id, ws = _host_upload(request, path)
    response.headers["Cache-Control"] = "no-store"
    stamp = RecordSessionService(ws.project, session_id=session_id).upload_clock_ns(arrival)
    status = dict(uploader.status(session_id=session_id))
    if stamp is not None:
        status["server_time_ns"] = stamp
    return status


@router.post(
    "/api/record/upload",
    response_model=RecordUploadPartResponse,
    response_model_exclude_unset=True,
)
async def post_host_record_upload(
    request: Request,
    path: Annotated[str, Query(description="Path to episode.sharecut")],
    upload: Annotated[RecordUploadQuery, Depends()],
) -> dict[str, Any] | JSONResponse:
    uploader, session_id, ws = _host_upload(request, path)
    try:
        return await ingest_record_upload_request(
            request,
            uploader,
            meta=upload.to_part_meta(
                session_id=session_id,
                participant_id=HOST_PARTICIPANT_ID,
                workspace=ws,
            ),
        )
    except RecordUploadError as exc:
        raise coded_exception_error(400, exc, code="record_upload_refused") from exc


@router.post("/api/record/upload/exclude", response_model=RecordExclusionResponse)
def post_host_record_exclusion(
    request: Request,
    body: RecordExclusionRequest,
    path: Annotated[str, Query(description="Path to episode.sharecut")],
) -> RecordExclusionResponse:
    _uploader, session_id, ws = _host_upload(request, path)
    try:
        exclude_segment(ws.project, session_id, HOST_PARTICIPANT_ID, body)
    except (RecordUploadError, CodedKeyError, CodedPermissionError) as exc:
        raise coded_exception_error(400, exc, code="record_upload_refused") from exc
    return RecordExclusionResponse(excluded=True)


@router.delete("/api/record/upload", response_model=RecordUploadRevokedResponse)
def delete_host_record_upload(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
    kind: UploadKindParam = None,
) -> dict[str, Any]:
    uploader, session_id, _ws = _host_upload(request, path)
    try:
        parsed = parse_upload_kind(kind)
    except RecordUploadError as exc:
        raise coded_exception_error(400, exc, code="record_upload_kind_invalid") from exc
    if parsed != UPLOAD_KIND_ROOM_TONE:
        raise coded_http_error(
            400, "only room_tone can be revoked", code="record_upload_kind_unrevocable"
        )
    try:
        uploader.revoke_room_tone(session_id, HOST_PARTICIPANT_ID)
    except RecordUploadError as exc:
        raise coded_exception_error(409, exc, code="record_upload_refused") from exc
    return {"revoked": True, "kind": UPLOAD_KIND_ROOM_TONE}


class RecordDiscardTakeBody(BaseModel):
    path: str
    take_index: int


@router.post(
    "/api/record/land",
    response_model=RecordLandResultSummary,
    response_model_exclude_unset=True,
)
def post_host_record_land(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> dict[str, Any]:
    ws = ProjectWorkspace.open(resolve_project(path, request))
    try:
        return dict(RecordControlService(ws).land())
    except FileNotFoundError as exc:
        raise coded_http_error(404, "no active record room", code="record_room_not_found") from exc
    except RecordTakeOpenError as exc:
        raise coded_http_error(409, str(exc), code=exc.code) from exc
    except (RecordLandingError, CodedValueError) as exc:
        raise coded_exception_error(400, exc, code="record_landing_refused") from exc


@router.post(
    "/api/record/discard-take",
    response_model=RecordDiscardTakeResponse,
    response_model_exclude_unset=True,
)
def post_host_record_discard_take(
    body: RecordDiscardTakeBody,
    request: Request,
) -> dict[str, Any]:
    ws = ProjectWorkspace.open(resolve_project(body.path, request))
    try:
        return dict(RecordControlService(ws).discard_take(body.take_index))
    except FileNotFoundError as exc:
        raise coded_http_error(404, "no active record room", code="record_room_not_found") from exc
    except RecordLandingError as exc:
        raise coded_exception_error(400, exc, code="record_discard_refused") from exc


class RecordAssignTrackBody(BaseModel):
    path: str
    participant_id: str
    track: str


@router.get("/api/record/tracks", response_model=RecordTracksResponse)
def get_host_record_tracks(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> dict[str, Any]:
    """Host only: which track each recorded person lands on (never sent to guests)."""
    ws = ProjectWorkspace.open(resolve_project(path, request))
    try:
        return dict(RecordControlService(ws).tracks())
    except FileNotFoundError as exc:
        raise coded_http_error(404, "no active record room", code="record_room_not_found") from exc


@router.post(
    "/api/record/assign-track",
    response_model=RecordAssignTrackResponse,
    response_model_exclude_unset=True,
)
def post_host_record_assign_track(
    body: RecordAssignTrackBody,
    request: Request,
) -> dict[str, Any]:
    ws = ProjectWorkspace.open(resolve_project(body.path, request))
    try:
        return dict(RecordControlService(ws).assign_track(body.participant_id, body.track))
    except FileNotFoundError as exc:
        raise coded_http_error(404, "no active record room", code="record_room_not_found") from exc
    except KeyError as exc:
        raise coded_exception_error(404, exc, code="unknown_track") from exc
    except ValueError as exc:
        raise coded_exception_error(409, exc, code="track_taken") from exc
