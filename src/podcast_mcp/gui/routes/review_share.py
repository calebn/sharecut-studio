"""Public review share routes - token-scoped, no absolute project paths."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import secrets
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from anyio import CancelScope
from fastapi import APIRouter, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocketState

from podcast_mcp.feed.fields import guest_pinnable
from podcast_mcp.feed.model import FeedEdit, SetEdit
from podcast_mcp.feed.resolve import pin_row
from podcast_mcp.gui import response_schemas_review as rr
from podcast_mcp.gui.audio import pending_preview_headers, pinned_audio_response
from podcast_mcp.gui.middleware_host_binding import origin_is_loopback
from podcast_mcp.gui.routes.boundary import BoundaryContextInput
from podcast_mcp.gui.routes.deps import NO_STORE, coded_http_error
from podcast_mcp.gui.routes.document import RangeAudioInput
from podcast_mcp.gui.routes.feed_routes import served as served_feed
from podcast_mcp.gui.routes.guest_errors import guest_boundary, guest_http_error, guest_ws_error
from podcast_mcp.gui.routes.guest_ws_common import (
    GUEST_MALFORMED_LIMIT,
    GUEST_WS_REVOKED_REASON,
    GuestWsClose,
    GuestWsGuard,
    admit_guest_ws,
    guest_ws_reject,
    guest_ws_share_row,
)
from podcast_mcp.gui.routes.session import apply_ws_client_message
from podcast_mcp.gui.routes.share_common import (
    audio_slot as _audio_slot,
)
from podcast_mcp.gui.routes.share_common import (
    check_share_token,
    rate_limit_share,
    share_features_manifest,
)
from podcast_mcp.gui.routes.waveform import (
    OCTET_STREAM_RESPONSES,
    binary_response,
    no_store_error,
)
from podcast_mcp.gui.routes.ws_quiescence import (
    WS_CLOSE_BUSY,
    WS_CLOSE_BUSY_REASON,
    WS_CLOSE_RELOCATING,
    WS_CLOSE_RELOCATING_REASON,
    WsQuiesceParticipant,
)
from podcast_mcp.gui.schemas import DocumentCommandRequest
from podcast_mcp.services.app import (
    ProjectWorkspace,
    WorkspaceQuiescingError,
    assert_workspace_admitted,
)
from podcast_mcp.services.collaboration import (
    CAP_VIEW,
    SHARE_KIND_REVIEW,
    FeedGuestEditRequest,
    ShareActionDoneRequest,
    ShareCommentRequest,
    ShareFrozenState,
    ShareReplyRequest,
    admitted_share_workspace,
    episode_peaks,
    frozen_guest_document_state,
    frozen_guest_event,
    frozen_snapshot_for,
    guest_progress_hub,
    guest_words,
    has_capability,
    lookup_share,
    open_resolved_share_workspace,
    refuse_frozen_command,
    require_share_cap,
    require_share_edit,
    resolve_share_audio_redirect,
    review_peaks_target,
    sanitize_guest_document_event,
    sanitize_guest_session_event,
    sanitize_guest_session_snapshot,
    share_add_comment,
    share_add_reply,
    share_audio_path,
    share_audition_context_cached,
    share_audition_context_image,
    share_audition_context_image_cached,
    share_audition_context_info,
    share_author,
    share_daw_audio_path,
    share_daw_meta,
    share_daw_project_view,
    share_daw_waveform_snap,
    share_daw_waveform_status,
    share_daw_waveform_tiles,
    share_id_of,
    share_pending_preview_image,
    share_pending_preview_image_cached,
    share_pending_preview_span,
    share_pending_preview_wav,
    share_pending_preview_wav_cached,
    share_project_view,
    share_proxy_chunk_path,
    share_proxy_manifest,
    share_set_action_done,
    share_upload_media,
)
from podcast_mcp.services.document import (
    PENDING_PREVIEW_PAD_DEFAULT_SEC,
    PENDING_PREVIEW_PAD_MAX_SEC,
    PENDING_PREVIEW_PAD_MIN_SEC,
    SHOW_KEY,
    EditService,
    FeedService,
    PublishedFeedService,
    cross_process_lease,
)
from podcast_mcp.services.document_sync import (
    VIEW_PROJECTION_QUERY_DESCRIPTION,
    Actor,
    DocumentSyncService,
    ViewProjection,
    command_context_for_share,
    document_command_from_body,
    document_hub_key,
)
from podcast_mcp.services.media import gui_media_chunk_max_bytes, media_type_for_path
from podcast_mcp.services.remote_mcp import (
    get_host_limiters,
    host_rate_limit_enabled,
    ws_roster_request_allowed,
)
from podcast_mcp.services.session_sync import (
    GUEST_CLIENT_ID_PREFIX,
    ROSTER_REQUEST,
    SessionSyncService,
    SyncCommand,
    authorize_share_token,
    get_hub,
    guest_display_name,
    is_own_presence_echo,
)
from podcast_mcp.services.share_auth import access_required
from podcast_mcp.util.body_limits import BodyTooLarge, payload_too_large_response, read_body_capped
from podcast_mcp.util.coded_error import (
    CodedFileNotFoundError,
    CodedKeyError,
    CodedPermissionError,
    CodedValueError,
    GuardRefusal,
    guest_message_for_code,
)
from podcast_mcp.util.proxy_paths import is_relayed_request
from podcast_mcp.util.workspace_admission import WorkspaceRef, operation, project_ref
from podcast_mcp.util.ws_limits import GUEST_FRAME_MAX_BYTES

router = APIRouter()

log = logging.getLogger(__name__)

_GUEST_CLIENT_SUFFIX_RE = re.compile(r"[^A-Za-z0-9_-]")


def _check_token(token: str, *, kind: str = SHARE_KIND_REVIEW) -> Mapping[str, Any]:
    return check_share_token(token, kind=kind)


PEAKS_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"description": "The request was refused"},
    403: {"description": "The link does not allow playback"},
    404: {"description": "Unknown or expired link, or a version this link does not play"},
    429: {"description": "Rate limit or audio concurrency cap reached"},
    500: {"description": "Internal error"},
    503: {"description": "The project is busy"},
}


def _rate_limit(token: str, kind: str) -> None:
    rate_limit_share(token, kind)


def _is_direct_loopback(request: Request) -> bool:
    return not is_relayed_request(request.headers) and origin_is_loopback(str(request.base_url))


@contextlib.contextmanager
def _review_media_operation(token: str) -> Iterator[WorkspaceRef]:
    with (
        guest_boundary(log, "review media admission"),
        admitted_share_workspace(token) as workspace,
    ):
        _check_token(token)
        yield workspace


def _audio_file_response(
    token: str, path: Path, workspace: WorkspaceRef, **kwargs: Any
) -> Response:
    """Pin authorized media before returning; hold the slot until streaming ends."""
    cache_audio = kwargs.pop("cache_audio", False)
    slot = _audio_slot(token)
    try:
        return pinned_audio_response(
            path, workspace=workspace, cache=cache_audio, on_release=slot, **kwargs
        )
    except FileNotFoundError as exc:
        raise guest_http_error(
            CodedFileNotFoundError("not found", code="review_media_not_found"),
            logger=log,
            operation="review audio pin",
        ) from exc
    except Exception as exc:
        raise guest_http_error(exc, logger=log, operation="review audio pin") from exc


@router.get("/api/review/{token}/project", response_model=rr.ReviewProjectViewResponse)
def get_review_project(token: str) -> Mapping[str, Any]:
    _check_token(token)
    _rate_limit(token, "read")
    with guest_boundary(log, "review project"):
        return share_project_view(token)


@router.get("/api/review/{token}/features", response_model=rr.FeaturesManifestResponse)
def get_review_features(token: str, request: Request) -> dict[str, Any]:
    """Share-scoped feature manifest (relay-safe; guests cannot hit /api/features)."""
    _check_token(token)
    _rate_limit(token, "read")
    with guest_boundary(log, "review features"):
        return share_features_manifest(request)


@router.get("/api/review/{token}/audio")
def get_review_audio(token: str, request: Request) -> Response:
    with _review_media_operation(token) as workspace:
        with guest_boundary(log, "review request"):
            # The loopback GUI only permits same-origin or blob URLs for media.
            if not _is_direct_loopback(request):
                redirect = resolve_share_audio_redirect(token)
                if redirect:
                    return RedirectResponse(url=redirect, status_code=302)
            path = share_audio_path(token)
        return _audio_file_response(
            token,
            path,
            workspace,
            media_type=media_type_for_path(path),
            filename=path.name,
            content_disposition_type="inline",
            headers={"Accept-Ranges": "bytes", "Cache-Control": "no-cache"},
        )


@router.get(
    "/api/review/{token}/peaks",
    responses=PEAKS_RESPONSES,
    response_model=rr.ReviewPeaksResponse,
    response_description="512 loudness values 0..1, or [] when unavailable",
)
def get_review_peaks(
    token: str,
    response: Response,
    version_id: str | None = Query(
        None,
        max_length=128,
        description="The review version the client keys the peaks by; must be the one this link plays.",
    ),
) -> list[float]:
    """Frozen review mix loudness envelope (``play``): 512 values 0..1, ``[]`` when unavailable.

    Checked for ``play`` first, like ``/audio``, then rate limited and held in an audio
    slot while it decodes; the decode runs once per version and is cached on disk.
    """

    try:
        _check_token(token)
        project, vid = review_peaks_target(token, version_id)
    except (HTTPException, GuardRefusal) as exc:
        raise no_store_error(exc) from exc
    except Exception as exc:
        raise no_store_error(guest_http_error(exc, logger=log, operation="review peaks")) from exc
    try:
        _rate_limit(token, "audio")
        slot = _audio_slot(token)
    except (HTTPException, GuardRefusal) as exc:
        raise no_store_error(exc) from exc
    try:
        with operation(project_ref(project)):
            peaks = episode_peaks(project, vid)
    except Exception as exc:
        raise no_store_error(guest_http_error(exc, logger=log, operation="review peaks")) from exc
    finally:
        if slot is not None:
            slot()
    response.headers.update(NO_STORE)
    return peaks


@router.get(
    "/api/review/{token}/daw/project",
    response_model=rr.ProjectView | rr.ProjectProjectionPatchResponse,
    response_model_exclude_unset=True,
)
def get_daw_project(
    token: str,
    phase: ViewProjection | None = Query(None, description=VIEW_PROJECTION_QUERY_DESCRIPTION),
) -> Mapping[str, Any]:
    _check_token(token)
    _rate_limit(token, "read")
    with guest_boundary(log, "review request"):
        return share_daw_project_view(token, phase=None if phase is None else phase.value)


@router.get(
    "/api/review/{token}/daw/meta",
    response_model=rr.GuestProjectMetaResponse,
    response_model_exclude_unset=True,
)
def get_daw_meta(token: str) -> Mapping[str, Any]:
    _check_token(token)
    _rate_limit(token, "read")
    with guest_boundary(log, "review request"):
        return share_daw_meta(token)


@router.get("/api/review/{token}/daw/waveform/status", response_model=rr.WaveformStatusResult)
def get_daw_waveform_status(token: str, response: Response) -> rr.WaveformStatusResult:
    """Raw-media pyramid status (``view``); same shape as the host status route."""

    try:
        _check_token(token)
        _rate_limit(token, "read")
    except (HTTPException, GuardRefusal) as exc:
        raise no_store_error(exc) from exc
    try:
        result = share_daw_waveform_status(token)
    except Exception as exc:
        raise no_store_error(
            guest_http_error(exc, logger=log, operation="review waveform status")
        ) from exc
    response.headers.update(NO_STORE)
    return result


@router.get(
    "/api/review/{token}/daw/waveform/tiles/{key}",
    response_class=Response,
    responses=OCTET_STREAM_RESPONSES,
)
def get_daw_waveform_tiles(
    token: str,
    key: str,
    ref: str = Query(..., description="track:<id> or source:<id>"),
    level: int = Query(...),
    start: int = Query(..., description="First data tile"),
    count: int = Query(1, description="Data tiles (1..max_tiles_per_request)"),
) -> Response:
    """Immutable pyramid data tiles (``view``); audio rate class. No guest PCM route.

    The audio slot is taken before any disk work, so the concurrency cap bounds it.
    """

    try:
        _check_token(token)
        _rate_limit(token, "audio")
        slot = _audio_slot(token)
    except (HTTPException, GuardRefusal) as exc:
        raise no_store_error(exc) from exc
    try:
        body = share_daw_waveform_tiles(
            token, ref=ref, key=key, level=level, start=start, count=count
        )
    except Exception as exc:
        if slot is not None:
            slot()
        raise no_store_error(
            guest_http_error(exc, logger=log, operation="review waveform tiles")
        ) from exc
    except BaseException:
        if slot is not None:
            slot()
        raise
    return binary_response(body, background=BackgroundTask(slot) if slot is not None else None)


@router.get("/api/review/{token}/daw/waveform-snap", response_model=rr.WaveformSnapWindow)
def get_daw_waveform_snap(
    token: str,
    track_id: str = Query(...),
    start: float = Query(...),
    end: float = Query(...),
    timeline: bool = Query(False),
    focus: float | None = Query(None),
) -> rr.WaveformSnapWindow:
    _check_token(token)
    _rate_limit(token, "read")
    with guest_boundary(log, "review request"):
        return share_daw_waveform_snap(
            token,
            track_id=track_id,
            start=start,
            end=end,
            timeline=timeline,
            focus=focus,
        )


@router.get("/api/review/{token}/daw/audio")
def get_daw_audio(
    token: str,
    kind: str = Query("premix"),
    track_id: str | None = Query(None),
    rerender: bool = Query(False),
    v: str | None = Query(
        None,
        description="Published review version id for frozen premix or review audio.",
    ),
) -> Response:
    """Guest DAW audio - kind whitelist; ``rerender`` is always rejected."""
    with _review_media_operation(token) as workspace:
        if rerender:
            raise coded_http_error(
                403,
                guest_message_for_code("rerender_not_allowed"),
                code="rerender_not_allowed",
            )
        with guest_boundary(log, "review request"):
            path = share_daw_audio_path(token, kind=kind, track_id=track_id, requested_version_id=v)
        return _audio_file_response(
            token,
            path,
            workspace,
            media_type="audio/wav",
            filename=path.name,
            content_disposition_type="inline",
            cache_audio=True,
        )


@router.get("/api/review/{token}/daw/pending-preview")
def get_daw_pending_preview(
    token: str,
    edit_id: str = Query(...),
    mode: str = Query("suggested"),
    pad_sec: float = Query(
        PENDING_PREVIEW_PAD_DEFAULT_SEC,
        ge=PENDING_PREVIEW_PAD_MIN_SEC,
        le=PENDING_PREVIEW_PAD_MAX_SEC,
    ),
) -> Response:
    """Listen-first Current / Suggested / A/B WAV, ``pad_sec`` either side (``play`` + ``view``).

    The ``X-Preview-*`` headers say where the file sits, as on the host route.
    """
    with _review_media_operation(token) as workspace:
        with guest_boundary(log, "review preview cache"):
            cached = share_pending_preview_wav_cached(
                token, edit_id=edit_id, mode=mode, pad_sec=pad_sec
            )
        if cached is None:
            _rate_limit(token, "mutate")
        with guest_boundary(log, "review request"):
            path = share_pending_preview_wav(token, edit_id=edit_id, mode=mode, pad_sec=pad_sec)
            span = share_pending_preview_span(
                token, edit_id=edit_id, mode=mode, pad_sec=pad_sec, wav=path
            )
        return _audio_file_response(
            token,
            path,
            workspace,
            media_type="audio/wav",
            filename=path.name,
            content_disposition_type="inline",
            headers={
                "Accept-Ranges": "bytes",
                "Cache-Control": "no-cache",
                **pending_preview_headers(span),
            },
        )


@router.get("/api/review/{token}/daw/pending-preview-image")
def get_daw_pending_preview_image(
    token: str,
    edit_id: str = Query(...),
    mode: str = Query("suggested"),
    kind: str = Query("wave"),
    pad_sec: float = Query(
        PENDING_PREVIEW_PAD_DEFAULT_SEC,
        ge=PENDING_PREVIEW_PAD_MIN_SEC,
        le=PENDING_PREVIEW_PAD_MAX_SEC,
    ),
) -> Response:
    """Waveform or spectrogram of a listen-first extract (``play`` + ``view``)."""
    with _review_media_operation(token) as workspace:
        with guest_boundary(log, "review preview cache"):
            cached = share_pending_preview_image_cached(
                token, edit_id=edit_id, mode=mode, kind=kind, pad_sec=pad_sec
            )
        if cached is None:
            _rate_limit(token, "mutate")
        with guest_boundary(log, "review request"):
            path = share_pending_preview_image(
                token, edit_id=edit_id, mode=mode, kind=kind, pad_sec=pad_sec
            )
        return _audio_file_response(
            token,
            path,
            workspace,
            media_type="image/png",
            filename=path.name,
            content_disposition_type="inline",
            headers={"Cache-Control": "no-cache"},
        )


@router.get(
    "/api/review/{token}/daw/audition-context",
    response_model=rr.GuestAuditionContextResponse,
    response_model_exclude_unset=True,
)
def get_daw_audition_context(
    token: str,
    start: float = Query(..., description="Timeline start seconds"),
    end: float = Query(..., description="Timeline end seconds"),
    visual: bool = Query(True),
) -> Mapping[str, Any]:
    """Windowed hear context: captions + PNG URLs (``play`` + ``view``)."""
    with _review_media_operation(token):
        with guest_boundary(log, "review context cache"):
            cached = not visual or share_audition_context_cached(token, start=start, end=end)
        if not cached:
            _rate_limit(token, "mutate")
        with guest_boundary(log, "review request"):
            return share_audition_context_info(token, start=start, end=end, visual=visual)


@router.get("/api/review/{token}/daw/audition-context-image")
def get_daw_audition_context_image(
    token: str,
    start: float = Query(...),
    end: float = Query(...),
    track_id: str = Query(...),
    kind: str = Query("wave"),
) -> Response:
    """Waveform or spectrogram of a timeline window (``play`` + ``view``)."""
    with _review_media_operation(token) as workspace:
        with guest_boundary(log, "review preview cache"):
            cached = share_audition_context_image_cached(
                token, start=start, end=end, track_id=track_id, kind=kind
            )
        if cached is None:
            _rate_limit(token, "mutate")
        with guest_boundary(log, "review request"):
            path = share_audition_context_image(
                token, start=start, end=end, track_id=track_id, kind=kind
            )
        return _audio_file_response(
            token,
            path,
            workspace,
            media_type="image/png",
            filename=path.name,
            content_disposition_type="inline",
            headers={"Cache-Control": "no-cache"},
        )


@router.get(
    "/api/review/{token}/daw/proxy/manifest",
    response_model=rr.GuestProxyManifestResponse,
    response_model_exclude_unset=True,
)
def get_daw_proxy_manifest(token: str, request: Request) -> Mapping[str, Any]:
    with _review_media_operation(token):
        _rate_limit(token, "read")
        with guest_boundary(log, "review request"):
            return share_proxy_manifest(token, loopback_page=_is_direct_loopback(request))


@router.get("/api/review/{token}/daw/proxy/{track_id}/{proxy_hash}/{chunk_idx}")
def get_daw_proxy_chunk(token: str, track_id: str, proxy_hash: str, chunk_idx: int) -> Response:
    with _review_media_operation(token) as workspace:
        _rate_limit(token, "read")
        with guest_boundary(log, "review request"):
            path = share_proxy_chunk_path(token, track_id, chunk_idx, proxy_hash=proxy_hash)
        return _audio_file_response(
            token,
            path,
            workspace,
            media_type="audio/mpeg",
            filename=path.name,
            content_disposition_type="inline",
            headers={
                "Accept-Ranges": "bytes",
                # An HTTP cache would keep the audio after the link ends, and the page
                # cannot clear it. Replays come from Cache Storage, which the page can.
                "Cache-Control": "private, no-store",
            },
        )


@router.get(
    "/api/review/{token}/daw/document/state",
    response_model=rr.GuestDocumentStateResponse,
    response_model_exclude_unset=True,
)
def get_daw_document_state(
    token: str, phase: str = Query("shell", pattern="^(shell|detail|full)$")
) -> dict[str, Any]:
    _check_token(token)
    _rate_limit(token, "read")
    with guest_boundary(log, "review request"):
        row, ws = require_share_cap(token, CAP_VIEW)
        return sanitize_guest_document_event(
            frozen_guest_document_state(row, ws, DocumentSyncService(ws), phase),
            words=guest_words(row.get("capabilities")),
            viewer=share_author(row),
        )["snapshot"]


@router.get(
    "/api/review/{token}/feed",
    response_model=rr.FeedServedResponse,
    response_model_exclude_unset=True,
)
def get_review_feed(token: str) -> dict[str, Any]:
    """The podcast listing for a share that can view: the wire view and the item XML."""
    _check_token(token)
    _rate_limit(token, "read")
    with guest_boundary(log, "review request"):
        row, ws = require_share_cap(token, CAP_VIEW)
        frozen = frozen_snapshot_for(row, ws)
        service = (
            FeedService(ws)
            if frozen is None
            else PublishedFeedService(ws, frozen["view"].get("chapters") or [])
        )
        return served_feed(service, guest=True)


@router.post(
    "/api/review/{token}/feed/write",
    response_model=rr.FeedServedResponse,
    response_model_exclude_unset=True,
)
def write_feed_file_as_guest(token: str) -> dict[str, Any]:
    """An Editor share may write the feed file. Show settings and local files stay host-only."""
    _check_token(token)
    _rate_limit(token, "mutate")
    with guest_boundary(log, "review request"):
        _row, ws = require_share_edit(token)
        FeedService(ws).write()
        return served_feed(FeedService(ProjectWorkspace.open(ws.path)), guest=True)


def require_guest_show_edit(edit: FeedEdit) -> None:
    """Raise unless an Editor share may make ``edit``: a plain show value the registry lets a guest pin.

    Choosing the show and where files are hosted stay with the host, and so does artwork named
    by a file path on the host's machine. A key that is not a show setting, or is not edited by
    a pin, gets the coded refusal that says so; every set and unset passes this check.
    """
    key = edit.key
    if key == SHOW_KEY:
        raise CodedPermissionError(
            "That setting is changed by the host", code="share_capability_required"
        )
    spec = pin_row(key)
    if spec.scope != "show":
        raise CodedValueError(
            f"{key} is an episode setting; it is edited on the episode",
            code="feed_field_not_editable",
        )
    value = edit.value if isinstance(edit, SetEdit) else None
    if not guest_pinnable(key, "show", value):
        raise CodedPermissionError(
            "That setting is changed by the host", code="share_capability_required"
        )


@router.post(
    "/api/review/{token}/feed/edit",
    response_model=rr.FeedServedResponse,
    response_model_exclude_unset=True,
)
def edit_feed_show_as_guest(token: str, body: FeedGuestEditRequest) -> dict[str, Any]:
    """An Editor share may change the show's plain values. Episode values use the document route."""
    _check_token(token)
    _rate_limit(token, "mutate")
    with guest_boundary(log, "review request"):
        _row, ws = require_share_edit(token)
        require_guest_show_edit(body.edit)
        FeedService(ws).apply(body.edit, "guest")
        return served_feed(FeedService(ProjectWorkspace.open(ws.path)), guest=True)


