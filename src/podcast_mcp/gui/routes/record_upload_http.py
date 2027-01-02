"""Shared guest/host record keeper ingest and guest upload auth helpers."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Query, Request
from pydantic import BaseModel
from starlette.responses import JSONResponse

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    CAP_JOIN,
    CAP_RECOVER,
    SHARE_KIND_RECORD,
    has_capability,
    lookup_share,
    open_share_workspace,
    share_id_of,
)
from podcast_mcp.services.record import (
    CLIPPING_MAX_REGIONS,
    CLIPPING_PARAM_MAX_CHARS,
    RECORDED_ROLES,
    ROOM_TONE_MAX_PCM_BYTES,
    ROOM_TONE_SEGMENT_INDEX,
    ROOM_TONE_TAKE_INDEX,
    UPLOAD_KIND_ROOM_TONE,
    Landed,
    LandFailed,
    RecordSessionService,
    RecordUploadService,
    RemovedCut,
    RemovedSend,
    StreamedPartSpec,
    UploadPartOptions,
    find_participant,
    guest_upload_consented,
    ingest_part_from_file,
    land_acked,
    load_session_recovery_state,
    parse_input_device,
    parse_participant_id,
    parse_upload_kind,
    removed_and_refused,
    removed_send,
    room_tone_waiting_reason,
    upload_arrival_ns,
)
from podcast_mcp.util.body_limits import (
    BodyTooLarge,
    payload_too_large_response,
    read_body_capped,
    record_upload_max_part_bytes,
)
from podcast_mcp.util.coded_error import CodedKeyError, CodedPermissionError

log = logging.getLogger(__name__)

UploadKindParam = Annotated[
    Literal["keeper", "room_tone"] | None,
    Query(description="keeper or room_tone"),
]

ClippingParam = Annotated[
    str | None,
    Query(
        max_length=CLIPPING_PARAM_MAX_CHARS,
        description="Segment-relative sample-peak clip spans a-b,c-d in ms; final part only.",
    ),
]
ClippingTruncatedParam = Annotated[
    bool,
    Query(
        description=(
            f"True when the encoder hit its {CLIPPING_MAX_REGIONS}-region cap and later "
            "clipping went unrecorded; needs clipping."
        ),
    ),
]


@dataclass(frozen=True)
class RecordUploadQuery:
    """Shared FastAPI query parameters for host and guest recording chunk uploads."""

    take_index: Annotated[int, Query()]
    segment_index: Annotated[int, Query()]
    part_seq: Annotated[int, Query()]
    sha256: Annotated[str, Query()] = ""
    file_sha256: Annotated[str | None, Query()] = None
    final: Annotated[bool, Query()] = False
    expected_parts: Annotated[int | None, Query(ge=1)] = None
    join_offset_ms: Annotated[int | None, Query()] = None
    clipping: ClippingParam = None
    clipping_truncated: ClippingTruncatedParam = False
    kind: UploadKindParam = None

    def to_part_meta(
        self,
        *,
        session_id: str,
        participant_id: str,
        workspace: ProjectWorkspace | None = None,
        clip_scope: str | None = None,
    ) -> RecordUploadPartMeta:
        """Build part metadata from these query parameters and route auth context."""
        return RecordUploadPartMeta(
            session_id=session_id,
            participant_id=participant_id,
            take_index=self.take_index,
            segment_index=self.segment_index,
            part_seq=self.part_seq,
            sha256=self.sha256,
            file_sha256=self.file_sha256,
            final=self.final,
            expected_parts=self.expected_parts,
            join_offset_ms=self.join_offset_ms,
            workspace=workspace,
            clip_scope=clip_scope,
            kind=self.kind,
            clipping=self.clipping,
            clipping_truncated=self.clipping_truncated,
        )


@dataclass(frozen=True)
class RecordUploadPartMeta:
    """Validated metadata for one recording upload part (HTTP or direct-commit)."""

    session_id: str
    participant_id: str
    take_index: int
    segment_index: int
    part_seq: int
    sha256: str
    file_sha256: str | None
    final: bool
    expected_parts: int | None = None
    join_offset_ms: int | None = None
    workspace: ProjectWorkspace | None = None
    clip_scope: str | None = None
    kind: str | None = None
    clipping: str | None = None
    clipping_truncated: bool = False
    input_device: str | None = None
    removed_cut: RemovedCut | None = None


async def status_arrival() -> int:
    """Capture before worker dispatch. No client input or room lookup."""
    return upload_arrival_ns()


class RecordExclusionResponse(BaseModel):
    """Confirmed no-audio index, never a file acknowledgement."""

    excluded: Literal[True]


def record_upload_body_limit(kind: str | None) -> int:
    part_max = record_upload_max_part_bytes()
    if parse_upload_kind(kind) == UPLOAD_KIND_ROOM_TONE:
        return min(part_max, ROOM_TONE_MAX_PCM_BYTES)
    return part_max


def guest_upload_ctx(
    token: str,
) -> tuple[RecordUploadService, RecordSessionService, str, str, ProjectWorkspace]:
    row = lookup_share(token, kind=SHARE_KIND_RECORD)
    caps = row.get("capabilities")
    if not (has_capability(caps, CAP_JOIN) or has_capability(caps, CAP_RECOVER)):
        raise CodedPermissionError("join capability required", code="record_join_required")
    _, ws = open_share_workspace(token, kind=SHARE_KIND_RECORD)
    session_id = str(row.get("session_id") or "")
    if not session_id:
        raise CodedKeyError("no active record room", code="record_room_not_found")
    return (
        RecordUploadService(ws.project),
        RecordSessionService(ws.project, session_id=session_id),
        session_id,
        share_id_of(row),
        ws,
    )


def is_recovery_upload_token(token: str) -> tuple[bool, str | None]:
    row = lookup_share(token, kind=SHARE_KIND_RECORD)
    caps = row.get("capabilities")
    if has_capability(caps, CAP_JOIN):
        return False, None
    if has_capability(caps, CAP_RECOVER):
        bound = row.get("participant_id")
        return True, (None if bound is None else str(bound))
    raise CodedPermissionError("join capability required", code="record_join_required")


def require_guest_lease(
    svc: RecordSessionService, share_id: str, participant_id: str, lease: str | None
) -> str:
    pid = parse_participant_id(participant_id)
    if not lease or not svc.verify_lease(pid, lease, share_id=share_id):
        raise CodedPermissionError("invalid lease", code="invalid_lease")
    return pid


def require_guest_or_removed_sender(
    svc: RecordSessionService, share_id: str, participant_id: str, lease: str | None
) -> tuple[str, RemovedSend | None]:
    """A live lease, or a removed guest's send."""
    pid = parse_participant_id(participant_id)
    if lease and svc.verify_lease(pid, lease, share_id=share_id):
        return pid, None
    send = removed_send(svc, pid, lease, share_id=share_id) if lease else None
    if send is None:
        if lease and removed_and_refused(svc, pid, lease, share_id=share_id):
            raise CodedPermissionError(
                "the host accepts no more recordings from this person",
                code="record_removed_refused",
            )
        raise CodedPermissionError("invalid lease", code="invalid_lease")
    return pid, send


