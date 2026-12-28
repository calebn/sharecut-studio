"""What a guest sees of the video: the cached previews of a link, and one small frame of it."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Query, Request, Response

from podcast_mcp.gui.audio import pinned_audio_response
from podcast_mcp.gui.pinned_file_response import PinnedFileResponse
from podcast_mcp.gui.routes.deps import coded_http_error
from podcast_mcp.gui.routes.guest_errors import guest_boundary
from podcast_mcp.gui.routes.share_common import check_share_token
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    CAP_VIEW,
    GuestWords,
    ReviewService,
    admitted_share_workspace,
    guest_words,
    has_capability,
    open_resolved_share_workspace,
)
from podcast_mcp.services.media import (
    PictureOver,
    PicturePlan,
    VideoProxyService,
    draw_cue_picture,
    draw_layer_picture,
    draw_shown_frame,
    plan_review_picture,
    played_picture_asset,
    project_has_cameras,
    resolve_project_camera_source,
    shown_captions,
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
from podcast_mcp.util.video_gate import video_enabled

log = logging.getLogger(__name__)

router = APIRouter()

# Not for long: an edit can put another picture at the same moment.
SHOWN_FRAME_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, max-age=60",
}
#: The page asks for another address when the picture changes.
_OVER_HEADERS = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=300"}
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


def _guest_picture(row: Mapping[str, Any]) -> tuple[ProjectWorkspace, PicturePlan | None]:
    """The project of a link that may show picture, and its frozen plan (None: the live edit)."""
    if row.get("deliver_listen"):
        raise CodedPermissionError(
            "This link does not include picture.", code="deliver_listen_forbidden"
        )
    if not has_capability(row.get("capabilities"), CAP_VIEW):
        raise CodedPermissionError(
            "Share does not allow viewing.", code="share_capability_required"
        )
    resolved_row, ws = open_resolved_share_workspace(row)
    return ws, ReviewService(ws).stored_picture_plan(resolved_row)


def resolve_review_picture_target(
    row: Mapping[str, Any], quick_fp: str, asset_path: str
) -> tuple[Path, str]:
    """Validate guest review access and resolve a guest-safe proxy/still ``(path, media_type)``."""
    ws, plan = _guest_picture(row)
    live = plan is None
    plan = plan or plan_review_picture(ws.project)
    if quick_fp in plan.quick_fps():
        fp = quick_fp
    elif live:
        fp = _live_quick_fp(ws, quick_fp)
    else:
        raise CodedFileNotFoundError("Camera media unavailable.", code="camera_media_missing")
    try:
        asset = played_picture_asset(VideoProxyService(ws.path.parent), plan, fp, asset_path)
    except CodedValueError as exc:
        if exc.code == "not_found":
            raise CodedFileNotFoundError("Picture asset not found.", code="not_found") from exc
        if exc.code == "forbidden":
            raise CodedPermissionError("Picture asset not available.", code="forbidden") from exc
        raise
    return asset.path, asset.media_type


def _require_video() -> None:
    if not video_enabled():
        raise coded_http_error(403, "Video editing is disabled", code="video_disabled")


def _allow_picture(token: str) -> None:
    if host_rate_limit_enabled():
        left = get_host_limiters().review_picture.allow(token)
        if not left.allowed:
            raise rate_limited_error(left)


def _picture_slot(token: str) -> Callable[[], None] | None:
    """A place among the previews a link sends at once, to give back. A full link answers 429."""
    if not host_rate_limit_enabled():
        return None
    gate = get_host_limiters().review_picture_concurrent
    left = gate.try_enter(token)
    if not left.allowed:
        raise rate_limited_error(left)
    return lambda: gate.exit(token)


@contextmanager
def _drawing_slot(token: str, what: Literal["frame", "over"]) -> Iterator[None]:
    if not host_rate_limit_enabled():
        yield
        return
    limiters = get_host_limiters()
    rate, gate = {
        "frame": (limiters.review_frame, limiters.review_frame_concurrent),
        "over": (limiters.review_over, limiters.review_over_concurrent),
    }[what]
    left = rate.allow(token)
    if left.allowed:
        left = gate.try_enter(token)
    if not left.allowed:
        raise rate_limited_error(left)
    try:
        yield
    finally:
        gate.exit(token)


@router.head("/api/review/{token}/picture/{quick_fp}/{asset_path:path}", include_in_schema=False)
@router.get("/api/review/{token}/picture/{quick_fp}/{asset_path:path}")
def get_review_picture(
    token: str, quick_fp: str, asset_path: str, request: Request
) -> PinnedFileResponse:
    _require_video()
    row = check_share_token(token)
    _allow_picture(token)
    with guest_boundary(log, "review picture"):
        return serve_review_picture(token, row, quick_fp, asset_path, request=request)


@router.get(
    "/api/review/{token}/frame",
    response_class=Response,
    responses={200: {"content": {"image/jpeg": {}}}},
)
def get_review_frame(token: str, at_sec: float = Query(ge=0.0, allow_inf_nan=False)) -> Response:
    """A small picture of what this link shows at *at_sec*, for a comment there."""
    _require_video()
    row = check_share_token(token)
    with (
        guest_boundary(log, "review frame"),
        _drawing_slot(token, "frame"),
        admitted_share_workspace(token),
    ):
        ws, plan = _guest_picture(row)
        shown = plan or plan_review_picture(ws.project)
        previews = VideoProxyService(ws.path.parent)
        try:
            jpeg = draw_shown_frame(
                shown,
                ws.path.parent,
                at_sec,
                preview=lambda fp, key: played_picture_asset(previews, shown, fp, key).path,
            )
        except CodedValueError as exc:
            if exc.code == "not_found":
                raise CodedFileNotFoundError("There is no picture here.", code=exc.code) from exc
            raise
    return Response(jpeg, media_type="image/jpeg", headers=SHOWN_FRAME_HEADERS)


def _over_picture(
    token: str,
    row: Mapping[str, Any],
    draw: Callable[[ProjectWorkspace, PicturePlan, PictureOver], bytes],
) -> Response:
    """What *draw* makes of the link's picture. Why it can't is the host's to know, not a guest's."""
    with (
        guest_boundary(log, "review picture"),
        _drawing_slot(token, "over"),
        admitted_share_workspace(token),
    ):
        ws, stored = _guest_picture(row)
        plan = stored or plan_review_picture(ws.project)
        try:
            if plan.over is None:
                raise CodedValueError("Nothing lies over this show.", code="not_found")
            png = draw(ws, plan, plan.over)
        except CodedValueError as exc:
            log.info("Nothing to lay over the picture: %s", exc)
            raise CodedFileNotFoundError("There is no picture here.", code="not_found") from exc
    if host_rate_limit_enabled():
        get_host_limiters().review_picture_bytes.charge(token, len(png))
    return Response(png, media_type="image/png", headers=_OVER_HEADERS)


@router.get(
    "/api/review/{token}/over/{key}",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}}},
)
def get_review_over(
    token: str, key: str, at_sec: float = Query(0.0, ge=0.0, allow_inf_nan=False)
) -> Response:
    """B-roll at *at_sec* into it, a still or a name title that the link shows, as an export has it."""
    _require_video()
    row = check_share_token(token)
    return _over_picture(
        token,
        row,
        lambda ws, plan, over: draw_layer_picture(over, ws.path.parent, key, plan.shape, at_sec),
    )


@router.get(
    "/api/review/{token}/caption/{key}",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}}},
)
def get_review_caption(token: str, key: str) -> Response:
    """A caption that the link shows. A guest who may not read the words gets none."""
    _require_video()
    row = check_share_token(token)

    def draw(ws: ProjectWorkspace, plan: PicturePlan, over: PictureOver) -> bytes:
        if guest_words(row.get("capabilities")) is GuestWords.NONE:
            raise CodedValueError("This link has no captions.", code="not_found")
        return draw_cue_picture(over, shown_captions(ws, over, plan.shape), key, plan.shape)

    return _over_picture(token, row, draw)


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
        slot = _picture_slot(token) if sends else None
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