@router.post("/api/review/{token}/daw/boundary/context", response_model=rr.BoundaryContext)
def post_daw_boundary_context(token: str, body: BoundaryContextInput) -> rr.BoundaryContext:
    """Resolve a guarded quick-edit revision for an edit-capable share."""
    _check_token(token)
    _rate_limit(token, "read")
    with guest_boundary(log, "review request"):
        _row, ws = require_share_edit(token)
        with ws.transaction():
            return EditService(ws).boundary_context(
                body.target, expected_geometry=body.expected_geometry
            )


@router.post(
    "/api/review/{token}/daw/document/command",
    response_model=rr.GuestDocumentCommandResponse,
    response_model_exclude_unset=True,
)
def post_daw_document_command(token: str, body: DocumentCommandRequest) -> Mapping[str, Any]:
    """Guest document commands - capability-gated Pass 1-2 / suggest set."""
    _check_token(token)
    _rate_limit(token, "mutate")
    with guest_boundary(log, "review request"):
        row, ws = require_share_cap(token, CAP_VIEW)
        cmd = document_command_from_body(body)
        cmd.role = "guest"  # Guests always use role=guest regardless of client-supplied role.
        caps = list(row.get("capabilities") or [])
        viewer = share_author(row)
        refuse_frozen_command(row, ws, cmd.type, caps)
        event = DocumentSyncService(ws).submit(
            cmd,
            actor=Actor.guest(cmd.client_id, capabilities=caps, author=viewer),
            audience="guest",
            range_policy="apply",
            structural_mode=body.structural_mode,
            trusted_context=command_context_for_share(caps),
        )
        return sanitize_guest_document_event(event, viewer=viewer)


