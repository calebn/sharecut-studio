"""Host-only HTTP adapter for Cisco OpenH264 opt-in status and lifecycle routes."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict

from podcast_mcp.gui.routes.deps import coded_http_error
from podcast_mcp.services.media import (
    OpenH264Service,
    OpenH264ServiceMutation,
    OpenH264ServiceStatus,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.video_gate import video_enabled

router = APIRouter()

_CONFLICT_CODES = frozenset(
    {
        "openh264_platform_ineligible",
        "openh264_invalid_transition",
        "openh264_manifest_unpinned",
        "openh264_platform_mismatch",
        "host_prefs_busy",
    }
)
_BAD_GATEWAY_CODES = frozenset(
    {"openh264_download_failed", "openh264_insecure_redirect", "openh264_too_many_redirects"}
)


class OpenH264EnableRequest(BaseModel):
    acknowledged_cisco_notice: bool = False


class OpenH264EligibilityPayload(BaseModel):
    target_os: str
    target_arch: str
    windows_edition: str | None = None
    eligible: bool
    recommended: bool
    reason: str
    attribution_text: str
    license_url: str
    artifact_version: str | None = None
    artifact_soname: str | None = None


class OpenH264StatePayload(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    status: str
    user_acknowledged_cisco_notice: bool
    installed_version: str | None = None
    installed_soname: str | None = None
    library_sha256: str | None = None
    last_error: str | None = None


class OpenH264ViewPayload(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    visible: bool
    eligible: bool
    toggle_checked: bool
    toggle_enabled: bool
    requires_consent_ack: bool
    attribution_text: str
    license_url: str
    status_badge: str
    detail_text: str
    can_uninstall: bool
    encoder_profile: str
    max_resolution: str


class OpenH264StatusResponse(BaseModel):
    eligibility: OpenH264EligibilityPayload
    state: OpenH264StatePayload
    view: OpenH264ViewPayload
    video_ever_used: bool
    video_gate_enabled: bool


class OpenH264MutationResponse(BaseModel):
    status: OpenH264StatusResponse
    action: str
    downloaded_bytes: int


def _service(request: Request) -> OpenH264Service:
    svc = getattr(request.app.state, "openh264_service", None)
    return svc if isinstance(svc, OpenH264Service) else OpenH264Service()


def _require_video_enabled() -> None:
    if not video_enabled():
        raise coded_http_error(403, "Video editing is disabled", code="video_disabled")


def _status_response(status: OpenH264ServiceStatus) -> OpenH264StatusResponse:
    elig, art = status.eligibility, status.eligibility.artifact
    return OpenH264StatusResponse(
        eligibility=OpenH264EligibilityPayload(
            target_os=elig.platform.target_os,
            target_arch=elig.platform.target_arch,
            windows_edition=elig.platform.effective_windows_edition,
            eligible=elig.eligible,
            recommended=elig.recommended,
            reason=elig.reason,
            attribution_text=elig.attribution_text,
            license_url=elig.license_url,
            artifact_version=art.version if art is not None else None,
            artifact_soname=art.library_soname if art is not None else None,
        ),
        state=OpenH264StatePayload.model_validate(status.state),
        view=OpenH264ViewPayload.model_validate(status.view),
        video_ever_used=status.video_ever_used,
        video_gate_enabled=status.video_gate_enabled,
    )


def _mutation_response(result: OpenH264ServiceMutation) -> OpenH264MutationResponse:
    return OpenH264MutationResponse(
        status=_status_response(result.status),
        action=result.action,
        downloaded_bytes=result.downloaded_bytes,
    )


def _http_status_for_code(code: str) -> int:
    if code in _CONFLICT_CODES:
        return 409
    if code == "openh264_install_failed":
        return 500
    return 502 if code in _BAD_GATEWAY_CODES else 400


def _run_mutation(action: Callable[[], OpenH264ServiceMutation]) -> OpenH264MutationResponse:
    _require_video_enabled()
    try:
        res = action()
    except CodedValueError as exc:
        raise coded_http_error(_http_status_for_code(exc.code), str(exc), code=exc.code) from exc
    return _mutation_response(res)


@router.get("/api/video/openh264/status", response_model=OpenH264StatusResponse)
def openh264_status(request: Request) -> OpenH264StatusResponse:
    return _status_response(_service(request).get_status(video_gate_enabled=video_enabled()))


@router.post("/api/video/openh264/enable", response_model=OpenH264MutationResponse)
def openh264_enable(body: OpenH264EnableRequest, request: Request) -> OpenH264MutationResponse:
    return _run_mutation(
        lambda: _service(request).enable(acknowledged_cisco_notice=body.acknowledged_cisco_notice)
    )


@router.post("/api/video/openh264/disable", response_model=OpenH264MutationResponse)
def openh264_disable(request: Request) -> OpenH264MutationResponse:
    return _run_mutation(_service(request).disable)


@router.post("/api/video/openh264/uninstall", response_model=OpenH264MutationResponse)
def openh264_uninstall(request: Request) -> OpenH264MutationResponse:
    return _run_mutation(_service(request).uninstall)
