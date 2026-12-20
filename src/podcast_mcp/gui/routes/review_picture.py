"""Guest Review Picture asset resolution and descriptor-pinned streaming helpers."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fastapi import Request

from podcast_mcp.gui.audio import pinned_audio_response
from podcast_mcp.gui.pinned_file_response import PinnedFileResponse
from podcast_mcp.gui.routes.share_common import audio_slot
from podcast_mcp.services.collaboration import (
    CAP_VIEW,
    admitted_share_workspace,
    has_capability,
    open_resolved_share_workspace,
)
from podcast_mcp.services.media import (
    VideoProxyService,
    project_has_cameras,
    resolve_project_camera_source,
)
from podcast_mcp.util.coded_error import (
    CodedFileNotFoundError,
    CodedPermissionError,
    CodedValueError,
)

_PICTURE_ASSET_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, max-age=300",
    "Accept-Ranges": "bytes",
}
_CAMERA_NOT_FOUND_CODES = frozenset({"no_video", "camera_media_missing", "video_metadata_missing"})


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
    _resolved_row, ws = open_resolved_share_workspace(row)
    if not project_has_cameras(ws.project):
        raise CodedFileNotFoundError("Project has no cameras.", code="no_video")
    try:
        source = resolve_project_camera_source(ws.project, ws.path.parent, quick_fp)
    except CodedValueError as exc:
        if exc.code in _CAMERA_NOT_FOUND_CODES:
            raise CodedFileNotFoundError("Camera media unavailable.", code=exc.code) from exc
        raise
    try:
        asset = VideoProxyService(ws.path.parent).resolve_guest_review_picture_asset(
            source.quick_fp, asset_path
        )
    except CodedValueError as exc:
        if exc.code == "not_found":
            raise CodedFileNotFoundError("Picture asset not found.", code="not_found") from exc
        if exc.code == "forbidden":
            raise CodedPermissionError("Picture asset not available.", code="forbidden") from exc
        raise
    return asset.path, asset.media_type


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
        slot = None if request.method == "HEAD" else audio_slot(token)
        try:
            response = pinned_audio_response(
                asset_file,
                workspace=workspace,
                cache=False,
                on_release=slot,
                media_type=media_type,
                content_disposition_type="inline",
                headers=_PICTURE_ASSET_HEADERS,
            )
        except FileNotFoundError as exc:
            raise CodedFileNotFoundError("Picture asset not found.", code="not_found") from exc
        assert isinstance(response, PinnedFileResponse)
        return response
