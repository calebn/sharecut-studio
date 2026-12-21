"""Shared guest/host record keeper ingest and guest upload auth helpers."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Query, Request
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
    CONFLICT_SUGGESTION_CLOSED,
    RECORDED_ROLES,
    ROOM_TONE_MAX_PCM_BYTES,
    ROOM_TONE_SEGMENT_INDEX,
    ROOM_TONE_TAKE_INDEX,
    UPLOAD_KIND_ROOM_TONE,
    RecordLandingError,
    RecordLandingService,
    RecordSessionService,
    RecordUploadService,
    SessionSuggestionClosedError,
    StreamedPartSpec,
    UploadPartExtras,
    find_participant,
    guest_upload_consented,
    ingest_part_from_file,
    load_session_recovery_state,
    parse_input_device,
    parse_participant_id,
    parse_upload_kind,
    room_tone_waits_on_host,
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
) -> tuple[ProjectWorkspace, str, str, Callable[[], None]]:
    """Verify guest or recovery upload auth/consent and return a re-check callback."""
    is_recovery, bound_pid = is_recovery_upload_token(token)
    _uploader, session, session_id, share_id, ws = guest_upload_ctx(token)
    if is_recovery:
        pid = require_recovery_participant(ws, session_id, bound_pid, participant_id)
        require_recovery_upload_consent(ws, session_id, pid, kind, take_index)

        def _before_recovery_ingest() -> None:
            still_recovery, current_bound = is_recovery_upload_token(token)
            if not still_recovery:
                raise CodedPermissionError(
                    "invalid recovery token", code="record_recovery_forbidden"
                )
            require_recovery_participant(ws, session_id, current_bound, participant_id)
            require_recovery_upload_consent(ws, session_id, pid, kind, take_index)

        return ws, session_id, pid, _before_recovery_ingest

    pid = require_guest_lease(session, share_id, participant_id, lease)
    require_guest_upload_consent(session, pid, kind, take_index)

    def _before_guest_ingest() -> None:
        require_guest_lease(session, share_id, participant_id, lease)
        require_guest_upload_consent(session, pid, kind, take_index)

    return ws, session_id, pid, _before_guest_ingest


def _waiting_reason(
    uploader: RecordUploadService,
    *,
    meta: RecordUploadPartMeta,
    parsed_kind: str,
) -> str | None:
    """The host-wait reason on this upload's current room-tone row, else None."""
    if parsed_kind != UPLOAD_KIND_ROOM_TONE:
        return None
    row = next(
        iter(
            uploader.room_tone_status(
                session_id=meta.session_id, participant_id=meta.participant_id
            )
        ),
        None,
    )
    if (
        row is None
        or row.get("file_sha256") != meta.file_sha256
        or not room_tone_waits_on_host(row)
    ):
        return None
    return str(row["land_conflict_reason"])


def _report_failed(
    uploader: RecordUploadService,
    *,
    meta: RecordUploadPartMeta,
    parsed_kind: str,
    result: dict[str, Any],
    reason: str | None,
) -> None:
    waiting = _waiting_reason(uploader, meta=meta, parsed_kind=parsed_kind)
    result["landed"] = False
    result["land_failed"] = waiting is None
    reason = waiting or reason
    if reason is not None:
        result["land_conflict_reason"] = reason


