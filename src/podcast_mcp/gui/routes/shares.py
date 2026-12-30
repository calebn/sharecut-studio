"""Host share list/create/revoke HTTP adapters over ShareService."""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from podcast_mcp.gui.response_schemas import (
    DelegatedSharingActivityResponse,
    DelegatedSharingApprovalResponse,
    DelegatedSharingApprovalsResponse,
    HostListenUndoResponse,
    HostListenUpdateResponse,
    HostRecordRoomResponse,
    HostShareResponse,
    HostSharesListResponse,
    NetworkViewerLaunchResponse,
    RecordInviteDeliveryResponse,
    ShareDeliveryResponse,
    ShareQrResponse,
)
from podcast_mcp.gui.routes.deps import (
    coded_exception_error,
    coded_http_error,
    resolve_project,
)
from podcast_mcp.gui.schemas import (
    DelegatedSharingApprovalCreateRequest,
    DelegatedSharingApprovalRevokeRequest,
    ListenUndoRequest,
    ListenUpdateRequest,
    NetworkViewerLaunchRequest,
    RecordInviteDeliverRequest,
    RecordInviteReplaceRequest,
    RecordRoomCreateRequest,
    RecordRoomRestoreRequest,
    RecordRoomRevokeRequest,
    RoomRestoreResponse,
    RoomRevokeResponse,
    ShareCreateRequest,
    ShareDeliverRequest,
    SharePauseRequest,
    ShareRestoreRequest,
    ShareRestoreResponse,
    ShareRevokeRequest,
    ShareRevokeResponse,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    DelegatedSharingAction,
    ListenConflictsError,
    MixUnavailableError,
    NotListenLinkError,
    RecordInviteDeliveryRequest,
    RecordRoomConflictError,
    RecordStaleLinksError,
    RestoreWindowClosedError,
    ReviewShareDeliveryRequest,
    ShareExpiredError,
    SharePauseNotLiveError,
    ShareService,
    deliver_record_invite,
    deliver_review_share,
    grant_delegated_sharing_approval,
    launch_viewer_for_sharing,
    list_delegated_sharing_activity,
    list_delegated_sharing_approvals,
    revoke_delegated_sharing_approval,
    share_public_origin,
    share_qr_for_host,
    validate_listen_create_options,
)
from podcast_mcp.services.document_sync import HeldForHost
from podcast_mcp.services.record import RecordLandingError, RecordStateError
from podcast_mcp.util.coded_error import (
    CodedError,
    CodedKeyError,
    CodedPermissionError,
    CodedValueError,
)

router = APIRouter()

RESTORABLE_REVOKE_SEC = 10.0


def _origin(request: Request) -> str:
    return share_public_origin(str(request.base_url))


def _delivery_origin(request: Request) -> str:
    """Resolve the origin for share delivery / QR: prefer a ready relay, else HTTPS request origin."""
    base = str(request.base_url).rstrip("/")
    if getattr(request.app.state, "listen_tls", False) and base.lower().startswith("https://"):
        from podcast_mcp.config.runtime import ready_relay_config

        if ready_relay_config() is None:
            return base
    return _origin(request)


def _restore_ms(restorable_until: str | None) -> int | None:
    if restorable_until is None:
        return None
    left = datetime.fromisoformat(restorable_until) - datetime.now(UTC)
    return max(0, int(left.total_seconds() * 1000))


def _restore_refusal(
    exc: RestoreWindowClosedError
    | ShareExpiredError
    | RecordRoomConflictError
    | ListenConflictsError,
) -> HTTPException:
    status = 409 if isinstance(exc, (RecordRoomConflictError, ListenConflictsError)) else 410
    return coded_http_error(status, str(exc), code=exc.code)


def _listen_error(exc: CodedError | CodedValueError | ValueError) -> HTTPException:
    code = getattr(exc, "code", None)
    if code in {
        "no_export",
        "stale_export",
        "export_running",
        "listen_conflicts",
        "not_listen_link",
        "frozen_review_view_unavailable",
        "share_pause_not_live",
        "share_pause_audio_unavailable",
        "paused_review_view_unavailable",
    }:
        return coded_http_error(409, str(exc), code=str(code))
    return coded_exception_error(400, exc, code=str(code or "share_create_invalid"))