def require_recovery_participant(
    ws: ProjectWorkspace,
    session_id: str,
    bound_participant_id: str | None,
    participant_id: str,
) -> str:
    pid = parse_participant_id(participant_id)
    if not bound_participant_id or pid != bound_participant_id:
        raise CodedPermissionError(
            "participant does not match recovery link",
            code="record_recovery_participant_mismatch",
        )
    state = load_session_recovery_state(ws.project, session_id)
    if state is None:
        raise CodedPermissionError(
            "recovery session metadata unavailable",
            code="record_recovery_forbidden",
        )
    snap, _choices = state
    person = find_participant(snap, pid)
    if person is None or person.removed or person.role not in RECORDED_ROLES:
        raise CodedPermissionError(
            "participant is not allowed to recover audio",
            code="record_recovery_forbidden",
        )
    return pid


def require_recovery_upload_consent(
    ws: ProjectWorkspace,
    session_id: str,
    pid: str,
    kind: str | None,
    take_index: int,
) -> None:
    state = load_session_recovery_state(ws.project, session_id)
    if state is None:
        raise CodedPermissionError("consent required", code="record_consent_required")
    snap, _choices = state
    parsed = parse_upload_kind(kind)
    scoped_take = None if parsed == UPLOAD_KIND_ROOM_TONE else take_index
    if not guest_upload_consented(snap, pid, take_index=scoped_take):
        raise CodedPermissionError("consent required", code="record_consent_required")


