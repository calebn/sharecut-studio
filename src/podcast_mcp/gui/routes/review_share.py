"""Public review share routes - token-scoped, no absolute project paths."""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query, Request, WebSocket
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocketState as WebSocketState

from podcast_mcp.gui import response_schemas_review as rr
from podcast_mcp.gui.audio import pinned_audio_response
from podcast_mcp.gui.routes.boundary import BoundaryContextInput
from podcast_mcp.gui.routes.deps import AskedToPlay, PlayPress
from podcast_mcp.gui.routes.document import RangeAudioInput
from podcast_mcp.gui.routes.guest_errors import guest_boundary
from podcast_mcp.gui.routes.guest_ws_common import (
    GUEST_MALFORMED_LIMIT as GUEST_MALFORMED_LIMIT,
)
from podcast_mcp.gui.routes.guest_ws_common import (
    GUEST_WS_REVOKED_REASON as GUEST_WS_REVOKED_REASON,
)
from podcast_mcp.gui.routes.guest_ws_common import (
    GuestWsClose as GuestWsClose,
)
from podcast_mcp.gui.routes.guest_ws_common import (
    admit_guest_ws,
    guest_ws_reject,
    guest_ws_share_row,
)
from podcast_mcp.gui.routes.review_picture import mark_spent_picture
from podcast_mcp.gui.routes.review_share_media import (
    ReviewMediaDeps,
    edit_and_serve_guest_feed,
    handle_daw_media_upload,
    no_store_errors,
    pinned_review_audio_response,
    serve_daw_audio,
    serve_daw_audition_context,
    serve_daw_audition_context_image,
    serve_daw_document_state,
    serve_daw_pending_preview,
    serve_daw_pending_preview_image,
    serve_daw_proxy_chunk,
    serve_daw_proxy_manifest,
    serve_daw_waveform_snap,
    serve_daw_waveform_status,
    serve_daw_waveform_tiles,
    serve_guest_feed,
    serve_guest_range_audio,
    serve_review_audio,
    serve_review_peaks,
    submit_guest_document_command,
    write_and_serve_guest_feed,
)
from podcast_mcp.gui.routes.review_share_ws import (
    GUEST_PRESENCE_FRAME_TYPES as GUEST_PRESENCE_FRAME_TYPES,
)
from podcast_mcp.gui.routes.review_share_ws import (
    GuestFrameResult,
    ReviewSocketHooks,
    admit_review_socket,
    check_review_ws_denial,
    handle_guest_presence_frame,
    resolve_review_ws_target,
    run_review_ws,
    serve_guest_socket,
)
from podcast_mcp.gui.routes.review_share_ws import (
    _guest_client_id as _guest_client_id,
)
from podcast_mcp.gui.routes.review_share_ws import (
    _guest_session_frame as _guest_session_frame,
)
from podcast_mcp.gui.routes.review_share_ws import (
    _pump_guest_progress as _pump_guest_progress,
)
from podcast_mcp.gui.routes.review_share_ws import (
    _restricted_principal_ok as _restricted_principal_ok,
)
from podcast_mcp.gui.routes.review_share_ws import (
    guest_restricted_origin_allowed as guest_restricted_origin_allowed,
)
from podcast_mcp.gui.routes.review_ws_guest import GuestAdmission
from podcast_mcp.gui.routes.share_common import audio_slot as _audio_slot
from podcast_mcp.gui.routes.share_common import (
    check_share_token,
    rate_limit_share,
    require_guest_show_edit,
    share_features_manifest,
)
from podcast_mcp.gui.routes.waveform import OCTET_STREAM_RESPONSES, PEAKS_RESPONSES
from podcast_mcp.gui.routes.ws_quiescence import WsQuiesceParticipant
from podcast_mcp.gui.schemas import DocumentCommandRequest
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    CAP_VIEW,
    SHARE_KIND_REVIEW,
    FeedGuestEditRequest,
    ShareActionDoneRequest,
    ShareCommentRequest,
    ShareReplyRequest,
    admitted_share_workspace,
    guest_progress_hub,
    open_resolved_share_workspace,
    require_share_cap,
    require_share_edit,
    resolve_share_audio_redirect,
    review_peaks_target,
    share_add_comment,
    share_add_reply,
    share_audio_path,
    share_audition_context_cached,
    share_audition_context_image,
    share_audition_context_image_cached,
    share_audition_context_info,
    share_cancel_staged_media,
    share_daw_audio_path,
    share_daw_meta,
    share_daw_project_view,
    share_daw_waveform_snap,
    share_daw_waveform_status,
    share_daw_waveform_tiles,
    share_pending_preview_image,
    share_pending_preview_image_cached,
    share_pending_preview_wav,
    share_pending_preview_wav_cached,
    share_project_view,
    share_proxy_chunk_path,
    share_proxy_chunk_url,
    share_proxy_manifest,
    share_set_action_done,
    share_upload_media,
    snapshot_for_share,
)
from podcast_mcp.services.document import (
    PENDING_PREVIEW_PAD_DEFAULT_SEC,
    PENDING_PREVIEW_PAD_MAX_SEC,
    PENDING_PREVIEW_PAD_MIN_SEC,
    EditService,
    FeedService,
    cross_process_lease,
)
from podcast_mcp.services.document_sync import (
    VIEW_PROJECTION_QUERY_DESCRIPTION,
    DocumentSyncService,
    ViewProjection,
)
from podcast_mcp.services.remote_mcp import get_host_limiters, host_rate_limit_enabled
from podcast_mcp.services.session_sync import (
    GuestSeat,
    SessionSyncService,
    authorize_share_token,
    get_hub,
)
from podcast_mcp.services.share_auth import access_required
from podcast_mcp.util.workspace_admission import WorkspaceRef, operation