async def _land_after_ack(
    uploader: RecordUploadService,
    *,
    meta: RecordUploadPartMeta,
    parsed_kind: str,
    result: dict[str, Any],
) -> None:
    workspace = meta.workspace
    assert workspace is not None
    status_take = ROOM_TONE_TAKE_INDEX if parsed_kind == UPLOAD_KIND_ROOM_TONE else meta.take_index
    status_segment = (
        ROOM_TONE_SEGMENT_INDEX if parsed_kind == UPLOAD_KIND_ROOM_TONE else meta.segment_index
    )
    try:
        landing = RecordLandingService(workspace, session_id=meta.session_id)
        landed = await asyncio.to_thread(landing.land)
        status_rows = (
            uploader.room_tone_status(session_id=meta.session_id)
            if parsed_kind == UPLOAD_KIND_ROOM_TONE
            else uploader.status(session_id=meta.session_id)["segments"]
        )
        current = next(
            (
                row
                for row in status_rows
                if int(row["take_index"]) == status_take
                and str(row["participant_id"]) == meta.participant_id
                and int(row["segment_index"]) == status_segment
            ),
            None,
        )
        current_generation = bool(current and current.get("file_sha256") == meta.file_sha256)
        confirmed = bool(current_generation and current and current.get("landed"))
        marked = bool(current and current.get("land_failed"))
        waits = (
            not confirmed
            and current_generation
            and not marked
            and parsed_kind == UPLOAD_KIND_ROOM_TONE
            and (
                landing.room_tone_waits_for_first_take()
                or bool(current and room_tone_waits_on_host(current))
            )
        )
        if not confirmed and current_generation and not marked and not waits:
            uploader.mark_land_failed(
                session_id=meta.session_id,
                take_index=status_take,
                participant_id=meta.participant_id,
                segment_index=status_segment,
                expected_sha256=meta.file_sha256,
            )
        result["landed"] = confirmed
        result["land_failed"] = not confirmed and not waits
        if not confirmed and current and current.get("land_conflict_reason"):
            result["land_conflict_reason"] = str(current["land_conflict_reason"])
        clips = list(landed.get("clips") or [])
        if meta.clip_scope is not None:
            clips = [clip for clip in clips if clip.get("participant_id") == meta.clip_scope]
        result["clips"] = clips
    except (RecordLandingError, FileNotFoundError) as exc:
        log.warning("record land after ack skipped: %s", exc)
        reason = (
            CONFLICT_SUGGESTION_CLOSED if isinstance(exc, SessionSuggestionClosedError) else None
        )
        uploader.mark_land_failed(
            session_id=meta.session_id,
            take_index=status_take,
            participant_id=meta.participant_id,
            segment_index=status_segment,
            expected_sha256=meta.file_sha256,
            reason=reason,
        )
        _report_failed(uploader, meta=meta, parsed_kind=parsed_kind, result=result, reason=reason)
    except Exception:
        log.exception("record land after ack failed")
        uploader.mark_land_failed(
            session_id=meta.session_id,
            take_index=status_take,
            participant_id=meta.participant_id,
            segment_index=status_segment,
            expected_sha256=meta.file_sha256,
        )
        _report_failed(uploader, meta=meta, parsed_kind=parsed_kind, result=result, reason=None)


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
        reason = _waiting_reason(uploader, meta=meta, parsed_kind=parsed_kind)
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
    extras: UploadPartExtras = {}
    if meta.input_device and parsed_kind == UPLOAD_KIND_ROOM_TONE:
        extras["input_device"] = meta.input_device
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
        expected_parts=meta.expected_parts,
        join_offset_ms=meta.join_offset_ms,
        kind=parsed_kind,
        clipping=meta.clipping,
        clipping_truncated=meta.clipping_truncated,
        **extras,
    )
    return await finalize_record_upload_part_ack(uploader, meta=meta, ack=ack)


async def ingest_record_upload_request(
    request: Request,
    uploader: RecordUploadService,
    *,
    session_id: str,
    participant_id: str,
    take_index: int,
    segment_index: int,
    part_seq: int,
    sha256: str,
    file_sha256: str | None,
    final: bool,
    expected_parts: int | None = None,
    join_offset_ms: int | None = None,
    workspace: ProjectWorkspace | None = None,
    clip_scope: str | None = None,
    kind: str | None = None,
    clipping: str | None = None,
    clipping_truncated: bool = False,
    before_ingest: Callable[[], None] | None = None,
) -> dict[str, Any] | JSONResponse:
    parsed_kind = parse_upload_kind(kind)
    limit = record_upload_body_limit(parsed_kind)
    try:
        data = await read_body_capped(request, limit)
    except BodyTooLarge as exc:
        return payload_too_large_response(exc.limit)
    if before_ingest is not None:
        # Re-check authorization after the (possibly slow) body read so a
        # consent change that landed mid-upload stops this part.
        before_ingest()
    return await complete_record_upload_part(
        uploader,
        meta=RecordUploadPartMeta(
            session_id=session_id,
            participant_id=participant_id,
            take_index=take_index,
            segment_index=segment_index,
            part_seq=part_seq,
            sha256=sha256,
            file_sha256=file_sha256,
            final=final,
            expected_parts=expected_parts,
            join_offset_ms=join_offset_ms,
            workspace=workspace,
            clip_scope=clip_scope,
            kind=parsed_kind,
            clipping=clipping,
            clipping_truncated=clipping_truncated,
            input_device=parse_input_device(request.query_params.get("input_device")),
        ),
        data=data,
    )
