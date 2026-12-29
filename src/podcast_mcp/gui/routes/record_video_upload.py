from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from functools import partial
from typing import TypeVar

import anyio
import anyio.to_thread
from fastapi import APIRouter, Header, HTTPException, Request, Response

from podcast_mcp.config.runtime import (
    ObjectStoreConfig,
    RuntimeConfigError,
    load_object_store_config,
)
from podcast_mcp.gui.response_schemas_record_video import (
    VideoCompleteRequest,
    VideoCompleteResponse,
    VideoPeerPresignResponse,
    VideoPresignRequest,
    VideoPresignResponse,
    VideoStatusResponse,
)
from podcast_mcp.gui.routes.deps import NO_STORE, coded_http_error
from podcast_mcp.gui.routes.guest_errors import guest_boundary
from podcast_mcp.gui.routes.record_upload_http import require_guest_or_removed_sender
from podcast_mcp.gui.routes.share_common import (
    check_share_token,
    is_direct_loopback,
    rate_limit_record_link,
    rate_limit_record_person,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    CAP_JOIN,
    CAP_VIDEO,
    SHARE_KIND_RECORD,
    has_capability,
    lookup_share,
    open_share_workspace,
    share_id_of,
    share_public_origin,
)
from podcast_mcp.services.media import cached_guest_put_cors
from podcast_mcp.services.record import (
    GuestVideoPresign,
    RecordSessionService,
    RecordUploadError,
    RecordUploadService,
    VideoStoreUnavailableError,
    complete_guest_video,
    guest_video_consented,
    guest_video_span,
    guest_video_status,
    noting_refusal,
    presign_guest_video,
)
from podcast_mcp.util.coded_error import (
    CodedKeyError,
    CodedPermissionError,
    guest_message_for_code,
)
from podcast_mcp.util.object_store import ObjectStoreClient, resolve_object_store_client
from podcast_mcp.util.video_gate import video_enabled

router = APIRouter()
log = logging.getLogger(__name__)

_T = TypeVar("_T")

_LIMITER = anyio.CapacityLimiter(4)
_RETRY_AFTER = {"Retry-After": "15"}
_STATUS = {
    "take_discarded": 409,
    "video_segment_conflict": 409,
    "video_attempts_exceeded": 409,
    "video_parts_missing": 409,
    "video_upload_gone": 409,
    "video_object_rejected": 409,
    "video_segment_too_large": 413,
    "video_quota_exceeded": 413,
    "video_store_error": 503,
}

_client_lock = threading.Lock()
_client: tuple[ObjectStoreConfig, ObjectStoreClient] | None = None


@dataclass(frozen=True)
class GuestVideoAccess:
    ws: ProjectWorkspace
    session_id: str
    participant_id: str
    host_takes_it: bool
    session: RecordSessionService


@dataclass(frozen=True)
class GuestVideoSegment:
    take_index: int
    segment_index: int
    span: tuple[float, float] | None = None


def _store_client() -> ObjectStoreClient | None:
    global _client
    try:
        config = load_object_store_config()
        if config is None:
            return None
        with _client_lock:
            if _client is None or _client[0] != config:
                built = resolve_object_store_client(config)
                assert built is not None
                _client = (config, built)
            return _client[1]
    except (RuntimeError, RuntimeConfigError) as exc:
        log.warning("object store client unavailable (%s)", type(exc).__name__)
        return None


def _require_segment_consent(access: GuestVideoAccess, segment: GuestVideoSegment) -> None:
    span, reserved_ns = segment.span, None
    if span is None:
        held = guest_video_span(
            access.ws,
            session_id=access.session_id,
            participant_id=access.participant_id,
            take_index=segment.take_index,
            segment_index=segment.segment_index,
        )
        if held is not None:
            span, reserved_ns = held[:2], held[2]
    if not guest_video_consented(
        access.session,
        access.participant_id,
        take_index=segment.take_index,
        segment_index=segment.segment_index,
        span=span,
        reserved_ns=reserved_ns,
    ):
        raise CodedPermissionError("consent required", code="record_consent_required")


def authorize_guest_video_person(
    token: str, participant_id: str, lease: str | None
) -> GuestVideoAccess:
    """Who is sending: the link, its video capability, the room and the lease."""
    row = lookup_share(token, kind=SHARE_KIND_RECORD)
    if not video_enabled():
        raise CodedPermissionError("video is disabled", code="video_disabled")
    caps = row.get("capabilities")
    if not (has_capability(caps, CAP_JOIN) and has_capability(caps, CAP_VIDEO)):
        raise CodedPermissionError("video capability required", code="record_video_required")
    _, ws = open_share_workspace(token, kind=SHARE_KIND_RECORD)
    session_id = str(row.get("session_id") or "")
    if not session_id:
        raise CodedKeyError("no active record room", code="record_room_not_found")
    session = RecordSessionService(ws.project, session_id=session_id)
    pid, _removed = require_guest_or_removed_sender(
        session, share_id_of(row), participant_id, lease
    )
    return GuestVideoAccess(ws, session_id, pid, session.host_takes_direct_video(), session)


def check_guest_video_segment(access: GuestVideoAccess, segment: GuestVideoSegment) -> None:
    """What they may send: a take that still counts, inside what they agreed to."""
    uploads = RecordUploadService(access.ws.project)
    if segment.take_index in uploads.tombstoned_takes(access.session_id):
        raise RecordUploadError("the take was discarded", code="take_discarded")
    _require_segment_consent(access, segment)


