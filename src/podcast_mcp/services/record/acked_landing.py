"""Land a segment whose whole file is stored, and say what became of it (#5267, #5268)."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from podcast_mcp.engines.guest_inbox_pickup import SegmentKey
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.landing_errors import (
    LandBusyError,
    RecordLandingError,
    SessionSuggestionClosedError,
)
from podcast_mcp.services.record.landing_room_tone import room_tone_waits_on_host
from podcast_mcp.services.record.recovery_results import CONFLICT_SUGGESTION_CLOSED
from podcast_mcp.services.record.upload import UPLOAD_KIND_ROOM_TONE, RecordUploadService

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Landed:
    """On the timeline, or in a staged session suggestion."""

    clips: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True)
class LandWaiting:
    """Room tone held for the host or the first take. ``clips`` is None when the land raised."""

    reason: str | None
    clips: tuple[Mapping[str, Any], ...] | None


@dataclass(frozen=True)
class LandFailed:
    """Not landed. ``busy`` when another process held the room's land lock."""

    reason: str | None
    busy: bool = False
    clips: tuple[Mapping[str, Any], ...] | None = None


LandOutcome = Landed | LandWaiting | LandFailed


def room_tone_waiting_reason(
    uploader: RecordUploadService,
    session_id: str,
    participant_id: str,
    file_sha256: str | None,
    kind: str,
) -> str | None:
    """The host-wait reason on this upload's current room-tone row, else None."""
    if kind != UPLOAD_KIND_ROOM_TONE:
        return None
    row = next(
        iter(uploader.room_tone_status(session_id=session_id, participant_id=participant_id)),
        None,
    )
    if row is None or row.get("file_sha256") != file_sha256 or not room_tone_waits_on_host(row):
        return None
    return str(row["land_conflict_reason"])


def land_acked(
    workspace: ProjectWorkspace,
    uploader: RecordUploadService,
    key: SegmentKey,
    file_sha256: str | None,
    kind: str,
) -> LandOutcome:
    """Land the session of a newly stored file and record a failure on its upload row.

    Never raises for a land that fails.
    """
    session_id, take_index, participant_id, segment_index = key

    def mark_failed(reason: str | None = None) -> None:
        uploader.mark_land_failed(
            session_id=session_id,
            take_index=take_index,
            participant_id=participant_id,
            segment_index=segment_index,
            expected_sha256=file_sha256,
            reason=reason,
        )

    def failed(reason: str | None, *, busy: bool = False) -> LandOutcome:
        waiting = room_tone_waiting_reason(uploader, session_id, participant_id, file_sha256, kind)
        if waiting is not None:
            return LandWaiting(waiting, None)
        return LandFailed(reason, busy=busy)

    try:
        landing = RecordLandingService(workspace, session_id=session_id)
        landing.release = uploader.release
        landed = landing.land()
        rows = (
            uploader.room_tone_status(session_id=session_id)
            if kind == UPLOAD_KIND_ROOM_TONE
            else uploader.status(session_id=session_id)["segments"]
        )
        current = next(
            (
                row
                for row in rows
                if int(row["take_index"]) == take_index
                and str(row["participant_id"]) == participant_id
                and int(row["segment_index"]) == segment_index
            ),
            None,
        )
        current_generation = bool(current and current.get("file_sha256") == file_sha256)
        confirmed = bool(current_generation and current and current.get("landed"))
        marked = bool(current and current.get("land_failed"))
        waits = (
            not confirmed
            and current_generation
            and not marked
            and kind == UPLOAD_KIND_ROOM_TONE
            and (
                landing.room_tone_waits_for_first_take(participant_id)
                or bool(current and room_tone_waits_on_host(current))
            )
        )
        if not confirmed and current_generation and not marked and not waits:
            mark_failed()
        clips = tuple(landed.get("clips") or ())
        if confirmed:
            return Landed(clips)
        reason = None
        if current and current.get("land_conflict_reason"):
            reason = str(current["land_conflict_reason"])
        return LandWaiting(reason, clips) if waits else LandFailed(reason, clips=clips)
    except (RecordLandingError, FileNotFoundError) as exc:
        log.warning("record land after ack skipped: %s", exc)
        reason = (
            CONFLICT_SUGGESTION_CLOSED if isinstance(exc, SessionSuggestionClosedError) else None
        )
        mark_failed(reason)
        return failed(reason, busy=isinstance(exc, LandBusyError))
    except Exception:
        log.exception("record land after ack failed")
        mark_failed()
        return failed(None)