def require_guest_upload_consent(
    svc: RecordSessionService, pid: str, kind: str | None, take_index: int
) -> None:
    parsed = parse_upload_kind(kind)
    scoped_take = None if parsed == UPLOAD_KIND_ROOM_TONE else take_index
    if not svc.upload_consented(pid, take_index=scoped_take):
        raise CodedPermissionError("consent required", code="record_consent_required")


def authorize_guest_record_upload(
    *,
    token: str,
    participant_id: str,
    lease: str | None,
    kind: str | None,
    take_index: int,
) -> tuple[ProjectWorkspace, str, str, Callable[[], RemovedCut | None]]:
    """Verify guest or recovery upload auth/consent and return a re-check callback.

    The callback returns the take's cut for a removed guest, else None.
    """
    is_recovery, bound_pid = is_recovery_upload_token(token)
    _uploader, session, session_id, share_id, ws = guest_upload_ctx(token)
    if is_recovery:
        pid = require_recovery_participant(ws, session_id, bound_pid, participant_id)
        require_recovery_upload_consent(ws, session_id, pid, kind, take_index)

        def _before_recovery_ingest() -> RemovedCut | None:
            still_recovery, current_bound = is_recovery_upload_token(token)
            if not still_recovery:
                raise CodedPermissionError(
                    "invalid recovery token", code="record_recovery_forbidden"
                )
            require_recovery_participant(ws, session_id, current_bound, participant_id)
            require_recovery_upload_consent(ws, session_id, pid, kind, take_index)
            return None

        return ws, session_id, pid, _before_recovery_ingest

    def _before_guest_ingest() -> RemovedCut | None:
        sender, send = require_guest_or_removed_sender(session, share_id, participant_id, lease)
        if send is None:
            require_guest_upload_consent(session, sender, kind, take_index)
            return None
        cut = send.limits.get(take_index)
        if cut is None or parse_upload_kind(kind) == UPLOAD_KIND_ROOM_TONE:
            raise CodedPermissionError("consent required", code="record_consent_required")
        return cut

    _before_guest_ingest()
    return ws, session_id, parse_participant_id(participant_id), _before_guest_ingest


async def _land_after_ack(
    uploader: RecordUploadService,
    *,
    meta: RecordUploadPartMeta,
    parsed_kind: str,
    result: dict[str, Any],
) -> None:
    assert meta.workspace is not None
    room_tone = parsed_kind == UPLOAD_KIND_ROOM_TONE
    key = (
        meta.session_id,
        ROOM_TONE_TAKE_INDEX if room_tone else meta.take_index,
        meta.participant_id,
        ROOM_TONE_SEGMENT_INDEX if room_tone else meta.segment_index,
    )
    outcome = await asyncio.to_thread(
        land_acked, meta.workspace, uploader, key, meta.file_sha256, parsed_kind
    )
    result["landed"] = isinstance(outcome, Landed)
    result["land_failed"] = isinstance(outcome, LandFailed)
    if isinstance(outcome, Landed):
        clips = list(outcome.clips)
    else:
        if outcome.reason is not None:
            result["land_conflict_reason"] = outcome.reason
        if outcome.clips is None:
            return
        clips = list(outcome.clips)
    if meta.clip_scope is not None:
        clips = [clip for clip in clips if clip.get("participant_id") == meta.clip_scope]
    if meta.removed_cut is None:
        result["clips"] = clips