@router.get(
    "/api/shares",
    response_model=HostSharesListResponse,
    response_model_exclude_unset=True,
)
def list_host_shares(
    path: str,
    request: Request,
    tracked: bool | None = None,
    older: bool | None = None,
) -> dict[str, Any]:
    project_path = resolve_project(path, request)
    ws = ProjectWorkspace.open(project_path)
    origin = _origin(request)
    service = ShareService(ws)
    shares = (
        service.list_presented(public_base_url=origin)
        if tracked is None and older is None
        else service.list_presented(public_base_url=origin, tracked=tracked, older=older)
    )
    return {
        "shares": shares,
        "public_origin": origin,
    }


def _export_running(request: Request, ws: ProjectWorkspace) -> bool | None:
    jobs = getattr(request.app.state, "jobs", None)
    return None if jobs is None else bool(jobs.export_running(ws))


@router.post(
    "/api/shares",
    response_model=HostShareResponse,
    response_model_exclude_unset=True,
)
def create_host_share(
    body: ShareCreateRequest,
    request: Request,
) -> dict[str, Any]:
    project_path = resolve_project(body.path, request)
    ws = ProjectWorkspace.open(project_path)
    origin = _origin(request)
    kwargs: dict[str, Any] = {
        "role": body.role,
        "with_mcp": body.with_mcp,
        "mcp_profile": body.mcp_profile,
        "review_version_id": body.review_version_id,
        "freeze": body.freeze,
        "public_base_url": origin,
        "prepare": True,
    }
    try:
        if body.listen:
            validate_listen_create_options(
                role=(body.role.value if "role" in body.model_fields_set else None),
                version_id=body.review_version_id,
                pin=body.freeze,
                with_mcp=body.with_mcp,
                mcp_profile=(body.mcp_profile or "full"),
            )
            kwargs["listen"] = True
            kwargs["export_running"] = _export_running(request, ws)
        share = ShareService(ws).create_for_host(**kwargs)
    except CodedPermissionError as exc:
        raise coded_exception_error(403, exc, code=exc.code or "actor_not_permitted") from exc
    except MixUnavailableError as exc:
        raise coded_http_error(409, str(exc), code=exc.code) from exc
    except (CodedValueError, CodedError) as exc:
        raise _listen_error(exc) from exc
    except ValueError as exc:
        raise coded_exception_error(400, exc, code="share_create_invalid") from exc
    except KeyError as exc:
        raise coded_exception_error(400, exc, code="share_create_target_unknown") from exc
    except FileNotFoundError as exc:
        raise coded_exception_error(400, exc, code="share_create_media_missing") from exc
    return {"share": share}


@router.post(
    "/api/shares/{share_token}/revoke",
    response_model=ShareRevokeResponse,
    response_model_exclude_none=True,
)
def revoke_host_share(
    share_token: str,
    body: ShareRevokeRequest,
    request: Request,
) -> ShareRevokeResponse:
    project_path = resolve_project(body.path, request)
    ws = ProjectWorkspace.open(project_path)
    try:
        out = ShareService(ws).revoke(
            share_token, restorable_for=RESTORABLE_REVOKE_SEC if body.restorable else None
        )
    except CodedPermissionError as exc:
        raise coded_exception_error(403, exc, code=exc.code or "actor_not_permitted") from exc
    except KeyError as exc:
        raise coded_exception_error(404, exc, code="share_not_found") from exc
    until = out.get("restorable_until")
    return ShareRevokeResponse(
        revoked=bool(out["revoked"]),
        token=str(out["token"]),
        restorable_until=until,
        restore_ms=_restore_ms(until),
    )


