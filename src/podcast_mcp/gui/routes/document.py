"""Document commands, comments and atomic state over HTTP."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Mapping
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, TypeAdapter

from podcast_mcp.edits.range_target import RangeChangedError
from podcast_mcp.edits.transcript_refine_status import TranscriptRefineRequiredError
from podcast_mcp.gui.response_schemas_host import (
    SelectTakeWire,
    SessionHearPublicResponse,
    SessionTakesWire,
    WarmPreviewResult,
)
from podcast_mcp.gui.response_schemas_record import (
    DocumentCommandResponse,
    DocumentCommentsResponse,
    DocumentStateResponse,
)
from podcast_mcp.gui.routes.deps import (
    NO_STORE,
    bad_request_error,
    coded_exception_error,
    coded_http_error,
    document_conflict_error,
    host_gate,
    require_authz,
    resolve_project,
    room_tone_measuring_error,
)
from podcast_mcp.gui.routes.project import pin_served_if_allowed
from podcast_mcp.gui.schemas import DocumentCommandRequest
from podcast_mcp.models.editorial import ExactRangeTarget
from podcast_mcp.services.document import (
    PENDING_PREVIEW_PAD_DEFAULT_SEC,
    PENDING_PREVIEW_PAD_MAX_SEC,
    PENDING_PREVIEW_PAD_MIN_SEC,
    SESSION_HEAR_PUBLIC_EXCLUDE,
    ClipBleedInspection,
    ProfileRate,
    ProfileWarmCancelResult,
    ProfileWarmResult,
    RoomToneMeasuringError,
    SessionHearResult,
    cancel_level_profile,
    warm_level_profile,
)
from podcast_mcp.services.document_sync import (
    DocumentConflictError,
    DocumentSubmitResult,
    DocumentSyncService,
    command_context_for_role,
    document_command_from_body,
    host_actor_for_role,
    intent_from_wire,
)
from podcast_mcp.services.media import restore_freed
from podcast_mcp.util.process import SPAWN_ERRORS
from podcast_mcp.util.project_state import ProjectBusyError
from podcast_mcp.util.sqlite_tx import is_sqlite_busy
from podcast_mcp.util.workspace_admission import operation, project_ref
from podcast_mcp.util.write_failure import ProjectWriteFailedError

log = logging.getLogger(__name__)

router = APIRouter()
_HOST_GATE = [Depends(host_gate)]
_COMMENTS_WIRE_ADAPTER = TypeAdapter(DocumentCommentsResponse)
_STATE_WIRE_ADAPTER = TypeAdapter(DocumentStateResponse)


def _wire_encoder(adapter: TypeAdapter[Any]) -> Callable[[Mapping[str, Any]], bytes]:
    def _encode(payload: Mapping[str, Any]) -> bytes:
        return adapter.dump_json(adapter.validate_python(payload), exclude_unset=True)

    return _encode


_ENCODE_COMMENTS_WIRE = _wire_encoder(_COMMENTS_WIRE_ADAPTER)
_ENCODE_STATE_WIRE = _wire_encoder(_STATE_WIRE_ADAPTER)


@router.get(
    "/api/clips/{clip_id}/bleed", dependencies=_HOST_GATE, response_model=ClipBleedInspection
)
def get_clip_bleed(
    clip_id: str,
    request: Request,
    path: str = Query(...),
    track_id: str = Query(...),
) -> dict[str, Any]:
    from podcast_mcp.edits.bleed_restore_targets import BleedRestoreChangedError
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document import TimelineService

    ws = ProjectWorkspace.open(resolve_project(path, request))
    try:
        return (
            TimelineService(ws)
            .inspect_clip_bleed(clip_id, track_id=track_id)
            .model_dump(mode="json")
        )
    except BleedRestoreChangedError as exc:
        raise coded_http_error(409, str(exc), code=exc.code) from exc


@router.get(
    "/api/document/comments",
    response_model=DocumentCommentsResponse,
    response_model_exclude_unset=True,
)
def get_document_comments(
    request: Request,
    path: str = Query(...),
    client_id: str = Query("viewer"),
    role: str = Query("viewer"),
) -> Response:
    require_authz(request, client_id=client_id, role=role)
    project_path = resolve_project(path, request)
    wire = DocumentSyncService.snapshot_wire(
        project_path, projection="comments", encode_wire=_ENCODE_COMMENTS_WIRE
    )
    return Response(content=wire, media_type="application/json")


@router.get(
    "/api/document/state",
    response_model=DocumentStateResponse,
    response_model_exclude_unset=True,
)
def get_document_state(
    request: Request,
    path: str = Query(...),
    phase: str = Query("shell", pattern="^(shell|detail|full)$"),
) -> Response:
    require_authz(request)
    project_path = resolve_project(path, request)
    pin_served_if_allowed(request, project_path)
    wire = DocumentSyncService.snapshot_wire(
        project_path, projection=phase, encode_wire=_ENCODE_STATE_WIRE
    )
    return Response(content=wire, media_type="application/json")


@router.post(
    "/api/document/command",
    response_model=DocumentCommandResponse,
    response_model_exclude_unset=True,
)
def post_document_command(
    body: DocumentCommandRequest,
    request: Request,
    path: str = Query(...),
) -> DocumentSubmitResult:
    require_authz(
        request,
        client_id=body.client_id,
        role=body.role,
        body_token=body.token,
    )
    project_path = resolve_project(path, request)
    svc = DocumentSyncService.open(project_path)
    cmd = document_command_from_body(body)
    try:
        return svc.submit(
            cmd,
            actor=host_actor_for_role(cmd.role, cmd.client_id),
            intent=intent_from_wire(body.structural_mode, "apply"),
            trusted_context=command_context_for_role(cmd.role),
        )
    except DocumentConflictError as exc:
        raise document_conflict_error(exc) from exc
    except RoomToneMeasuringError as exc:
        raise room_tone_measuring_error(exc) from exc
    except ProjectWriteFailedError as exc:
        raise coded_http_error(exc.status, str(exc), code=exc.code) from exc
    except TranscriptRefineRequiredError as exc:
        raise coded_http_error(409, str(exc), code=exc.code) from exc
    except sqlite3.OperationalError as exc:
        if is_sqlite_busy(exc):
            raise ProjectBusyError(str(project_path)) from exc
        raise
    except ValueError as exc:
        raise bad_request_error(exc) from exc
    except PermissionError as exc:
        raise coded_exception_error(403, exc, code="document_command_not_permitted") from exc


class RangeAudioInput(BaseModel):
    model_config = {"extra": "forbid"}
    target: ExactRangeTarget
    action: Literal["play"] = "play"


@router.post("/api/range-audio", dependencies=_HOST_GATE)
def range_audio(
    body: RangeAudioInput,
    request: Request,
    path: str = Query(...),
) -> Response:
    from podcast_mcp.gui.audio import pinned_audio_response
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document import PlayService

    ws = ProjectWorkspace.open(resolve_project(path, request))
    restore_freed(ws, wait=False)
    with operation(project_ref(ws.project)) as workspace:
        try:
            audio = PlayService(ws).play_selected_range(body.target)
            return pinned_audio_response(
                audio,
                workspace=workspace,
                media_type="audio/wav",
                filename=audio.name,
            )
        except RangeChangedError as exc:
            raise coded_exception_error(409, exc, code="range_changed") from exc


class LevelProfileWarmRequest(BaseModel):
    track_id: str
    sample_rate: ProfileRate
    operation_id: UUID


class LevelProfileCancelRequest(BaseModel):
    operation_id: UUID


@router.post(
    "/api/document/level-profile/warm", dependencies=_HOST_GATE, response_model=ProfileWarmResult
)
def level_profile_warm(
    request: Request,
    body: LevelProfileWarmRequest,
    path: str = Query(...),
) -> ProfileWarmResult:
    return warm_level_profile(
        resolve_project(path, request), body.track_id, body.sample_rate, body.operation_id
    )


@router.post(
    "/api/document/level-profile/cancel",
    dependencies=_HOST_GATE,
    response_model=ProfileWarmCancelResult,
)
def level_profile_cancel(
    request: Request,
    body: LevelProfileCancelRequest,
    path: str = Query(...),
) -> ProfileWarmCancelResult:
    return cancel_level_profile(resolve_project(path, request), body.operation_id)


@router.post("/api/pending-preview/warm", dependencies=_HOST_GATE, response_model=WarmPreviewResult)
def pending_preview_warm(
    request: Request,
    path: str = Query(...),
    edit_id: str | None = Query(None),
    pad_sec: float = Query(
        PENDING_PREVIEW_PAD_DEFAULT_SEC,
        ge=PENDING_PREVIEW_PAD_MIN_SEC,
        le=PENDING_PREVIEW_PAD_MAX_SEC,
    ),
    background: bool = Query(False),
) -> dict[str, Any]:
    """Run a pending preview's whole-episode passes ahead of the first Play around.

    Neither form holds the render lock beyond each stale stem's own render, so a render or
    approve the user starts meanwhile is not queued behind the warm. ``background`` is the
    idle pre-measure: no edit, a lower CPU priority, and a 2 s wait for that stem lock (the
    client asks again later).
    """
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document import PlayService, warm_in_background
    from podcast_mcp.util.process import low_priority
    from podcast_mcp.util.project_state import (
        BACKGROUND_RENDER_LOCK_TIMEOUT_SEC,
        REQUEST_RENDER_LOCK_TIMEOUT_SEC,
    )

    project_path = resolve_project(path, request)
    try:
        if background:
            with low_priority():
                warmed = PlayService(ProjectWorkspace.open(project_path)).warm_pending_preview(
                    None, lock_timeout=BACKGROUND_RENDER_LOCK_TIMEOUT_SEC
                )
            warm_in_background(project_path)
            return warmed.model_dump()
        # The edit's renders read the sources and write content-addressed files atomically,
        # so a render or approve the user starts meanwhile is not queued behind them; only
        # each stale stem's own render takes the lock.
        # Niced like the background warm: the user is editing while it runs, and a Play around
        # on the same edit shares its render rather than racing it.
        with low_priority():
            return (
                PlayService(ProjectWorkspace.open(project_path))
                .warm_pending_preview(
                    edit_id, pad_sec=pad_sec, lock_timeout=REQUEST_RENDER_LOCK_TIMEOUT_SEC
                )
                .model_dump()
            )
    except ValueError as exc:
        raise bad_request_error(exc) from exc


@router.get("/api/pending-preview", dependencies=_HOST_GATE)
def pending_preview_audio(
    request: Request,
    path: str = Query(...),
    edit_id: str = Query(...),
    mode: Literal["current", "suggested", "ab"] = Query("suggested"),
    pad_sec: float = Query(
        PENDING_PREVIEW_PAD_DEFAULT_SEC,
        ge=PENDING_PREVIEW_PAD_MIN_SEC,
        le=PENDING_PREVIEW_PAD_MAX_SEC,
    ),
) -> Response:
    """The Current / Suggested / A/B WAV around a pending edit, ``pad_sec`` either side.

    The ``X-Preview-*`` headers say where the file sits (see ``pending_preview_headers``).
    Ask ``mode=current`` and ``mode=suggested`` for the A and B files of an audition.
    """
    from podcast_mcp.gui.audio import pending_preview_headers, pinned_audio_response
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document import (
        PREVIEW_POOL_WAIT_SEC,
        PlayService,
        require_room_tone_pools,
    )
    from podcast_mcp.util.project_state import render_lock

    ws = ProjectWorkspace.open(resolve_project(path, request))
    restore_freed(ws, wait=False)
    with operation(project_ref(ws.project)) as workspace:
        try:
            # Before any lock or cache read: a preview plays the room-tone pool Approve will use,
            # so a pool still being measured is waited for, briefly (#4874).
            require_room_tone_pools(ws.project, wait_sec=PREVIEW_POOL_WAIT_SEC)
            play = PlayService(ws)
            # A preview already rendered (by the warm) is a file read: it waits for no render,
            # approve or other holder of the lock.
            audio = play.pending_preview_cached_wav(edit_id, mode=mode, pad_sec=pad_sec)
            if audio is None:
                with render_lock(ws.project), ws.transaction():
                    audio = play.play_pending_preview(
                        edit_id, mode=mode, pad_sec=pad_sec, dry_run=True
                    ).wav_path
            span = play.pending_preview_span(edit_id, audio, mode=mode, pad_sec=pad_sec)
            return pinned_audio_response(
                audio,
                media_type="audio/wav",
                filename=audio.name,
                headers=pending_preview_headers(span),
                workspace=workspace,
            )
        except RoomToneMeasuringError as exc:
            raise room_tone_measuring_error(exc) from exc
        except RangeChangedError as exc:
            raise coded_exception_error(409, exc, code="range_changed") from exc
        except KeyError as exc:
            raise coded_exception_error(404, exc, code="pending_edit_not_found") from exc
        except ValueError as exc:
            raise bad_request_error(exc) from exc
        except SPAWN_ERRORS as exc:
            log.exception("pending preview render failed")
            raise coded_http_error(
                500,
                "The preview could not be rendered. Try playing it again.",
                code="pending_preview_render_failed",
                headers=NO_STORE,
            ) from exc


def _session_heard(request: Request, path: str) -> tuple[Any, Any]:
    from podcast_mcp.gui.routes.deps import require_host
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document import SessionSuggestionService

    require_host(request)
    ws = ProjectWorkspace.open(resolve_project(path, request))
    return ws, SessionSuggestionService(ws)


@router.post("/api/session-suggestion/warm", response_model=WarmPreviewResult)
def session_suggestion_warm(
    request: Request,
    path: str = Query(...),
    suggestion_id: str = Query(...),
) -> dict[str, Any]:
    """Render a pending session's Current and Suggested windows ahead of the first Play."""
    from podcast_mcp.util.process import low_priority
    from podcast_mcp.util.project_state import REQUEST_RENDER_LOCK_TIMEOUT_SEC

    _ws, service = _session_heard(request, path)
    try:
        with low_priority():
            return service.warm(
                suggestion_id, lock_timeout=REQUEST_RENDER_LOCK_TIMEOUT_SEC
            ).model_dump()
    except KeyError as exc:
        raise coded_exception_error(404, exc, code="session_suggestion_not_found") from exc
    except TranscriptRefineRequiredError as exc:
        raise coded_http_error(409, str(exc), code=exc.code) from exc
    except ValueError as exc:
        raise bad_request_error(exc) from exc


