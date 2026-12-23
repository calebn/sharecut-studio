"""Guest Review Picture asset resolution and descriptor-pinned streaming helpers."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fastapi import Request

from podcast_mcp.gui.audio import pinned_audio_response
from podcast_mcp.gui.pinned_file_response import PinnedFileResponse
from podcast_mcp.gui.routes.share_common import audio_slot
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    CAP_VIEW,
    ReviewService,
    admitted_share_workspace,
    has_capability,
    open_resolved_share_workspace,
)
from podcast_mcp.services.media import (
    VideoProxyService,
    project_has_cameras,
    resolve_project_camera_source,
)
from podcast_mcp.services.remote_mcp import get_host_limiters, host_rate_limit_enabled
from podcast_mcp.util.coded_error import (
    CodedFileNotFoundError,
    CodedPermissionError,
    CodedValueError,
)
from podcast_mcp.util.proxy_paths import relay_video_spent
from podcast_mcp.util.rate_limit import RateLimitDecision
from podcast_mcp.util.rate_limit_http import rate_limited_error

_PICTURE_ASSET_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, max-age=300",
    "Accept-Ranges": "bytes",
}
# A new month is the only thing that brings video back, so nothing should ask often.
_MONTH_SPENT_RETRY_SEC = 3600.0
_CAMERA_NOT_FOUND_CODES = frozenset({"no_video", "camera_media_missing", "video_metadata_missing"})


def _live_quick_fp(ws: ProjectWorkspace, quick_fp: str) -> str:
    """The cache key of a camera file the current edit has, or a coded 404."""
    if not project_has_cameras(ws.project):
        raise CodedFileNotFoundError("Project has no cameras.", code="no_video")
    try:
        return resolve_project_camera_source(ws.project, ws.path.parent, quick_fp).quick_fp
    except CodedValueError as exc:
        if exc.code in _CAMERA_NOT_FOUND_CODES:
            raise CodedFileNotFoundError("Camera media unavailable.", code=exc.code) from exc
        raise


def resolve_review_picture_target(
    row: Mapping[str, Any], quick_fp: str, asset_path: str
) -> tuple[Path, str]:
    """Validate guest review access and resolve a guest-safe proxy/still ``(path, media_type)``."""
    if row.get("deliver_listen"):
        raise CodedPermissionError(
            "This link does not include picture.", code="deliver_listen_forbidden"
        )
    if not has_capability(row.get("capabilities"), CAP_VIEW):
        raise CodedPermissionError(
            "Share does not allow viewing.", code="share_capability_required"
        )
    resolved_row, ws = open_resolved_share_workspace(row)
    plan = ReviewService(ws).stored_picture_plan(resolved_row)
    if plan is None:
        fp = _live_quick_fp(ws, quick_fp)
    elif quick_fp in plan.quick_fps():
        fp = quick_fp
    else:
        raise CodedFileNotFoundError("Camera media unavailable.", code="camera_media_missing")
    try:
        asset = VideoProxyService(ws.path.parent).resolve_guest_review_picture_asset(fp, asset_path)
    except CodedValueError as exc:
        if exc.code == "not_found":
            raise CodedFileNotFoundError("Picture asset not found.", code="not_found") from exc
        if exc.code == "forbidden":
            raise CodedPermissionError("Picture asset not available.", code="forbidden") from exc
        raise
    return asset.path, asset.media_type


def _video_allowance(token: str, request: Request) -> RateLimitDecision | None:
    """Whether the link may still send video, or None when host limits are off.

    The relay's month is shared by every link and is not a host limit, so it holds either way.
    """
    if relay_video_spent(request.headers):
        return RateLimitDecision(False, "relay_video_month", _MONTH_SPENT_RETRY_SEC)
    if not host_rate_limit_enabled():
        return None
    return get_host_limiters().review_picture_bytes.allow(token, 0)


def mark_spent_picture(token: str, view: Mapping[str, Any], request: Request) -> Mapping[str, Any]:
    """Tell a guest page that the link sent all the video it may for now: it shows stills."""
    picture = view.get("review_picture")
    left = _video_allowance(token, request) if picture is not None else None
    if picture is None or left is None or left.allowed:
        return view
    return {**view, "review_picture": {**picture, "egressExhausted": True}}


def serve_review_picture(
    token: str,
    row: Mapping[str, Any],
    quick_fp: str,
    asset_path: str,
    *,
    request: Request,
) -> PinnedFileResponse:
    """Pin an authorized guest Review Picture asset and return its ranged response."""
    with admitted_share_workspace(token) as workspace:
        asset_file, media_type = resolve_review_picture_target(row, quick_fp, asset_path)
        sends = request.method != "HEAD"
        left = (
            _video_allowance(token, request) if sends and media_type.startswith("video/") else None
        )
        if left is not None and not left.allowed:
            raise rate_limited_error(left)
        slot = audio_slot(token) if sends else None
        sent: list[PinnedFileResponse] = []

        def release() -> None:
            if slot is not None:
                slot()
            if left is not None:
                for done in sent:
                    get_host_limiters().review_picture_bytes.charge(token, done.bytes_read)

        try:
            response = pinned_audio_response(
                asset_file,
                workspace=workspace,
                cache=False,
                on_release=release,
                media_type=media_type,
                content_disposition_type="inline",
                headers=_PICTURE_ASSET_HEADERS,
            )
        except FileNotFoundError as exc:
            raise CodedFileNotFoundError("Picture asset not found.", code="not_found") from exc
        assert isinstance(response, PinnedFileResponse)
        sent.append(response)
        return response