@router.post("/api/review/{token}/daw/media/upload", response_model=rr.MediaUploadResponse)
async def post_daw_media_upload(
    token: str,
    request: Request,
    filename: str = Query(..., description="Original filename (extension required)"),
    upload_id: str | None = Query(None),
    chunk_index: int = Query(0, ge=0),
    total_chunks: int = Query(1, ge=1),
) -> Mapping[str, Any] | JSONResponse:
    """Editor links only: chunked upload into host ``raw/`` (then SetTrackMedia)."""
    _check_token(token)
    _rate_limit(token, "mutate")
    limit = gui_media_chunk_max_bytes()
    try:
        data = await read_body_capped(request, limit)
    except BodyTooLarge as exc:
        return payload_too_large_response(exc.limit)

    with guest_boundary(log, "review media upload"):
        return share_upload_media(
            token,
            filename=filename,
            data=data,
            upload_id=upload_id,
            chunk_index=chunk_index,
            total_chunks=total_chunks,
        )


@router.post("/api/review/{token}/comments", response_model=rr.CommentResponse)
def post_review_comment(token: str, req: ShareCommentRequest) -> dict[str, Any]:
    _check_token(token)
    _rate_limit(token, "mutate")
    with guest_boundary(log, "review request"):
        return {
            "comment": share_add_comment(
                token,
                body=req.body,
                author=req.author,
                timeline_start=req.timeline_start,
                timeline_end=req.timeline_end,
                timeline_spans=req.timeline_spans,
                edit_decision_id=req.edit_decision_id,
                track_ids=req.track_ids,
                comment_id=req.comment_id,
            )
        }