@router.get("/api/session-suggestion/takes", response_model=SessionTakesWire)
def session_suggestion_takes(
    request: Request,
    path: str = Query(...),
    suggestion_id: str = Query(...),
) -> SessionTakesWire:
    """The takes of a staged session for a take switcher: length, words, chosen and default."""
    _ws, service = _session_heard(request, path)
    try:
        return service.takes(suggestion_id)
    except KeyError as exc:
        raise coded_exception_error(404, exc, code="session_suggestion_not_found") from exc
    except ValueError as exc:
        raise bad_request_error(exc) from exc


@router.post("/api/session-suggestion/select-take", response_model=SelectTakeWire)
def session_suggestion_select_take(
    request: Request,
    path: str = Query(...),
    suggestion_id: str = Query(...),
    take_index: int = Query(...),
) -> SelectTakeWire:
    """Pick the take Accept places for a pending replace (one undo step)."""
    _ws, service = _session_heard(request, path)
    try:
        return service.select_take(suggestion_id, take_index)
    except KeyError as exc:
        raise coded_exception_error(404, exc, code="session_suggestion_not_found") from exc
    except ValueError as exc:
        raise bad_request_error(exc) from exc


@router.get("/api/session-suggestion/hear", response_model=SessionHearPublicResponse)
def session_suggestion_hear(
    request: Request,
    path: str = Query(...),
    suggestion_id: str = Query(...),
    mode: Literal["current", "suggested", "ab"] = Query("ab"),
    take_index: int | None = Query(None),
    pad_sec: float = Query(1.5, ge=0, le=10),
) -> dict[str, Any]:
    """What a pending session sounds like before and after Accept: windows, lengths and speech.

    The WAVs are served by ``/api/session-suggestion/hear-wav`` with the same query.
    """
    ws, service = _session_heard(request, path)
    restore_freed(ws, wait=False)
    try:
        heard = _hear_session(ws, service, suggestion_id, mode, take_index, pad_sec)
    except KeyError as exc:
        raise coded_exception_error(404, exc, code="session_suggestion_not_found") from exc
    except TranscriptRefineRequiredError as exc:
        raise coded_http_error(409, str(exc), code=exc.code) from exc
    except ValueError as exc:
        raise bad_request_error(exc) from exc
    # The page asks for audio by route, not by a path on the host's disk.
    return heard.model_dump(exclude=SESSION_HEAR_PUBLIC_EXCLUDE)