router = APIRouter()

log = logging.getLogger(__name__)


def _check_token(token: str, *, kind: str = SHARE_KIND_REVIEW) -> Mapping[str, Any]:
    return check_share_token(token, kind=kind)


def _rate_limit(token: str, kind: str) -> None:
    rate_limit_share(token, kind)


@contextlib.contextmanager
def _review_media_operation(token: str) -> Iterator[WorkspaceRef]:
    with guest_boundary(log, "review media admission"), admitted_share_workspace(token) as ws:
        _check_token(token)
        yield ws


def _audio_file_response(
    token: str, path: Path, workspace: WorkspaceRef, **kwargs: Any
) -> Response:
    """Pin authorized media before returning; hold the slot until streaming ends."""
    cache_audio = bool(kwargs.pop("cache_audio", False))
    return pinned_review_audio_response(
        path,
        workspace,
        slot=_audio_slot(token),
        media_type=kwargs.get("media_type"),
        filename=kwargs.get("filename"),
        content_disposition_type=kwargs.get("content_disposition_type", "inline"),
        cache_audio=cache_audio,
        headers=kwargs.get("headers"),
        pinned_fn=pinned_audio_response,
    )


def _media_deps() -> ReviewMediaDeps:
    return ReviewMediaDeps(
        rate_limit_fn=_rate_limit,
        audio_slot_fn=_audio_slot,
        audio_response_fn=_audio_file_response,
        audio_path_fn=share_audio_path,
        redirect_fn=resolve_share_audio_redirect,
        peaks_target_fn=review_peaks_target,
        operation_fn=operation,
        waveform_status_fn=share_daw_waveform_status,
        tiles_fn=share_daw_waveform_tiles,
        waveform_snap_fn=share_daw_waveform_snap,
        daw_audio_path_fn=share_daw_audio_path,
        audition_cached_fn=share_audition_context_cached,
        audition_info_fn=share_audition_context_info,
        manifest_fn=share_proxy_manifest,
        proxy_chunk_path_fn=share_proxy_chunk_path,
        proxy_chunk_url_fn=share_proxy_chunk_url,
        document_sync_cls=DocumentSyncService,
        feed_service_cls=FeedService,
        upload_media_fn=share_upload_media,
        pending_wav_pair=(share_pending_preview_wav_cached, share_pending_preview_wav),
        pending_img_pair=(share_pending_preview_image_cached, share_pending_preview_image),
        context_img_pair=(share_audition_context_image_cached, share_audition_context_image),
    )