@router.post("/api/shares/{share_token}/restore", response_model=ShareRestoreResponse)
def restore_host_share(
    share_token: str,
    body: ShareRestoreRequest,
    request: Request,
) -> ShareRestoreResponse:
    project_path = resolve_project(body.path, request)
    ws = ProjectWorkspace.open(project_path)
    try:
        out = ShareService(ws).restore(share_token)
    except CodedPermissionError as exc:
        raise coded_exception_error(403, exc, code=exc.code or "actor_not_permitted") from exc
    except (RestoreWindowClosedError, ShareExpiredError, ListenConflictsError) as exc:
        raise _restore_refusal(exc) from exc
    except KeyError as exc:
        raise coded_exception_error(404, exc, code="share_not_found") from exc
    return ShareRestoreResponse(restored=out["restored"], token=out["token"])


@router.post(
    "/api/shares/{share_token}/pause",
    response_model=HostShareResponse,
    response_model_exclude_unset=True,
)
def set_host_share_paused(
    share_token: str,
    body: SharePauseRequest,
    request: Request,
) -> dict[str, Any]:
    """Pause or resume live updates for one unpinned review share link."""
    project_path = resolve_project(body.path, request)
    ws = ProjectWorkspace.open(project_path)
    origin = _origin(request)
    try:
        share = ShareService(ws).set_paused(share_token, paused=body.paused, public_base_url=origin)
    except CodedPermissionError as exc:
        raise coded_exception_error(403, exc, code=exc.code or "actor_not_permitted") from exc
    except KeyError as exc:
        raise coded_exception_error(404, exc, code="share_not_found") from exc
    except (SharePauseNotLiveError, CodedValueError, CodedError) as exc:
        raise _listen_error(exc) from exc
    return {"share": share}


@router.post(
    "/api/shares/{share_token}/listen-update",
    response_model=HostListenUpdateResponse,
    response_model_exclude_unset=True,
)
def update_host_listen_link(
    share_token: str,
    body: ListenUpdateRequest,
    request: Request,
) -> dict[str, Any]:
    project_path = resolve_project(body.path, request)
    ws = ProjectWorkspace.open(project_path)
    origin = _origin(request)
    try:
        out = ShareService(ws).update_listen_link(
            share_token,
            restorable_for=RESTORABLE_REVOKE_SEC if body.restorable else 0.0,
            public_base_url=origin,
            export_running=_export_running(request, ws),
        )
    except CodedPermissionError as exc:
        raise coded_exception_error(403, exc, code=exc.code or "actor_not_permitted") from exc
    except KeyError as exc:
        raise coded_exception_error(404, exc, code="share_not_found") from exc
    except (CodedValueError, CodedError) as exc:
        raise _listen_error(exc) from exc
    except ValueError as exc:
        raise coded_exception_error(400, exc, code="share_update_invalid") from exc
    until = out.get("restorable_until")
    return {**out, "restore_ms": _restore_ms(until)}


@router.post(
    "/api/shares/{share_token}/listen-undo",
    response_model=HostListenUndoResponse,
    response_model_exclude_unset=True,
)
def undo_host_listen_link(
    share_token: str,
    body: ListenUndoRequest,
    request: Request,
) -> dict[str, Any]:
    project_path = resolve_project(body.path, request)
    ws = ProjectWorkspace.open(project_path)
    origin = _origin(request)
    try:
        return ShareService(ws).undo_listen_link_update(share_token, public_base_url=origin)
    except CodedPermissionError as exc:
        raise coded_exception_error(403, exc, code=exc.code or "actor_not_permitted") from exc
    except RestoreWindowClosedError as exc:
        raise _restore_refusal(exc) from exc
    except KeyError as exc:
        raise coded_exception_error(404, exc, code="share_not_found") from exc
    except NotListenLinkError as exc:
        raise _listen_error(exc) from exc