def authorize_guest_video_upload(
    token: str, participant_id: str, lease: str | None, segment: GuestVideoSegment | None
) -> GuestVideoAccess:
    access = authorize_guest_video_person(token, participant_id, lease)
    if segment is not None:
        check_guest_video_segment(access, segment)
    return access


@contextmanager
def _video_boundary(operation: str) -> Iterator[None]:
    try:
        with guest_boundary(log, operation):
            try:
                yield
            except RecordUploadError as exc:
                status = _STATUS.get(exc.code)
                if status is None:
                    raise
                raise coded_http_error(
                    status,
                    guest_message_for_code(exc.code),
                    code=exc.code,
                    headers=_RETRY_AFTER if status == 503 else None,
                ) from exc
    except HTTPException as exc:
        exc.headers = {**(exc.headers or {}), **NO_STORE}
        raise


def wake_video_landing(request: Request) -> None:
    worker = getattr(request.app.state, "video_landing_worker", None)
    if worker is not None:
        worker.wake()


async def _bounded(fn: Callable[[], _T]) -> _T:
    return await anyio.to_thread.run_sync(fn, limiter=_LIMITER)


@router.post(
    "/api/rec/{token}/video/segments/presign",
    response_model=VideoPresignResponse | VideoPeerPresignResponse,
    response_model_exclude_unset=True,
)
async def post_record_video_presign(
    request: Request,
    response: Response,
    token: str,
    body: VideoPresignRequest,
    x_record_participant: str = Header(..., alias="X-Record-Participant"),
    x_record_lease: str | None = Header(None, alias="X-Record-Lease"),
) -> VideoPresignResponse | VideoPeerPresignResponse:
    response.headers.update(NO_STORE)
    check_share_token(token, kind=SHARE_KIND_RECORD)
    rate_limit_record_link(token, "video_upload")
    loopback = is_direct_loopback(request)
    origin = share_public_origin(str(request.base_url))

    def run() -> VideoPresignResponse | VideoPeerPresignResponse:
        segment = GuestVideoSegment(
            body.take_index, body.segment_index, (body.start_session_sec, body.duration_sec)
        )
        access = authorize_guest_video_person(token, x_record_participant, x_record_lease)
        rate_limit_record_person(token, access.participant_id, "video_upload")
        with noting_refusal(access.ws, access.session_id, access.participant_id, body) as noted:
            check_guest_video_segment(access, segment)
            target = noted(
                presign_guest_video(
                    access.ws,
                    None if loopback else _store_client(),
                    session_id=access.session_id,
                    participant_id=access.participant_id,
                    request=GuestVideoPresign(
                        **body.model_dump(exclude={"parts"}),
                        parts=tuple((part.n, part.digest_b64) for part in body.parts),
                    ),
                    put_allowed=lambda url, header: cached_guest_put_cors(
                        url, origin, request_header=header
                    ),
                    host_takes_it=access.host_takes_it,
                )
            )
        if target is None:
            return VideoPresignResponse(mode="unavailable")
        if target.mode == "peer":
            return VideoPeerPresignResponse.model_validate(asdict(target))
        return VideoPresignResponse.model_validate(asdict(target))

    with _video_boundary("record video presign"):
        try:
            return await _bounded(run)
        except VideoStoreUnavailableError as exc:
            if exc.purge_owed:
                wake_video_landing(request)
            raise


@router.post(
    "/api/rec/{token}/video/segments/complete",
    status_code=202,
    response_model=VideoCompleteResponse,
)
async def post_record_video_complete(
    request: Request,
    response: Response,
    token: str,
    body: VideoCompleteRequest,
    x_record_participant: str = Header(..., alias="X-Record-Participant"),
    x_record_lease: str | None = Header(None, alias="X-Record-Lease"),
) -> VideoCompleteResponse:
    response.headers.update(NO_STORE)
    check_share_token(token, kind=SHARE_KIND_RECORD)
    rate_limit_record_link(token, "video_upload")
    authorize = partial(
        authorize_guest_video_upload,
        token,
        x_record_participant,
        x_record_lease,
        GuestVideoSegment(body.take_index, body.segment_index),
    )

    def run() -> tuple[str, bool]:
        access = authorize()
        rate_limit_record_person(token, access.participant_id, "video_upload")

        def recheck() -> None:
            authorize()

        outcome = complete_guest_video(
            access.ws,
            _store_client(),
            session_id=access.session_id,
            participant_id=access.participant_id,
            take_index=body.take_index,
            segment_index=body.segment_index,
            sha256=body.sha256,
            recheck=recheck,
        )
        return outcome.state, outcome.wake

    with _video_boundary("record video complete"):
        state, wake = await _bounded(run)
    if wake:
        wake_video_landing(request)
    return VideoCompleteResponse(state=state)


@router.get("/api/rec/{token}/video/segments", response_model=VideoStatusResponse)
async def get_record_video_status(
    response: Response,
    token: str,
    x_record_participant: str = Header(..., alias="X-Record-Participant"),
    x_record_lease: str | None = Header(None, alias="X-Record-Lease"),
) -> VideoStatusResponse:
    response.headers.update(NO_STORE)
    check_share_token(token, kind=SHARE_KIND_RECORD)
    rate_limit_record_link(token, "read")

    def run() -> VideoStatusResponse:
        access = authorize_guest_video_upload(token, x_record_participant, x_record_lease, None)
        rate_limit_record_person(token, access.participant_id, "read")
        rows = guest_video_status(
            access.ws, session_id=access.session_id, participant_id=access.participant_id
        )
        return VideoStatusResponse.model_validate({"segments": [asdict(row) for row in rows]})

    with _video_boundary("record video status"):
        return await asyncio.to_thread(run)