async def finalize_record_upload_part_ack(
    uploader: RecordUploadService,
    *,
    meta: RecordUploadPartMeta,
    ack: Mapping[str, Any],
) -> dict[str, Any]:
    """Trigger timeline landing when a committed part newly ACKs or rearms a segment."""
    parsed_kind = parse_upload_kind(meta.kind)
    result: dict[str, Any] = dict(ack)
    if (result.get("newly_acked") or result.get("rearmed")) and meta.workspace is not None:
        await _land_after_ack(uploader, meta=meta, parsed_kind=parsed_kind, result=result)
    elif meta.final and parsed_kind == UPLOAD_KIND_ROOM_TONE:
        reason = room_tone_waiting_reason(
            uploader, meta.session_id, meta.participant_id, meta.file_sha256, parsed_kind
        )
        if reason is not None:
            result["land_conflict_reason"] = reason
    return result


async def complete_record_upload_part_file(
    uploader: RecordUploadService,
    *,
    meta: RecordUploadPartMeta,
    part_path: Path | None,
    byte_length: int | None = None,
    consume_staged: bool = False,
    digest_verified: bool = False,
) -> dict[str, Any]:
    """Ingest a verified part file on disk and trigger timeline landing when newly ACKed."""
    parsed_kind = parse_upload_kind(meta.kind)
    input_device = (
        meta.input_device if meta.input_device and parsed_kind == UPLOAD_KIND_ROOM_TONE else None
    )
    spec = StreamedPartSpec(
        session_id=meta.session_id,
        take_index=meta.take_index,
        participant_id=meta.participant_id,
        segment_index=meta.segment_index,
        part_seq=meta.part_seq,
        digest=meta.sha256,
        file_sha256=meta.file_sha256,
        final=meta.final,
        expected_parts=meta.expected_parts,
        join_offset_ms=meta.join_offset_ms,
        kind=parsed_kind,
        clipping=meta.clipping,
        clipping_truncated=meta.clipping_truncated,
        input_device=input_device,
    )
    ack = await asyncio.to_thread(
        ingest_part_from_file,
        uploader,
        spec,
        part_path=part_path,
        byte_length=byte_length,
        consume_staged=consume_staged,
        digest_verified=digest_verified,
    )
    return await finalize_record_upload_part_ack(uploader, meta=meta, ack=ack)


async def complete_record_upload_part(
    uploader: RecordUploadService,
    *,
    meta: RecordUploadPartMeta,
    data: bytes,
) -> dict[str, Any]:
    """Ingest verified part bytes and trigger automatic timeline landing when newly ACKed."""
    parsed_kind = parse_upload_kind(meta.kind)
    options = UploadPartOptions(
        expected_parts=meta.expected_parts,
        join_offset_ms=meta.join_offset_ms,
        kind=parsed_kind,
        clipping=meta.clipping,
        clipping_truncated=meta.clipping_truncated,
        input_device=meta.input_device if parsed_kind == UPLOAD_KIND_ROOM_TONE else None,
        removed_cut=meta.removed_cut,
    )
    ack = await asyncio.to_thread(
        uploader.ingest_part,
        session_id=meta.session_id,
        take_index=meta.take_index,
        participant_id=meta.participant_id,
        segment_index=meta.segment_index,
        part_seq=meta.part_seq,
        data=data,
        digest=meta.sha256,
        file_sha256=meta.file_sha256,
        final=meta.final,
        options=options,
    )
    return await finalize_record_upload_part_ack(uploader, meta=meta, ack=ack)


async def ingest_record_upload_request(
    request: Request,
    uploader: RecordUploadService,
    *,
    meta: RecordUploadPartMeta,
    before_ingest: Callable[[], RemovedCut | None] | None = None,
) -> dict[str, Any] | JSONResponse:
    """Read one part's capped body and ingest it; ``input_device`` comes from the request."""
    parsed_kind = parse_upload_kind(meta.kind)
    limit = record_upload_body_limit(parsed_kind)
    try:
        data = await read_body_capped(request, limit)
    except BodyTooLarge as exc:
        return payload_too_large_response(exc.limit)
    if before_ingest is not None:
        # Re-check authorization after the (possibly slow) body read so a
        # consent change or removal that landed mid-upload applies to this part.
        meta = replace(meta, removed_cut=before_ingest())
    return await complete_record_upload_part(
        uploader,
        meta=replace(
            meta,
            kind=parsed_kind,
            input_device=parse_input_device(request.query_params.get("input_device")),
        ),
        data=data,
    )