@router.post(
    "/api/shares/record",
    response_model=HostRecordRoomResponse,
    response_model_exclude_unset=True,
)
def create_host_record_room(
    body: RecordRoomCreateRequest,
    request: Request,
) -> dict[str, Any]:
    project_path = resolve_project(body.path, request)
    ws = ProjectWorkspace.open(project_path)
    origin = _origin(request)
    try:
        room = ShareService(ws).create_record_room(
            public_base_url=origin,
            expires_at=body.expires_at,
            target=body.target,
            land_first=body.land_first,
            with_video=body.with_video,
        )
    except CodedPermissionError as exc:
        raise coded_exception_error(403, exc, code=exc.code or "forbidden") from exc
    except RecordStaleLinksError as exc:
        detail = {
            "error": exc.code,
            "message": str(exc),
            "room": exc.room,
            "stale_session_ids": exc.stale_session_ids,
            "unverified": exc.unverified,
        }
        raise coded_http_error(409, detail, code=exc.code) from exc
    except RecordStateError as exc:
        raise coded_exception_error(409, exc, code="record_room_unavailable") from exc
    except RecordLandingError as exc:
        raise coded_exception_error(400, exc, code="record_land_refused") from exc
    except ValueError as exc:
        code = exc.code if isinstance(exc, CodedValueError) else None
        raise coded_exception_error(400, exc, code=code or "record_room_request_invalid") from exc
    return {"room": room}


@router.post(
    "/api/shares/record/{source_token}/replace",
    response_model=HostShareResponse,
    response_model_exclude_unset=True,
)
def replace_host_record_invite(
    source_token: str,
    body: RecordInviteReplaceRequest,
    request: Request,
) -> dict[str, Any]:
    project_path = resolve_project(body.path, request)
    ws = ProjectWorkspace.open(project_path)
    try:
        share = ShareService(ws).replace_closed_record_invite(
            source_token,
            public_base_url=_origin(request),
        )
    except CodedPermissionError as exc:
        raise coded_exception_error(403, exc, code=exc.code or "forbidden") from exc
    except KeyError as exc:
        raise coded_exception_error(404, exc, code="share_not_found") from exc
    except RecordStateError as exc:
        raise coded_exception_error(409, exc, code="record_invite_replace_refused") from exc
    return {"share": share}


@router.post(
    "/api/shares/rooms/{session_id}/revoke",
    response_model=RoomRevokeResponse,
    response_model_exclude_none=True,
)
def revoke_host_record_room(
    session_id: str,
    body: RecordRoomRevokeRequest,
    request: Request,
) -> RoomRevokeResponse:
    project_path = resolve_project(body.path, request)
    ws = ProjectWorkspace.open(project_path)
    try:
        out = ShareService(ws).revoke_room(
            session_id, restorable_for=RESTORABLE_REVOKE_SEC if body.restorable else None
        )
    except CodedPermissionError as exc:
        raise coded_exception_error(403, exc, code=exc.code or "actor_not_permitted") from exc
    except KeyError as exc:
        raise coded_exception_error(404, exc, code="record_room_not_found") from exc
    until = out.get("restorable_until")
    return RoomRevokeResponse(
        session_id=str(out["session_id"]),
        revoked=[str(t) for t in out["revoked"]],
        restorable_until=until,
        restore_ms=_restore_ms(until),
        not_restorable=int(out.get("not_restorable") or 0),
    )


@router.post("/api/shares/rooms/{session_id}/restore", response_model=RoomRestoreResponse)
def restore_host_record_room(
    session_id: str,
    body: RecordRoomRestoreRequest,
    request: Request,
) -> RoomRestoreResponse:
    project_path = resolve_project(body.path, request)
    ws = ProjectWorkspace.open(project_path)
    try:
        out = ShareService(ws).restore_room(session_id)
    except CodedPermissionError as exc:
        raise coded_exception_error(403, exc, code=exc.code or "actor_not_permitted") from exc
    except (RestoreWindowClosedError, ShareExpiredError, RecordRoomConflictError) as exc:
        raise _restore_refusal(exc) from exc
    except KeyError as exc:
        raise coded_exception_error(404, exc, code="record_room_not_found") from exc
    return RoomRestoreResponse(session_id=out["session_id"], restored=list(out["restored"]))