@router.post(
    "/api/review/{token}/comments/{comment_id}/replies",
    response_model=rr.CommentReplyResult,
)
def post_review_reply(token: str, comment_id: str, req: ShareReplyRequest) -> Mapping[str, Any]:
    _check_token(token)
    _rate_limit(token, "mutate")
    with guest_boundary(log, "review request"):
        return share_add_reply(
            token, comment_id, body=req.body, author=req.author, reply_id=req.reply_id
        )


@router.post(
    "/api/review/{token}/comments/{comment_id}/actions/{action_id}/done",
    response_model=rr.CommentActionItemResult,
)
def post_review_action_done(
    token: str,
    comment_id: str,
    action_id: str,
    req: ShareActionDoneRequest,
) -> Mapping[str, Any]:
    """HTTP twin for MCP ``guest_set_action_done`` (requires ``action`` cap)."""
    _check_token(token)
    _rate_limit(token, "mutate")
    with guest_boundary(log, "review request"):
        return share_set_action_done(token, comment_id, action_id, done=req.done, by=req.by)


def _guest_client_id(share_id: str, client_id: str | None) -> str:
    suffix = _GUEST_CLIENT_SUFFIX_RE.sub("", client_id or "")[:16]
    if not suffix:
        suffix = secrets.token_hex(4)
    return f"{GUEST_CLIENT_ID_PREFIX}{share_id}-{suffix}"