@router.get("/api/review/{token}/project", response_model=rr.ReviewProjectViewResponse)
def get_review_project(token: str, request: Request) -> Mapping[str, Any]:
    _check_token(token)
    _rate_limit(token, "read")
    with guest_boundary(log, "review project"):
        return mark_spent_picture(token, share_project_view(token), request)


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
        return serve_review_audio(token, request, workspace, deps=_media_deps())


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
    with no_store_errors():
        _check_token(token)
    return serve_review_peaks(token, response, version_id=version_id, deps=_media_deps())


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
    with no_store_errors():
        _check_token(token)
    return serve_daw_waveform_status(token, response, deps=_media_deps())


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
    with no_store_errors():
        _check_token(token)
    return serve_daw_waveform_tiles(
        token, key, ref=ref, level=level, start=start, count=count, deps=_media_deps()
    )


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
    return serve_daw_waveform_snap(
        token,
        track_id=track_id,
        start=start,
        end=end,
        timeline=timeline,
        focus=focus,
        deps=_media_deps(),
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
        return serve_daw_audio(
            token,
            workspace,
            kind=kind,
            track_id=track_id,
            rerender=rerender,
            version_id=v,
            deps=_media_deps(),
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
        return serve_daw_pending_preview(
            token, workspace, edit_id=edit_id, mode=mode, pad_sec=pad_sec, deps=_media_deps()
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
        return serve_daw_pending_preview_image(
            token,
            workspace,
            edit_id=edit_id,
            mode=mode,
            kind=kind,
            pad_sec=pad_sec,
            deps=_media_deps(),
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
        return serve_daw_audition_context(
            token, start=start, end=end, visual=visual, deps=_media_deps()
        )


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
        return serve_daw_audition_context_image(
            token, workspace, start=start, end=end, track_id=track_id, kind=kind, deps=_media_deps()
        )


@router.get(
    "/api/review/{token}/daw/proxy/manifest",
    response_model=rr.GuestProxyManifestResponse,
    response_model_exclude_unset=True,
)
def get_daw_proxy_manifest(
    token: str, request: Request, restore: AskedToPlay = False, play: PlayPress = None
) -> Mapping[str, Any]:
    with _review_media_operation(token):
        return serve_daw_proxy_manifest(
            token, request, restore=restore, play=play, deps=_media_deps()
        )


@router.get("/api/review/{token}/daw/proxy/{track_id}/{proxy_hash}/{chunk_idx}")
def get_daw_proxy_chunk(
    token: str, track_id: str, proxy_hash: str, chunk_idx: int, request: Request
) -> Response:
    with _review_media_operation(token) as workspace:
        return serve_daw_proxy_chunk(
            token,
            request,
            workspace,
            track_id=track_id,
            proxy_hash=proxy_hash,
            chunk_idx=chunk_idx,
            deps=_media_deps(),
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
        row, ws = require_share_cap(token, CAP_VIEW, to_read=True)
        return serve_daw_document_state(row, ws, phase, deps=_media_deps())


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
        row, ws = require_share_cap(token, CAP_VIEW, to_read=True)
        return serve_guest_feed(row, ws, deps=_media_deps())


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
        return write_and_serve_guest_feed(ws, deps=_media_deps())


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
        return edit_and_serve_guest_feed(ws, body, deps=_media_deps())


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
def post_daw_document_command(
    token: str, body: DocumentCommandRequest, client_retries: bool = Query(False)
) -> Mapping[str, Any]:
    """Guest document commands - capability-gated Pass 1-2 / suggest set."""
    _check_token(token)
    _rate_limit(token, "mutate")
    with guest_boundary(log, "review request"):
        row, ws = require_share_cap(token, CAP_VIEW)
        return submit_guest_document_command(
            row, ws, body, deps=_media_deps(), client_retries=client_retries
        )


@router.post("/api/review/{token}/daw/media/upload", response_model=rr.MediaUploadResponse)
async def post_daw_media_upload(
    token: str,
    request: Request,
    filename: str = Query(..., description="Original filename (extension required)"),
    upload_id: str | None = Query(None),
    chunk_index: int = Query(0, ge=0),
    total_chunks: int = Query(1, ge=1),
    stage_only: bool = Query(False),
    batch_id: str | None = Query(None),
) -> Mapping[str, Any] | JSONResponse:
    """Editor links only: chunked upload into host ``raw/`` or staging (then SetTrackMedia/ImportMediaBatch)."""
    _check_token(token)
    # The chunks of a long file leave the guest's other edits their own room.
    _rate_limit(token, "mutate" if total_chunks == 1 else "guest_video_upload")
    return await handle_daw_media_upload(
        token,
        request,
        filename=filename,
        upload_id=upload_id,
        chunk_index=chunk_index,
        total_chunks=total_chunks,
        stage_only=stage_only,
        batch_id=batch_id,
        deps=_media_deps(),
    )


@router.delete(
    "/api/review/{token}/daw/media/upload/{batch_id}",
    response_model=rr.MediaUploadCancelResponse,
)
def delete_daw_media_upload_batch(token: str, batch_id: str) -> rr.MediaUploadCancelResponse:
    """Editor links only: remove uncommitted staged files for *batch_id*."""
    _check_token(token)
    _rate_limit(token, "mutate")
    with guest_boundary(log, "review media upload cancel"):
        cancelled = share_cancel_staged_media(token, batch_id=batch_id)
        return rr.MediaUploadCancelResponse(cancelled=cancelled, batch_id=batch_id)


@router.post("/api/review/{token}/comments", response_model=rr.CommentResponse)
def post_review_comment(token: str, req: ShareCommentRequest) -> dict[str, Any]:
    _check_token(token)
    _rate_limit(token, "mutate")
    with guest_boundary(log, "review request"):
        return {"comment": share_add_comment(token, **req.model_dump())}


@router.post(
    "/api/review/{token}/comments/{comment_id}/replies",
    response_model=rr.CommentReplyResult,
)
def post_review_reply(token: str, comment_id: str, req: ShareReplyRequest) -> Mapping[str, Any]:
    _check_token(token)
    _rate_limit(token, "mutate")
    with guest_boundary(log, "review request"):
        return share_add_reply(token, comment_id, **req.model_dump())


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


def _review_ws_denial(
    websocket: WebSocket, token: str, row: Mapping[str, Any], *, admission: bool
) -> GuestWsClose | None:
    return check_review_ws_denial(
        websocket,
        token,
        row,
        admission=admission,
        authorize_fn=authorize_share_token,
        access_required_fn=access_required,
        origin_allowed_fn=guest_restricted_origin_allowed,
        principal_ok_fn=_restricted_principal_ok,
    )


def _resolve_review_ws(
    websocket: WebSocket, token: str, *, admission: bool
) -> tuple[Mapping[str, Any], ProjectWorkspace] | GuestWsClose:
    return resolve_review_ws_target(
        websocket,
        token,
        admission=admission,
        denial_fn=_review_ws_denial,
        open_workspace_fn=open_resolved_share_workspace,
    )


def _recheck_review_ws(websocket: WebSocket, token: str) -> bool | GuestWsClose:
    resolved = _resolve_review_ws(websocket, token, admission=False)
    return resolved if isinstance(resolved, GuestWsClose) else True


def _handle_guest_presence_frame(
    text: str,
    *,
    session_svc: SessionSyncService,
    seat: GuestSeat,
    seq: int,
    token: str,
    share_id: str,
    websocket: WebSocket,
    malformed: int,
    is_frozen: Callable[[], bool] | None = None,
) -> GuestFrameResult:
    """Parse one guest inbound frame (``Presence`` or ``RosterRequest``)."""
    return handle_guest_presence_frame(
        text,
        session_svc=session_svc,
        seat=seat,
        seq=seq,
        token=token,
        share_id=share_id,
        websocket=websocket,
        malformed=malformed,
        is_frozen=is_frozen,
        rate_hooks=(host_rate_limit_enabled, get_host_limiters),
    )


async def _admit_review_socket(websocket: WebSocket, token: str) -> GuestAdmission | None:
    """Admit the guest, or reject the socket with its close code and return ``None``."""
    return await admit_review_socket(
        websocket,
        token,
        share_row_fn=guest_ws_share_row,
        resolve_fn=_resolve_review_ws,
        admit_fn=admit_guest_ws,
        ws_reject_fn=guest_ws_reject,
        run_threadpool_fn=run_in_threadpool,
    )


async def _serve_guest_socket(
    websocket: WebSocket,
    participant: WsQuiesceParticipant,
    admission: GuestAdmission,
    *,
    token: str,
    client_id: str | None,
    name: str | None,
) -> None:
    hooks = ReviewSocketHooks(
        recheck_fn=_recheck_review_ws,
        handle_frame_fn=_handle_guest_presence_frame,
        session_frame_fn=_guest_session_frame,
        pump_progress_fn=_pump_guest_progress,
        guest_client_id_fn=_guest_client_id,
        session_service_cls=SessionSyncService,
        snapshot_fn=snapshot_for_share,
        hub_fn=get_hub,
        progress_hub_fn=guest_progress_hub,
        lease_fn=cross_process_lease,
        run_threadpool_fn=run_in_threadpool,
    )
    await serve_guest_socket(
        websocket,
        participant,
        admission,
        token=token,
        client_id=client_id,
        name=name,
        hooks=hooks,
        ws_reject_fn=guest_ws_reject,
    )


@router.websocket("/api/review/{token}/daw/ws")
async def daw_ws(
    websocket: WebSocket,
    token: str,
    client_id: str | None = Query(None),
    name: str | None = Query(None),
) -> None:
    """Guest ShareCut Studio dual-plane fanout (Presence inbound; share-token auth)."""
    admission = await _admit_review_socket(websocket, token)
    if admission is None:
        return
    await run_review_ws(
        websocket,
        admission,
        token=token,
        client_id=client_id,
        name=name,
        participant_cls=WsQuiesceParticipant,
        serve_fn=_serve_guest_socket,
        ws_reject_fn=guest_ws_reject,
        run_threadpool_fn=run_in_threadpool,
    )


@router.post("/api/review/{token}/daw/range-audio")
def guest_range_audio(token: str, body: RangeAudioInput) -> Response:
    with _review_media_operation(token) as workspace:
        return serve_guest_range_audio(token, workspace, target=body.target, deps=_media_deps())
