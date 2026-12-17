"""What a record session's list says about each participant's room-tone bed."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from typing_extensions import TypedDict

from podcast_mcp.services.record.upload import (
    ROOM_TONE_HELD_REASON,
    ROOM_TONE_KEPT_REASON,
    RecordUploadService,
)

log = logging.getLogger(__name__)


class RoomToneSummary(TypedDict):
    state: Literal["sending", "saved", "failed", "ask", "kept"]
    track_id: str | None


def session_upload_facts(
    uploader: RecordUploadService, session_id: str
) -> tuple[set[int], list[dict[str, Any]], list[dict[str, Any]]]:
    """The session's tombstoned takes, keeper segments and room-tone rows; empty when unreadable."""
    try:
        tombstones = uploader.tombstoned_takes(session_id)
        segments = uploader.status(session_id=session_id)["segments"]
    except Exception:
        log.debug("Could not read upload status for record session %s", session_id, exc_info=True)
        return set(), [], []
    try:
        room_tone = uploader.room_tone_status(session_id=session_id)
    except Exception:
        log.debug("Could not read room tone for record session %s", session_id, exc_info=True)
        room_tone = []
    return tombstones, segments, room_tone


def room_tone_summary(row: Mapping[str, Any], track_id: str | None) -> RoomToneSummary | None:
    """A kept bed's state for the host: ``saved`` once landed, ``ask`` while the host chooses."""
    if not row.get("file_ack"):
        return None
    reason = row.get("land_conflict_reason")
    state: Literal["sending", "saved", "failed", "ask", "kept"] = (
        "saved"
        if row.get("landed")
        else "kept"
        if reason == ROOM_TONE_KEPT_REASON
        else "ask"
        if reason == ROOM_TONE_HELD_REASON
        else "failed"
        if row.get("land_failed")
        else "sending"
    )
    return {"state": state, "track_id": track_id}


def with_room_tone(
    people: Sequence[dict[str, Any]], rows: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    by_person = {str(row["participant_id"]): row for row in rows}
    return [
        dict(
            person,
            room_tone=room_tone_summary(by_person[person["participant_id"]], person["track_id"])
            if person["participant_id"] in by_person
            else None,
        )
        for person in people
    ]