def guest_restricted_origin_allowed(origin: str | None) -> bool:
    """Allow loopback / missing Origin (tests, tunnel) or the public share origin."""
    from podcast_mcp.gui.middleware_host_binding import origin_is_loopback
    from podcast_mcp.services.collaboration import share_public_origin

    if origin_is_loopback(origin):
        return True
    parsed = urlparse(str(origin or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    allowed = share_public_origin().rstrip("/")
    candidate = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    return candidate.casefold() == allowed.casefold()


def _restricted_principal_ok(websocket: WebSocket, token: str) -> bool:
    from podcast_mcp.services.share_auth import resolve_principal_from_headers

    principal = resolve_principal_from_headers(
        websocket.headers,
        websocket.cookies,
        share_token=token,
    )
    return principal is not None and principal.acl_role is not None


def _review_ws_denial(
    websocket: WebSocket, token: str, row: Mapping[str, Any], *, admission: bool
) -> GuestWsClose | None:
    decision = authorize_share_token(token=token, expected_token=row.get("token"))
    if not decision.allowed:
        return GuestWsClose(4403, guest_message_for_code("share_token_mismatch"))
    if access_required(row):
        if not guest_restricted_origin_allowed(websocket.headers.get("origin")):
            return GuestWsClose(4403, guest_message_for_code("authz_denied"))
        if not _restricted_principal_ok(websocket, token):
            code = "authentication_required" if admission else "authz_denied"
            return GuestWsClose(4401 if admission else 4403, guest_message_for_code(code))
    if not has_capability(row.get("capabilities"), CAP_VIEW):
        return GuestWsClose(4403, guest_message_for_code("share_capability_required"))
    return None


def _resolve_review_ws(
    websocket: WebSocket, token: str, *, admission: bool
) -> tuple[Mapping[str, Any], ProjectWorkspace] | GuestWsClose:
    try:
        row = lookup_share(token, kind=SHARE_KIND_REVIEW)
        denial = _review_ws_denial(websocket, token, row, admission=admission)
        if denial is not None:
            return denial
        ws_raw = row.get("project_workspace")
        if ws_raw:
            assert_workspace_admitted(str(ws_raw))
        return open_resolved_share_workspace(row)
    except WorkspaceQuiescingError:
        if admission:
            raise
        return GuestWsClose(WS_CLOSE_RELOCATING, WS_CLOSE_RELOCATING_REASON)
    except CodedValueError as exc:
        if exc.code != "frozen_review_view_unavailable":
            raise
        failure = guest_ws_error(exc, logger=log, operation="review availability")
        return GuestWsClose(failure.close_code, failure.close_reason)
    except (KeyError, PermissionError, FileNotFoundError) as exc:
        if isinstance(exc, CodedKeyError) and exc.code == "review_version_not_found":
            return GuestWsClose(1013, guest_message_for_code(exc.code))
        if admission:
            raise
        return GuestWsClose(4403, GUEST_WS_REVOKED_REASON)


def _recheck_review_ws(websocket: WebSocket, token: str) -> bool | GuestWsClose:
    resolved = _resolve_review_ws(websocket, token, admission=False)
    return resolved if isinstance(resolved, GuestWsClose) else True


def _guest_session_frame(
    event: Mapping[str, Any], *, guest_client_id: str, frozen: bool = False
) -> Mapping[str, Any]:
    """Sanitize and tag one session-plane event (a hub event, or a direct ``RosterRequest``
    reply) for the guest wire: adds ``plane`` / the guest's assigned ``client_id``."""
    return sanitize_guest_session_event(
        {**event, "plane": "session", "client_id": guest_client_id},
        frozen=frozen,
    )


@dataclass
class GuestFrameResult:
    """One inbound guest frame's outcome: the next ``seq``, the malformed-frame count, an
    optional close reason, and an optional reply to send only to this connection."""

    seq: int
    malformed: int
    close_reason: str | None
    reply: Mapping[str, Any] | None = None


GUEST_PRESENCE_FRAME_TYPES = ("Presence", ROSTER_REQUEST)


def _handle_guest_presence_frame(
    text: str,
    *,
    session_svc: SessionSyncService,
    guest_client_id: str,
    label: str,
    seq: int,
    token: str,
    share_id: str,
    websocket: WebSocket,
    malformed: int,
    is_frozen: Callable[[], bool] | None = None,
) -> GuestFrameResult:
    """Parse one guest inbound frame (``Presence`` or ``RosterRequest``)."""
    if len(text) > GUEST_FRAME_MAX_BYTES:
        log.info("guest presence rejected size share=%s", share_id)
        return GuestFrameResult(seq, malformed + 1, None)
    try:
        msg = json.loads(text)
    except ValueError:
        log.info("guest presence rejected malformed share=%s", share_id)
        return GuestFrameResult(seq, malformed + 1, None)
    if not isinstance(msg, dict) or msg.get("type") not in GUEST_PRESENCE_FRAME_TYPES:
        log.info("guest presence rejected type share=%s", share_id)
        return GuestFrameResult(seq, malformed + 1, None)
    if host_rate_limit_enabled():
        lim = get_host_limiters()
        conn_key = f"{token}:{id(websocket)}"
        if not lim.guest_ws_presence.allow(conn_key).allowed:
            log.info("guest presence rejected rate share=%s", share_id)
            return GuestFrameResult(seq, malformed, None)
        if not lim.guest_ws_presence_token.allow(token).allowed:
            log.info("guest presence rejected token-rate share=%s", share_id)
            return GuestFrameResult(seq, malformed, None)
    if msg.get("type") == ROSTER_REQUEST:
        # Keyed by the assigned guest client id (stable across reconnects, like the host
        # socket's ``host:{client_id}``), so a reconnect does not reset the budget.
        if not ws_roster_request_allowed(f"guest:{guest_client_id}"):
            return GuestFrameResult(seq, malformed, None)
        reply = _guest_session_frame(
            session_svc.roster_event(),
            guest_client_id=guest_client_id,
            frozen=is_frozen() if is_frozen is not None else False,
        )
        return GuestFrameResult(seq, malformed, None, reply=reply)
    try:
        _, seq = apply_ws_client_message(
            session_svc,
            msg,
            client_id=guest_client_id,
            role="viewer",
            label=label,
            seq=seq,
        )
    except (ValueError, TypeError, KeyError):
        log.info("guest presence rejected validation share=%s", share_id)
        return GuestFrameResult(seq, malformed + 1, None)
    if malformed > GUEST_MALFORMED_LIMIT:
        return GuestFrameResult(seq, malformed, "too many malformed frames")
    return GuestFrameResult(seq, malformed, None)


async def _pump_guest_progress(
    share_id: str,
    guard: GuestWsGuard,
    q: asyncio.Queue[dict[str, Any]],
) -> None:
    try:
        while True:
            event = await q.get()
            await guard.send_json(event)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("guest progress pump failed share=%s", share_id)
        with contextlib.suppress(Exception):
            await guard.close(1011, "progress pump failed")
        raise


@router.websocket("/api/review/{token}/daw/ws")
async def daw_ws(
    websocket: WebSocket,
    token: str,
    client_id: str | None = Query(None),
    name: str | None = Query(None),
) -> None:
    """Guest ShareCut Studio dual-plane fanout (Presence inbound; share-token auth)."""
    try:
        if await guest_ws_share_row(websocket, token, kind=SHARE_KIND_REVIEW) is None:
            return
        resolved = await run_in_threadpool(_resolve_review_ws, websocket, token, admission=True)
        if isinstance(resolved, GuestWsClose):
            await guest_ws_reject(websocket, resolved.code, resolved.reason)
            return
        row, ws_proj = resolved
        share_id = share_id_of(row)
        viewer = share_author(row)
        conn = await admit_guest_ws(websocket, token, share_id=share_id, log_label="guest ws")
        if conn is None:
            return
    except Exception as exc:
        failure = guest_ws_error(exc, logger=log, operation="review admission")
        await guest_ws_reject(websocket, failure.close_code, failure.close_reason)
        return

    hub = get_hub()
    ws_path = ws_proj.project.workspace_path()
    session_key = str(ws_path)
    doc_key = document_hub_key(ws_proj.project)
    q_session = None
    q_doc = None
    q_progress = None
    progress_hub = guest_progress_hub()
    session_svc: SessionSyncService | None = None
    doc_svc: DocumentSyncService | None = None
    guest_client_id: str | None = None
    conn_gen: int | None = None
    guard: GuestWsGuard | None = None
    loop = asyncio.get_running_loop()
    participant = WsQuiesceParticipant(
        participant_id=f"review-ws:{share_id}:{id(websocket)}",
        loop=loop,
        threadpool_runner=lambda fn, *a, **kw: run_in_threadpool(fn, *a, **kw),
    )
    try:
        participant.register(ws_path)
    except WorkspaceQuiescingError:
        conn.release()
        await guest_ws_reject(websocket, WS_CLOSE_BUSY, WS_CLOSE_BUSY_REASON)
        return

    tasks_stopped = False

    async def _stop_tasks_once() -> None:
        nonlocal tasks_stopped
        if tasks_stopped:
            return
        try:
            await conn.stop_tasks()
        finally:
            tasks_stopped = True

    def _unsubscribe_queues() -> None:
        nonlocal q_session, q_doc, q_progress
        if q_session is not None:
            hub.unsubscribe(session_key, q_session)
            q_session = None
        if q_doc is not None:
            hub.unsubscribe(doc_key, q_doc)
            q_doc = None
        if q_progress is not None:
            progress_hub.unsubscribe(token, q_progress)
            q_progress = None

    try:
        guard = await conn.start(lambda: _recheck_review_ws(websocket, token))
        q_session = hub.subscribe(session_key, loop)
        q_doc = hub.subscribe(doc_key, loop)
        q_progress = progress_hub.subscribe(token, loop)
        # After subscribe, before the hello snapshots (#695): a foreign write in between
        # is in the snapshots or published by the watcher.
        frozen_state = ShareFrozenState(row, ws_proj)
        await participant.run_in_threadpool(frozen_snapshot_for, row, ws_proj)
        async with cross_process_lease(ws_proj):
            try:
                if not participant.is_draining and participant.is_admitting():
                    session_svc = await participant.run_in_threadpool(
                        SessionSyncService, ws_proj.project
                    )
                    doc_svc = await participant.run_in_threadpool(DocumentSyncService, ws_proj)
                    guest_client_id = _guest_client_id(share_id, client_id)
                    conn_gen = await participant.run_in_threadpool(
                        session_svc.claim_client, guest_client_id
                    )
                    label = guest_display_name(name)
                    await participant.run_in_threadpool(
                        session_svc.submit,
                        SyncCommand(
                            type="PresenceHeartbeat",
                            payload={
                                "label": label,
                                "playhead_sec": None,
                                "meta": {"display_name": label},
                            },
                            client_id=guest_client_id,
                            role="viewer",
                            client_seq=1,
                        ),
                    )
                    seq = 2
                    await guard.send_json(
                        {
                            "type": "Snapshot",
                            "plane": "session",
                            "client_id": guest_client_id,
                            "snapshot": sanitize_guest_session_snapshot(
                                await participant.run_in_threadpool(session_svc.snapshot),
                                frozen=await participant.run_in_threadpool(frozen_state.is_frozen),
                            ),
                        }
                    )
                    await guard.send_json(
                        sanitize_guest_document_event(
                            {
                                "type": "Snapshot",
                                "plane": "document",
                                **await participant.run_in_threadpool(
                                    frozen_guest_document_state, row, ws_proj, doc_svc, "shell"
                                ),
                            },
                            viewer=viewer,
                        )
                    )

                    async def _pump_session() -> None:
                        assert q_session is not None and guest_client_id is not None
                        assert guard is not None
                        try:
                            while True:
                                event = await q_session.get()
                                if is_own_presence_echo(event, guest_client_id):
                                    continue
                                frozen_now = await participant.run_in_threadpool(
                                    frozen_state.is_frozen
                                )
                                await guard.send_json(
                                    _guest_session_frame(
                                        event,
                                        guest_client_id=guest_client_id,
                                        frozen=frozen_now,
                                    )
                                )
                        except (asyncio.CancelledError, WorkspaceQuiescingError):
                            return
                        except Exception:
                            log.exception("guest session pump failed share=%s", share_id)
                            with contextlib.suppress(Exception):
                                await guard.close(1011, "presence pump failed")
                            raise

                    async def _pump_document() -> None:
                        assert q_doc is not None and guard is not None
                        try:
                            while True:
                                event = await q_doc.get()
                                frozen_now = await participant.run_in_threadpool(
                                    frozen_state.is_frozen
                                )
                                shown = frozen_guest_event(event) if frozen_now else event
                                await guard.send_json(
                                    sanitize_guest_document_event(shown, viewer=viewer)
                                )
                        except (asyncio.CancelledError, WorkspaceQuiescingError):
                            return
                        except Exception:
                            log.exception("guest document pump failed share=%s", share_id)
                            with contextlib.suppress(Exception):
                                await guard.close(1011, "document pump failed")
                            raise

                    conn.spawn(_pump_session())
                    conn.spawn(_pump_document())
                    conn.spawn(_pump_guest_progress(share_id, guard, q_progress))
                    while (
                        not guard.closed
                        and not participant.is_draining
                        and participant.is_admitting()
                    ):
                        try:
                            text = await participant.receive(websocket.receive_text)
                        except WebSocketDisconnect:
                            break
                        if (
                            text is None
                            or participant.is_draining
                            or not participant.is_admitting()
                        ):
                            break
                        if not await guard.share_ok_on_frame():
                            await guard.close_invalid(GUEST_WS_REVOKED_REASON)
                            break
                        result = await participant.run_in_threadpool(
                            _handle_guest_presence_frame,
                            text,
                            session_svc=session_svc,
                            guest_client_id=guest_client_id,
                            label=label,
                            seq=seq,
                            token=token,
                            share_id=share_id,
                            websocket=websocket,
                            malformed=guard.malformed,
                            is_frozen=frozen_state.is_frozen,
                        )
                        seq, guard.malformed = result.seq, result.malformed
                        if result.reply is not None:
                            # Sent directly, not via the hub queue: order vs hub frames is not
                            # guaranteed; clients drop a full Presence older than their roster
                            # version (presenceFrames.ts).
                            await guard.send_json(result.reply)
                        if guard.malformed > GUEST_MALFORMED_LIMIT:
                            await guard.close(4400, "too many malformed frames")
                            break
                        if result.close_reason:
                            await guard.close(4400, result.close_reason)
                            break
            except WorkspaceQuiescingError:
                pass
            finally:
                with CancelScope(shield=True):
                    try:
                        _unsubscribe_queues()
                        await participant.close_for_drain(guard)
                        await _stop_tasks_once()
                        await participant.wait_in_flight()
                    finally:
                        if (
                            session_svc is not None
                            and guest_client_id is not None
                            and conn_gen is not None
                            and participant.can_cleanup_presence()
                        ):
                            await run_in_threadpool(
                                session_svc.remove_client, guest_client_id, generation=conn_gen
                            )
    except (WebSocketDisconnect, WorkspaceQuiescingError):
        pass
    except Exception as exc:
        failure = guest_ws_error(exc, logger=log, operation="review socket")
        with contextlib.suppress(Exception):
            if websocket.application_state == WebSocketState.CONNECTING:
                await guest_ws_reject(websocket, failure.close_code, failure.close_reason)
            elif guard is not None:
                await guard.close(failure.close_code, failure.close_reason)
            else:
                await websocket.close(code=failure.close_code, reason=failure.close_reason)
    finally:
        with CancelScope(shield=True):
            try:
                _unsubscribe_queues()
                await participant.close_for_drain(guard)
                await _stop_tasks_once()
                await participant.wait_in_flight()
            finally:
                session_svc = None
                doc_svc = None
                conn.release()
                participant.mark_drained()


@router.post("/api/review/{token}/daw/range-audio")
def guest_range_audio(token: str, body: RangeAudioInput) -> Response:
    with _review_media_operation(token) as workspace:
        _rate_limit(token, "read")
        with guest_boundary(log, "review request"):
            from podcast_mcp.services.collaboration import share_selected_range_audio

            audio = share_selected_range_audio(token, body.target)
        return _audio_file_response(
            token,
            audio,
            workspace,
            media_type="audio/wav",
            filename="selected-range.wav",
            content_disposition_type="inline",
            cache_audio=False,
        )