@router.get(
    "/api/shares/approvals",
    response_model=DelegatedSharingApprovalsResponse,
    response_model_exclude_unset=True,
)
def list_host_sharing_approvals(
    path: str,
    request: Request,
    action: DelegatedSharingAction | None = None,
    include_inactive: bool = False,
) -> dict[str, Any]:
    project_path = resolve_project(path, request)
    try:
        approvals = list_delegated_sharing_approvals(
            project_path, action=action, include_inactive=include_inactive
        )
    except CodedPermissionError as exc:
        raise coded_exception_error(403, exc, code=exc.code or "actor_not_permitted") from exc
    except CodedValueError as exc:
        raise coded_exception_error(400, exc, code=exc.code) from exc
    return {"approvals": approvals}


@router.post(
    "/api/shares/approvals",
    response_model=DelegatedSharingApprovalResponse,
    response_model_exclude_unset=True,
)
def create_host_sharing_approval(
    body: DelegatedSharingApprovalCreateRequest,
    request: Request,
) -> dict[str, Any]:
    project_path = resolve_project(body.path, request)
    try:
        approval = grant_delegated_sharing_approval(
            project_path,
            action=body.action,
            scope_key=body.scope_key,
            actor_slug=body.actor_slug,
            expires_at=body.expires_at,
            surface="gui",
        )
    except CodedPermissionError as exc:
        raise coded_exception_error(403, exc, code=exc.code or "actor_not_permitted") from exc
    except CodedValueError as exc:
        raise coded_exception_error(400, exc, code=exc.code) from exc
    return {"approval": approval}


@router.post(
    "/api/shares/approvals/{grant_id}/revoke",
    response_model=DelegatedSharingApprovalResponse,
    response_model_exclude_unset=True,
)
def revoke_host_sharing_approval(
    grant_id: str,
    body: DelegatedSharingApprovalRevokeRequest,
    request: Request,
) -> dict[str, Any]:
    project_path = resolve_project(body.path, request)
    try:
        approval = revoke_delegated_sharing_approval(project_path, grant_id, surface="gui")
    except CodedPermissionError as exc:
        raise coded_exception_error(403, exc, code=exc.code or "actor_not_permitted") from exc
    except CodedKeyError as exc:
        raise coded_exception_error(
            404, exc, code=exc.code or "sharing_approval_not_found"
        ) from exc
    return {"approval": approval}


@router.get(
    "/api/shares/activity",
    response_model=DelegatedSharingActivityResponse,
    response_model_exclude_unset=True,
)
def list_host_sharing_activity(
    path: str,
    request: Request,
    limit: int = 100,
) -> dict[str, Any]:
    project_path = resolve_project(path, request)
    try:
        activity = list_delegated_sharing_activity(project_path, limit=limit)
    except CodedPermissionError as exc:
        raise coded_exception_error(403, exc, code=exc.code or "actor_not_permitted") from exc
    return {"activity": activity}


@router.post(
    "/api/shares/network-viewer",
    response_model=NetworkViewerLaunchResponse,
    response_model_exclude_none=True,
)
def launch_host_network_viewer(
    body: NetworkViewerLaunchRequest,
    request: Request,
) -> dict[str, Any] | JSONResponse:
    project_path = resolve_project(body.path, request)
    try:
        result = launch_viewer_for_sharing(
            project_path,
            host=body.host,
            port=body.port,
            open_browser=body.open_browser,
            tls=body.tls,
            surface="gui",
        )
    except HeldForHost as held:
        return JSONResponse(status_code=202, content=held.envelope)
    except CodedPermissionError as exc:
        raise coded_exception_error(403, exc, code=exc.code or "actor_not_permitted") from exc
    except CodedValueError as exc:
        raise coded_exception_error(400, exc, code=exc.code) from exc
    return asdict(result)


def _local_tls_cafile(request: Request) -> str | None:
    state = getattr(request.app, "state", None)
    if not getattr(state, "listen_tls", False):
        return None
    certfile = getattr(state, "listen_tls_certfile", None)
    return str(certfile) if certfile else None


