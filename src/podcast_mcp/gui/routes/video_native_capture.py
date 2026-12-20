"""Host-only HTTP adapter for native capture backend, thermal/idle policy, and iOS privacy audit (VID-15)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal, TypeVar

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr

from podcast_mcp.gui.routes.deps import coded_http_error, resolve_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    DEFAULT_PRESIGN_REFRESH_LEAD_SEC,
    DEFAULT_PRESIGN_TTL_SEC,
    IosPrivacyAuditSpec,
    NativeCaptureSessionRequest,
    audit_ios_privacy_manifest,
    evaluate_native_capture_session,
    inspect_native_capture_backend,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.redact import mentions_host_path
from podcast_mcp.util.video_gate import video_enabled

router = APIRouter()
_T = TypeVar("_T")

_NOT_FOUND_CODES = frozenset({"missing_media"})

HostFamilyLiteral = Literal["ios", "macos", "windows", "linux"]
NativeBackendLiteral = Literal["avfoundation_cmaf", "media_foundation_sink", "ffmpeg_v4l2"]
ThermalStateLiteral = Literal["nominal", "fair", "serious", "critical"]
CaptureRungLiteral = Literal["4k30", "1080p60", "1080p30", "720p30", "360p30", "audio-only"]
ThermalNoticeLiteral = Literal[
    "thermal_ok",
    "thermal_serious_stepped_down",
    "thermal_serious_floor",
    "thermal_critical_video_stopped_audio_kept",
]
BackgroundUploadActionLiteral = Literal[
    "upload_next_part",
    "refresh_presign_urls",
    "wait_for_network",
    "wait_for_unmetered_network",
    "complete_multipart",
]


class _FromAttr(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class _StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NativeCaptureBackendResponse(_FromAttr):
    visible: bool = False
    platform_name: str = ""
    host_family: HostFamilyLiteral | None = None
    backend: NativeBackendLiteral | None = None
    container_format: str = ""
    fragment_duration_sec: float = 0.0
    supports_background_urlsession: bool = False
    supports_idle_timer: bool = False
    requires_thermal_monitoring: bool = False
    required_privacy_keys: list[str] = Field(default_factory=list)


class NativeCaptureSessionEvaluateRequest(_StrictInput):
    participant_id: StrictStr = Field(..., min_length=1)
    current_rung: CaptureRungLiteral
    thermal_state: ThermalStateLiteral = "nominal"
    audio_active: StrictBool = True
    app_in_foreground: StrictBool = True
    is_capturing_video: StrictBool = True
    is_finalizing_flush: StrictBool = False
    remaining_part_numbers: list[StrictInt] = Field(default_factory=list)
    presigned_at_sec: StrictFloat | StrictInt = Field(default=0.0, allow_inf_nan=False)
    now_sec: StrictFloat | StrictInt = Field(default=0.0, allow_inf_nan=False)
    presign_ttl_sec: StrictInt = DEFAULT_PRESIGN_TTL_SEC
    refresh_lead_sec: StrictInt = DEFAULT_PRESIGN_REFRESH_LEAD_SEC
    network_available: StrictBool = True
    low_power_mode: StrictBool = False
    allows_cellular: StrictBool = True
    is_cellular: StrictBool = False


class ThermalPolicyDecisionResponse(_FromAttr):
    current_rung: CaptureRungLiteral
    target_rung: CaptureRungLiteral
    thermal_state: ThermalStateLiteral
    stop_video: bool
    keep_audio: bool
    flush_fragment_now: bool
    flush_durable_before_stop: bool
    notice_code: ThermalNoticeLiteral
    user_message: str


class IdleTimerDecisionResponse(_FromAttr):
    disable_idle_timer: bool
    reason: str


class BackgroundUploadStepResponse(_FromAttr):
    action: BackgroundUploadActionLiteral
    next_part_number: int | None = None
    remaining_parts: int
    presign_remaining_sec: float
    continue_while_suspended: bool
    reason: str


class NativeCaptureSessionDecisionResponse(_FromAttr):
    participant_id: str
    thermal: ThermalPolicyDecisionResponse
    idle_timer: IdleTimerDecisionResponse
    background_upload: BackgroundUploadStepResponse
    audio_protected: bool
    video_active: bool
    flush_required_now: bool
    disable_idle_timer: bool


class IosPrivacyAuditRequest(_StrictInput):
    info_plist_path: StrictStr | None = None
    privacy_manifest_path: StrictStr | None = None
    info_plist: dict[StrictStr, Any] | None = None
    privacy_manifest: dict[StrictStr, Any] | None = None
    required_info_keys: list[StrictStr] | None = None
    required_categories: list[StrictStr] | None = None


class IosPrivacyAuditResponse(_FromAttr):
    valid: bool
    info_plist_relpath: str | None = None
    privacy_manifest_relpath: str | None = None
    missing_keys: list[str]
    invalid_keys: list[str]
    missing_categories: list[str]
    invalid_categories: list[str]
    issues: list[str]


def _coded_error(exc: CodedValueError) -> HTTPException:
    raw = str(exc)
    detail = "Request failed" if mentions_host_path(raw) else raw
    status = 404 if exc.code in _NOT_FOUND_CODES else 400
    return coded_http_error(status, detail, code=exc.code)


def _call(fn: Callable[[], _T]) -> _T:
    try:
        return fn()
    except CodedValueError as exc:
        raise _coded_error(exc) from exc


def _require_video_and_pin(request: Request, path: str | None) -> None:
    if not video_enabled():
        raise coded_http_error(403, "Video editing is disabled", code="video_disabled")
    if path is not None:
        resolve_project(path, request)


def _active_project_path(request: Request, path: str | None) -> Any:
    if path is not None:
        return resolve_project(path, request)
    served = getattr(request.app.state, "served_project", None)
    return resolve_project(str(served), request) if served is not None else None


@router.get(
    "/api/video/native-capture/backend",
    response_model=NativeCaptureBackendResponse,
)
def video_native_capture_backend_get(
    request: Request,
    host_family: HostFamilyLiteral | None = Query(None),
    path: str | None = Query(None),
) -> NativeCaptureBackendResponse:
    if not video_enabled():
        return NativeCaptureBackendResponse(visible=False)
    if path is not None:
        resolve_project(path, request)
    res = _call(lambda: inspect_native_capture_backend(host_family))
    return NativeCaptureBackendResponse.model_validate(res).model_copy(update={"visible": True})


@router.post(
    "/api/video/native-capture/session/evaluate",
    response_model=NativeCaptureSessionDecisionResponse,
)
def video_native_capture_session_evaluate_post(
    body: NativeCaptureSessionEvaluateRequest,
    request: Request,
    path: str | None = Query(None),
) -> NativeCaptureSessionDecisionResponse:
    _require_video_and_pin(request, path)
    req = NativeCaptureSessionRequest(
        participant_id=body.participant_id,
        current_rung=body.current_rung,
        thermal_state=body.thermal_state,
        audio_active=bool(body.audio_active),
        app_in_foreground=bool(body.app_in_foreground),
        is_capturing_video=bool(body.is_capturing_video),
        is_finalizing_flush=bool(body.is_finalizing_flush),
        remaining_part_numbers=tuple(int(n) for n in body.remaining_part_numbers),
        presigned_at_sec=float(body.presigned_at_sec),
        now_sec=float(body.now_sec),
        presign_ttl_sec=int(body.presign_ttl_sec),
        refresh_lead_sec=int(body.refresh_lead_sec),
        network_available=bool(body.network_available),
        low_power_mode=bool(body.low_power_mode),
        allows_cellular=bool(body.allows_cellular),
        is_cellular=bool(body.is_cellular),
    )
    res = _call(lambda: evaluate_native_capture_session(req))
    return NativeCaptureSessionDecisionResponse.model_validate(res)


@router.post(
    "/api/video/native-capture/ios-privacy/audit",
    response_model=IosPrivacyAuditResponse,
)
def video_native_capture_ios_privacy_audit_post(
    body: IosPrivacyAuditRequest,
    request: Request,
    path: str | None = Query(None),
) -> IosPrivacyAuditResponse:
    if not video_enabled():
        raise coded_http_error(403, "Video editing is disabled", code="video_disabled")
    project_path = _active_project_path(request, path)
    if project_path is None:
        raise coded_http_error(400, "No active project is open.", code="no_active_project")
    ws = ProjectWorkspace.open(project_path)

    spec: IosPrivacyAuditSpec | None = None
    if body.required_info_keys is not None or body.required_categories is not None:
        base_spec = IosPrivacyAuditSpec()
        spec = IosPrivacyAuditSpec(
            required_info_keys=(
                tuple(body.required_info_keys)
                if body.required_info_keys is not None
                else base_spec.required_info_keys
            ),
            required_categories=(
                tuple(body.required_categories)
                if body.required_categories is not None
                else base_spec.required_categories
            ),
        )

    res = _call(
        lambda: audit_ios_privacy_manifest(
            ws,
            info_plist_path=body.info_plist_path,
            privacy_manifest_path=body.privacy_manifest_path,
            info_plist=body.info_plist,
            privacy_manifest=body.privacy_manifest,
            spec=spec,
        )
    )
    return IosPrivacyAuditResponse.model_validate(res)