@router.get("/api/session-suggestion/hear-wav")
def session_suggestion_hear_wav(
    request: Request,
    path: str = Query(...),
    suggestion_id: str = Query(...),
    mode: Literal["current", "suggested", "ab"] = Query("suggested"),
    take_index: int | None = Query(None),
    pad_sec: float = Query(1.5, ge=0, le=10),
) -> Response:
    from pathlib import Path

    from podcast_mcp.gui.audio import pinned_audio_response

    ws, service = _session_heard(request, path)
    restore_freed(ws, wait=False)
    with operation(project_ref(ws.project)) as workspace:
        try:
            heard = _hear_session(ws, service, suggestion_id, mode, take_index, pad_sec)
            audio = Path(heard.wav)
            return pinned_audio_response(
                audio,
                workspace=workspace,
                media_type="audio/wav",
                filename=audio.name,
            )
        except KeyError as exc:
            raise coded_exception_error(404, exc, code="session_suggestion_not_found") from exc
        except TranscriptRefineRequiredError as exc:
            raise coded_http_error(409, str(exc), code=exc.code) from exc
        except ValueError as exc:
            raise bad_request_error(exc) from exc


def _hear_session(
    ws: Any,
    service: Any,
    suggestion_id: str,
    mode: str,
    take_index: int | None,
    pad_sec: float,
) -> SessionHearResult:
    from podcast_mcp.util.project_state import render_lock

    # A window already rendered (by the warm) is a file read: it waits for no render,
    # approve or other holder of the lock.
    heard = service.cached_preview(suggestion_id, mode=mode, take_index=take_index, pad_sec=pad_sec)
    if heard is None:
        with render_lock(ws.project), ws.transaction():
            heard = service.preview(
                suggestion_id, mode=mode, take_index=take_index, pad_sec=pad_sec, dry_run=True
            )
    return heard
