"""Media, waveform, preview, feed, and document-command helpers for review_share routes."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from podcast_mcp.gui import response_schemas_review as rr
from podcast_mcp.gui.audio import pending_preview_headers, pinned_audio_response
from podcast_mcp.gui.routes.deps import NO_STORE, AskedToPlay, PlayPress, coded_http_error
from podcast_mcp.gui.routes.feed_routes import served as served_feed
from podcast_mcp.gui.routes.guest_errors import guest_boundary, guest_http_error
from podcast_mcp.gui.routes.review_share_ws import _guest_client_id
from podcast_mcp.gui.routes.share_common import is_direct_loopback
from podcast_mcp.gui.routes.waveform import binary_response, no_store_error
from podcast_mcp.gui.schemas import DocumentCommandRequest
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    FeedGuestEditRequest,
    episode_peaks,
    frozen_guest_document_state,
    refuse_frozen_command,
    sanitize_guest_document_event,
    share_author,
    share_id_of,
    share_pending_preview_span,
    snapshot_for_share,
)
from podcast_mcp.services.document import FeedService, PublishedFeedService
from podcast_mcp.services.document_sync import (
    DocumentSyncService,
    command_context_for_share,
    document_command_from_body,
    guest_actor,
    intent_from_wire,
)
from podcast_mcp.services.media import gui_media_chunk_max_bytes, media_type_for_path
from podcast_mcp.services.session_sync import presence_name
from podcast_mcp.util.body_limits import BodyTooLarge, payload_too_large_response, read_body_capped
from podcast_mcp.util.coded_error import (
    CodedFileNotFoundError,
    GuardRefusal,
    guest_message_for_code,
)
from podcast_mcp.util.workspace_admission import WorkspaceRef, project_ref

# Log to review_share so existing log assertions on that logger stay valid.
_review_log = logging.getLogger("podcast_mcp.gui.routes.review_share")


@dataclass(frozen=True)
class ReviewMediaDeps:
    """Route-level callables injected from ``review_share`` so monkeypatches bind there."""

    rate_limit_fn: Callable[[str, str], None]
    audio_slot_fn: Callable[[str], Callable[[], None] | None]
    audio_response_fn: Callable[..., Response]
    audio_path_fn: Callable[[str], Path]
    redirect_fn: Callable[[str], str | None]
    peaks_target_fn: Callable[[str, str | None], tuple[Any, str | None]]
    operation_fn: Callable[..., Any]
    waveform_status_fn: Callable[[str], rr.WaveformStatusResult]
    tiles_fn: Callable[..., bytes]
    waveform_snap_fn: Callable[..., rr.WaveformSnapWindow]
    daw_audio_path_fn: Callable[..., Path]
    audition_cached_fn: Callable[..., bool]
    audition_info_fn: Callable[..., Mapping[str, Any]]
    manifest_fn: Callable[..., Mapping[str, Any]]
    proxy_chunk_path_fn: Callable[..., Path]
    proxy_chunk_url_fn: Callable[..., str | None]
    document_sync_cls: type[DocumentSyncService]
    feed_service_cls: type[FeedService]
    upload_media_fn: Callable[..., Mapping[str, Any]]
    pending_wav_pair: tuple[Callable[..., Path | None], Callable[..., Path]]
    pending_img_pair: tuple[Callable[..., Path | None], Callable[..., Path]]
    context_img_pair: tuple[Callable[..., Path | None], Callable[..., Path]]


def pinned_review_audio_response(
    path: Path,
    workspace: WorkspaceRef,
    *,
    slot: Callable[[], None] | None,
    media_type: str | None = None,
    filename: str | None = None,
    content_disposition_type: str = "inline",
    cache_audio: bool = False,
    headers: Mapping[str, str] | None = None,
    pinned_fn: Callable[..., Response] = pinned_audio_response,
) -> Response:
    """Pin authorized media before streaming and release the concurrency slot when done."""
    extra_kwargs: dict[str, Any] = {"content_disposition_type": content_disposition_type}
    if media_type is not None:
        extra_kwargs["media_type"] = media_type
    if filename is not None:
        extra_kwargs["filename"] = filename
    if headers is not None:
        extra_kwargs["headers"] = dict(headers)
    try:
        return pinned_fn(
            path, workspace=workspace, cache=cache_audio, on_release=slot, **extra_kwargs
        )
    except FileNotFoundError as exc:
        raise guest_http_error(
            CodedFileNotFoundError("not found", code="review_media_not_found"),
            logger=_review_log,
            operation="review audio pin",
        ) from exc
    except Exception as exc:
        raise guest_http_error(exc, logger=_review_log, operation="review audio pin") from exc


@contextmanager
def no_store_errors() -> Iterator[None]:
    """Translate HTTP/guard failures on no-store endpoints with Cache-Control: no-store."""
    try:
        yield
    except (HTTPException, GuardRefusal) as exc:
        raise no_store_error(exc) from exc


def _signed_redirect(url: str) -> RedirectResponse:
    return RedirectResponse(
        url=url, status_code=302, headers={"Cache-Control": "private, no-store"}
    )


def serve_review_audio(
    token: str, request: Request, workspace: WorkspaceRef, *, deps: ReviewMediaDeps
) -> Response:
    """Resolve frozen or loopback review audio redirect/file response."""
    with guest_boundary(_review_log, "review request"):
        # The loopback GUI only permits same-origin or blob URLs for media.
        if not is_direct_loopback(request):
            redirect = deps.redirect_fn(token)
            if redirect:
                return _signed_redirect(redirect)
        path = deps.audio_path_fn(token)
    return deps.audio_response_fn(
        token,
        path,
        workspace,
        media_type=media_type_for_path(path),
        filename=path.name,
        content_disposition_type="inline",
        headers={"Accept-Ranges": "bytes", "Cache-Control": "no-cache"},
    )


def serve_review_peaks(
    token: str, response: Response, *, version_id: str | None, deps: ReviewMediaDeps
) -> list[float]:
    """Validate review target, acquire an audio slot, and return cached/decoded peaks."""
    try:
        project, vid = deps.peaks_target_fn(token, version_id)
    except (HTTPException, GuardRefusal) as exc:
        raise no_store_error(exc) from exc
    except Exception as exc:
        raise no_store_error(
            guest_http_error(exc, logger=_review_log, operation="review peaks")
        ) from exc
    with no_store_errors():
        deps.rate_limit_fn(token, "audio")
        slot = deps.audio_slot_fn(token)
    try:
        with deps.operation_fn(project_ref(project)):
            peaks = [] if vid is None else episode_peaks(project, vid)
    except Exception as exc:
        raise no_store_error(
            guest_http_error(exc, logger=_review_log, operation="review peaks")
        ) from exc
    finally:
        if slot is not None:
            slot()
    response.headers.update(NO_STORE)
    return peaks


def serve_daw_waveform_tiles(
    token: str,
    key: str,
    *,
    ref: str,
    level: int,
    start: int,
    count: int,
    deps: ReviewMediaDeps,
) -> Response:
    """Rate-limit, take the audio concurrency slot, and stream waveform tiles."""
    with no_store_errors():
        deps.rate_limit_fn(token, "audio")
        slot = deps.audio_slot_fn(token)
    try:
        body = deps.tiles_fn(token, ref=ref, key=key, level=level, start=start, count=count)
    except Exception as exc:
        if slot is not None:
            slot()
        raise no_store_error(
            guest_http_error(exc, logger=_review_log, operation="review waveform tiles")
        ) from exc
    except BaseException:
        if slot is not None:
            slot()
        raise
    return binary_response(body, background=BackgroundTask(slot) if slot is not None else None)


def serve_daw_audio(
    token: str,
    workspace: WorkspaceRef,
    *,
    kind: str,
    track_id: str | None,
    rerender: bool,
    version_id: str | None,
    deps: ReviewMediaDeps,
) -> Response:
    """Enforce guest DAW audio whitelist and stream the pinned track/premix file."""
    if rerender:
        raise coded_http_error(
            403,
            guest_message_for_code("rerender_not_allowed"),
            code="rerender_not_allowed",
        )
    with guest_boundary(_review_log, "review request"):
        path = deps.daw_audio_path_fn(
            token, kind=kind, track_id=track_id, requested_version_id=version_id
        )
    return deps.audio_response_fn(
        token,
        path,
        workspace,
        media_type=media_type_for_path(path),
        filename=path.name,
        content_disposition_type="inline",
        cache_audio=True,
    )


def serve_cached_preview_file(
    token: str,
    workspace: WorkspaceRef,
    *,
    cached_fn: Callable[[], Path | None],
    build_fn: Callable[[], Path],
    media_type: str,
    headers_fn: Callable[[Path], Mapping[str, str]],
    rate_limit_fn: Callable[[str, str], None],
    audio_response_fn: Callable[..., Response],
) -> Response:
    """Rate-limit uncached preview generation and return a pinned inline file response."""
    with guest_boundary(_review_log, "review preview cache"):
        cached = cached_fn()
    if cached is None:
        rate_limit_fn(token, "mutate")
    with guest_boundary(_review_log, "review request"):
        path = build_fn()
        headers = dict(headers_fn(path))
    return audio_response_fn(
        token,
        path,
        workspace,
        media_type=media_type,
        filename=path.name,
        content_disposition_type="inline",
        headers=headers,
    )


def pending_preview_response_headers(
    token: str, *, edit_id: str, mode: str, pad_sec: float, wav: Path
) -> dict[str, str]:
    span = share_pending_preview_span(token, edit_id=edit_id, mode=mode, pad_sec=pad_sec, wav=wav)
    return {
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-cache",
        **pending_preview_headers(span),
    }


def serve_daw_pending_preview(
    token: str,
    workspace: WorkspaceRef,
    *,
    edit_id: str,
    mode: str,
    pad_sec: float,
    deps: ReviewMediaDeps,
) -> Response:
    cached_fn, build_fn = deps.pending_wav_pair
    return serve_cached_preview_file(
        token,
        workspace,
        cached_fn=lambda: cached_fn(token, edit_id=edit_id, mode=mode, pad_sec=pad_sec),
        build_fn=lambda: build_fn(token, edit_id=edit_id, mode=mode, pad_sec=pad_sec),
        media_type="audio/wav",
        headers_fn=lambda path: pending_preview_response_headers(
            token, edit_id=edit_id, mode=mode, pad_sec=pad_sec, wav=path
        ),
        rate_limit_fn=deps.rate_limit_fn,
        audio_response_fn=deps.audio_response_fn,
    )


def serve_daw_pending_preview_image(
    token: str,
    workspace: WorkspaceRef,
    *,
    edit_id: str,
    mode: str,
    kind: str,
    pad_sec: float,
    deps: ReviewMediaDeps,
) -> Response:
    cached_fn, build_fn = deps.pending_img_pair
    return serve_cached_preview_file(
        token,
        workspace,
        cached_fn=lambda: cached_fn(token, edit_id=edit_id, mode=mode, kind=kind, pad_sec=pad_sec),
        build_fn=lambda: build_fn(token, edit_id=edit_id, mode=mode, kind=kind, pad_sec=pad_sec),
        media_type="image/png",
        headers_fn=lambda _path: {"Cache-Control": "no-cache"},
        rate_limit_fn=deps.rate_limit_fn,
        audio_response_fn=deps.audio_response_fn,
    )


def serve_daw_audition_context_image(
    token: str,
    workspace: WorkspaceRef,
    *,
    start: float,
    end: float,
    track_id: str,
    kind: str,
    deps: ReviewMediaDeps,
) -> Response:
    cached_fn, build_fn = deps.context_img_pair
    return serve_cached_preview_file(
        token,
        workspace,
        cached_fn=lambda: cached_fn(token, start=start, end=end, track_id=track_id, kind=kind),
        build_fn=lambda: build_fn(token, start=start, end=end, track_id=track_id, kind=kind),
        media_type="image/png",
        headers_fn=lambda _path: {"Cache-Control": "no-cache"},
        rate_limit_fn=deps.rate_limit_fn,
        audio_response_fn=deps.audio_response_fn,
    )


def serve_daw_audition_context(
    token: str, *, start: float, end: float, visual: bool, deps: ReviewMediaDeps
) -> Mapping[str, Any]:
    """Rate-limit uncached audition-context generation and return captions/image URLs."""
    with guest_boundary(_review_log, "review context cache"):
        cached = not visual or deps.audition_cached_fn(token, start=start, end=end)
    if not cached:
        deps.rate_limit_fn(token, "mutate")
    with guest_boundary(_review_log, "review request"):
        return deps.audition_info_fn(token, start=start, end=end, visual=visual)


def serve_guest_feed(
    row: Mapping[str, Any], ws: ProjectWorkspace, *, deps: ReviewMediaDeps
) -> dict[str, Any]:
    frozen = snapshot_for_share(row, ws)
    service = (
        deps.feed_service_cls(ws)
        if frozen is None
        else PublishedFeedService(ws, frozen["view"].get("chapters") or [])
    )
    return served_feed(service, guest=True)


def write_and_serve_guest_feed(ws: ProjectWorkspace, *, deps: ReviewMediaDeps) -> dict[str, Any]:
    deps.feed_service_cls(ws).write()
    return served_feed(deps.feed_service_cls(ProjectWorkspace.open(ws.path)), guest=True)


def edit_and_serve_guest_feed(
    ws: ProjectWorkspace, body: FeedGuestEditRequest, *, deps: ReviewMediaDeps
) -> dict[str, Any]:
    deps.feed_service_cls(ws).apply(body.edit, "guest")
    return served_feed(deps.feed_service_cls(ProjectWorkspace.open(ws.path)), guest=True)


def submit_guest_document_command(
    row: Mapping[str, Any],
    ws: ProjectWorkspace,
    body: DocumentCommandRequest,
    *,
    deps: ReviewMediaDeps,
    client_retries: bool,
) -> Mapping[str, Any]:
    """Apply a guest document command and sanitize the resulting Applied event."""
    cmd = document_command_from_body(body)
    cmd.role = "guest"  # Guests always use role=guest regardless of client-supplied role.
    caps = list(row.get("capabilities") or [])
    viewer = share_author(row)
    refuse_frozen_command(row, ws, cmd.type, caps)
    event = deps.document_sync_cls(ws).submit(
        cmd,
        actor=guest_actor(
            row,
            cmd.client_id,
            seen_as=presence_name(ws.project, _guest_client_id(share_id_of(row), cmd.client_id)),
        ),
        intent=intent_from_wire(body.structural_mode, "apply"),
        audience="guest",
        trusted_context=command_context_for_share(caps),
        client_retries=client_retries,
    )
    return sanitize_guest_document_event(event, capabilities=caps, viewer=viewer)


def serve_daw_waveform_status(
    token: str, response: Response, *, deps: ReviewMediaDeps
) -> rr.WaveformStatusResult:
    with no_store_errors():
        deps.rate_limit_fn(token, "read")
    try:
        result = deps.waveform_status_fn(token)
    except Exception as exc:
        raise no_store_error(
            guest_http_error(exc, logger=_review_log, operation="review waveform status")
        ) from exc
    response.headers.update(NO_STORE)
    return result


def serve_daw_document_state(
    row: Mapping[str, Any], ws: ProjectWorkspace, phase: str, *, deps: ReviewMediaDeps
) -> dict[str, Any]:
    return sanitize_guest_document_event(
        frozen_guest_document_state(row, ws, deps.document_sync_cls(ws), phase),
        reading=row.get("capabilities"),
        viewer=share_author(row),
    )["snapshot"]


async def handle_daw_media_upload(
    token: str,
    request: Request,
    *,
    filename: str,
    upload_id: str | None,
    chunk_index: int,
    total_chunks: int,
    stage_only: bool,
    batch_id: str | None,
    deps: ReviewMediaDeps,
) -> Mapping[str, Any] | JSONResponse:
    """Read bounded chunk bytes and dispatch share media upload on a worker thread."""
    limit = gui_media_chunk_max_bytes()
    try:
        data = await read_body_capped(request, limit)
    except BodyTooLarge as exc:
        return payload_too_large_response(exc.limit)
    with guest_boundary(_review_log, "review media upload"):
        return await run_in_threadpool(
            deps.upload_media_fn,
            token,
            filename=filename,
            data=data,
            upload_id=upload_id,
            chunk_index=chunk_index,
            total_chunks=total_chunks,
            stage_only=stage_only,
            batch_id=batch_id,
        )


def serve_daw_proxy_chunk(
    token: str,
    request: Request,
    workspace: WorkspaceRef,
    *,
    track_id: str,
    proxy_hash: str,
    chunk_idx: int,
    deps: ReviewMediaDeps,
) -> Response:
    deps.rate_limit_fn(token, "chunk")
    with guest_boundary(_review_log, "review request"):
        if not is_direct_loopback(request):
            url = deps.proxy_chunk_url_fn(token, track_id, chunk_idx, proxy_hash=proxy_hash)
            if url:
                return _signed_redirect(url)
        path = deps.proxy_chunk_path_fn(token, track_id, chunk_idx, proxy_hash=proxy_hash)
    return deps.audio_response_fn(
        token,
        path,
        workspace,
        media_type="audio/mpeg",
        filename=path.name,
        content_disposition_type="inline",
        headers={
            "Accept-Ranges": "bytes",
            # An HTTP cache would keep audio after the link ends; Replay Cache handles it.
            "Cache-Control": "private, no-store",
        },
    )


def serve_guest_range_audio(
    token: str,
    workspace: WorkspaceRef,
    *,
    target: Any,
    deps: ReviewMediaDeps,
) -> Response:
    deps.rate_limit_fn(token, "read")
    with guest_boundary(_review_log, "review request"):
        from podcast_mcp.services.collaboration import share_selected_range_audio

        audio = share_selected_range_audio(token, target)
    return deps.audio_response_fn(
        token,
        audio,
        workspace,
        media_type="audio/wav",
        filename="selected-range.wav",
        content_disposition_type="inline",
        cache_audio=False,
    )


def serve_daw_waveform_snap(
    token: str,
    *,
    track_id: str,
    start: float,
    end: float,
    timeline: bool,
    focus: float | None,
    deps: ReviewMediaDeps,
) -> rr.WaveformSnapWindow:
    deps.rate_limit_fn(token, "read")
    with guest_boundary(_review_log, "review request"):
        return deps.waveform_snap_fn(
            token, track_id=track_id, start=start, end=end, timeline=timeline, focus=focus
        )


def serve_daw_proxy_manifest(
    token: str, request: Request, *, restore: AskedToPlay, play: PlayPress, deps: ReviewMediaDeps
) -> Mapping[str, Any]:
    deps.rate_limit_fn(token, "read")
    with guest_boundary(_review_log, "review request"):
        return deps.manifest_fn(
            token, loopback_page=is_direct_loopback(request), restore=restore, play=play
        )
