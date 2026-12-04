"""Shared guest/host record keeper ingest (auth wrappers stay in their routes)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import Query, Request
from starlette.responses import JSONResponse

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.record import (
    CLIPPING_MAX_REGIONS,
    CLIPPING_PARAM_MAX_CHARS,
    CONFLICT_SUGGESTION_CLOSED,
    ROOM_TONE_MAX_PCM_BYTES,
    ROOM_TONE_SEGMENT_INDEX,
    ROOM_TONE_TAKE_INDEX,
    UPLOAD_KIND_ROOM_TONE,
    RecordLandingError,
    RecordLandingService,
    RecordUploadService,
    SessionSuggestionClosedError,
    parse_upload_kind,
)
from podcast_mcp.util.body_limits import (
    BodyTooLarge,
    payload_too_large_response,
    read_body_capped,
    record_upload_max_part_bytes,
)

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


def record_upload_body_limit(kind: str | None) -> int:
    part_max = record_upload_max_part_bytes()
    if parse_upload_kind(kind) == UPLOAD_KIND_ROOM_TONE:
        return min(part_max, ROOM_TONE_MAX_PCM_BYTES)
    return part_max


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
    ack = await asyncio.to_thread(
        uploader.ingest_part,
        session_id=session_id,
        take_index=take_index,
        participant_id=participant_id,
        segment_index=segment_index,
        part_seq=part_seq,
        data=data,
        digest=sha256,
        file_sha256=file_sha256,
        final=final,
        expected_parts=expected_parts,
        join_offset_ms=join_offset_ms,
        kind=parsed_kind,
        clipping=clipping,
        clipping_truncated=clipping_truncated,
    )
    result: dict[str, Any] = dict(ack)
    if result.get("newly_acked") and workspace is not None:
        status_take = ROOM_TONE_TAKE_INDEX if parsed_kind == UPLOAD_KIND_ROOM_TONE else take_index
        status_segment = (
            ROOM_TONE_SEGMENT_INDEX if parsed_kind == UPLOAD_KIND_ROOM_TONE else segment_index
        )
        try:
            landed = await asyncio.to_thread(
                RecordLandingService(workspace, session_id=session_id).land
            )
            status_rows = (
                uploader.room_tone_status(session_id=session_id)
                if parsed_kind == UPLOAD_KIND_ROOM_TONE
                else uploader.status(session_id=session_id)["segments"]
            )
            current = next(
                (
                    row
                    for row in status_rows
                    if int(row["take_index"]) == status_take
                    and str(row["participant_id"]) == participant_id
                    and int(row["segment_index"]) == status_segment
                ),
                None,
            )
            current_generation = bool(current and current.get("file_sha256") == file_sha256)
            confirmed = bool(current_generation and current and current.get("landed"))
            if (
                not confirmed
                and current_generation
                and not (current and current.get("land_failed"))
            ):
                uploader.mark_land_failed(
                    session_id=session_id,
                    take_index=status_take,
                    participant_id=participant_id,
                    segment_index=status_segment,
                    expected_sha256=file_sha256,
                )
            result["landed"] = confirmed
            result["land_failed"] = not confirmed
            if not confirmed and current and current.get("land_conflict_reason"):
                result["land_conflict_reason"] = str(current["land_conflict_reason"])
            clips = list(landed.get("clips") or [])
            if clip_scope is not None:
                clips = [clip for clip in clips if clip.get("participant_id") == clip_scope]
            result["clips"] = clips
        except (RecordLandingError, FileNotFoundError) as exc:
            log.warning("record land after ack skipped: %s", exc)
            reason = (
                CONFLICT_SUGGESTION_CLOSED
                if isinstance(exc, SessionSuggestionClosedError)
                else None
            )
            uploader.mark_land_failed(
                session_id=session_id,
                take_index=status_take,
                participant_id=participant_id,
                segment_index=status_segment,
                expected_sha256=file_sha256,
                reason=reason,
            )
            result["landed"] = False
            result["land_failed"] = True
            if reason is not None:
                result["land_conflict_reason"] = reason
        except Exception:
            log.exception("record land after ack failed")
            uploader.mark_land_failed(
                session_id=session_id,
                take_index=status_take,
                participant_id=participant_id,
                segment_index=status_segment,
                expected_sha256=file_sha256,
            )
            result["landed"] = False
            result["land_failed"] = True
    return result