@router.post(
    "/api/shares/deliver",
    response_model=ShareDeliveryResponse,
    response_model_exclude_none=True,
)
def deliver_host_share(
    body: ShareDeliverRequest,
    request: Request,
) -> dict[str, Any] | JSONResponse:
    project_path = resolve_project(body.path, request)
    ws = ProjectWorkspace.open(project_path)
    origin = body.public_base_url or _delivery_origin(request)
    try:
        out = deliver_review_share(
            ws,
            ReviewShareDeliveryRequest(
                role=body.role.value,
                public_base_url=None if body.lan_host else origin,
                lan_host=body.lan_host,
                lan_port=body.lan_port,
                tls=body.tls,
                with_mcp=body.with_mcp,
                mcp_profile=body.mcp_profile,
                review_version_id=body.review_version_id,
                pin=body.pin,
                existing_token=body.existing_token,
                surface="gui",
                verify_cafile=None if body.lan_host else _local_tls_cafile(request),
            ),
        )
    except HeldForHost as held:
        return JSONResponse(status_code=202, content=held.envelope)
    except CodedPermissionError as exc:
        raise coded_exception_error(403, exc, code=exc.code or "actor_not_permitted") from exc
    except CodedKeyError as exc:
        raise coded_exception_error(404, exc, code=exc.code or "share_not_found") from exc
    except MixUnavailableError as exc:
        raise coded_http_error(409, str(exc), code=exc.code) from exc
    except (CodedValueError, CodedError) as exc:
        raise _listen_error(exc) from exc
    return dict(out)


@router.post(
    "/api/shares/deliver-record",
    response_model=RecordInviteDeliveryResponse,
    response_model_exclude_none=True,
)
def deliver_host_record_invite(
    body: RecordInviteDeliverRequest,
    request: Request,
    response: Response,
) -> dict[str, Any] | JSONResponse:
    response.headers["Cache-Control"] = "no-store"
    project_path = resolve_project(body.path, request)
    ws = ProjectWorkspace.open(project_path)
    origin = body.public_base_url or _delivery_origin(request)
    try:
        out = deliver_record_invite(
            ws,
            RecordInviteDeliveryRequest(
                role=body.role,
                public_base_url=None if body.lan_host else origin,
                lan_host=body.lan_host,
                lan_port=body.lan_port,
                tls=body.tls,
                reuse_existing=body.reuse_existing,
                create_if_missing=body.create_if_missing,
                with_video=body.with_video,
                expires_at=body.expires_at,
                surface="gui",
                verify_cafile=None if body.lan_host else _local_tls_cafile(request),
            ),
        )
    except HeldForHost as held:
        return JSONResponse(
            status_code=202, content=held.envelope, headers={"Cache-Control": "no-store"}
        )
    except CodedPermissionError as exc:
        raise coded_exception_error(403, exc, code=exc.code or "actor_not_permitted") from exc
    except RecordStateError as exc:
        raise coded_exception_error(409, exc, code="record_room_unavailable") from exc
    except (CodedValueError, CodedError) as exc:
        raise coded_exception_error(400, exc, code=exc.code or "record_invite_invalid") from exc
    return dict(out)


@router.get(
    "/api/shares/{share_token}/qr",
    response_model=ShareQrResponse,
    response_model_exclude_none=True,
)
def get_host_share_qr(
    share_token: str,
    path: str,
    request: Request,
    response: Response,
    probe: bool = True,
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    project_path = resolve_project(path, request)
    ws = ProjectWorkspace.open(project_path)
    origin = _delivery_origin(request)
    try:
        out = share_qr_for_host(
            ws,
            share_token,
            public_base_url=origin,
            probe=probe,
            verify_cafile=_local_tls_cafile(request),
        )
    except CodedPermissionError as exc:
        raise coded_exception_error(403, exc, code=exc.code or "actor_not_permitted") from exc
    except CodedKeyError as exc:
        raise coded_exception_error(404, exc, code=exc.code or "share_not_found") from exc
    return dict(out)
