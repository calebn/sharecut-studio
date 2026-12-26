"""What a record session's list says about each participant's room-tone bed."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from typing_extensions import TypedDict

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record.landing_room_tone import is_session_bed
from podcast_mcp.services.record.upload import (
    ROOM_TONE_HELD_REASON,
    ROOM_TONE_KEPT_REASON,
    RecordUploadService,
)
from podcast_mcp.services.record.upload_marks import InboxSegment
from podcast_mcp.services.record.upload_verified import refused_people

log = logging.getLogger(__name__)


RoomToneHostState = Literal["held", "sending", "saved", "failed", "ask", "kept"]


class RoomToneSummary(TypedDict):
    state: RoomToneHostState
    track_id: str | None


def session_upload_facts(
    uploader: RecordUploadService, session_id: str
) -> tuple[set[int], list[dict[str, Any]], list[dict[str, Any]], list[InboxSegment]]:
    """The session's tombstoned takes, keeper segments, room-tone rows and inbox notes; empty
    when unreadable.

    A held row (see ``LandMarks.held_segments``), keeper or room tone, is marked ``held`` here
    only, so the upload-status bodies never carry it.
    """
    try:
        tombstones = uploader.tombstoned_takes(session_id)
        segments = uploader.status(session_id=session_id)["segments"]
        held = uploader._store.held_segments(session_id)
        noted = uploader._store.inbox_segments(session_id)
        for row in segments:
            key = (int(row["take_index"]), str(row["participant_id"]), int(row["segment_index"]))
            if key in held:
                row["held"] = True
    except Exception:
        log.debug("Could not read upload status for record session %s", session_id, exc_info=True)
        return set(), [], [], []
    try:
        room_tone = uploader.room_tone_status(session_id=session_id)
    except Exception:
        log.debug("Could not read room tone for record session %s", session_id, exc_info=True)
        room_tone = []
    for row in room_tone:
        key = (int(row["take_index"]), str(row["participant_id"]), int(row["segment_index"]))
        if key in held:
            row["held"] = True
    return tombstones, segments, room_tone, noted


def session_refused_people(uploader: RecordUploadService, session_id: str) -> frozenset[str]:
    """The people whose audio the host refused; empty when unreadable."""
    try:
        return frozenset(refused_people(uploader, session_id))
    except Exception:
        log.debug("Could not read refusals for record session %s", session_id, exc_info=True)
        return frozenset()


def _another_bed_holds(
    project: EpisodeProject | None, track_id: str | None, session_id: str, participant_id: str
) -> bool:
    track = project.track_by_id(track_id) if project is not None and track_id else None
    return (
        track is not None
        and track.room_tone is not None
        and track.room_tone_origin is None
        and not is_session_bed(track.room_tone.path, session_id, participant_id)
    )


def room_tone_summary(
    row: Mapping[str, Any],
    track_id: str | None,
    *,
    project: EpisodeProject | None = None,
    session_id: str | None = None,
) -> RoomToneSummary | None:
    """A kept bed's state for the host: ``saved`` once on the track, ``ask`` while the host chooses.

    ``held`` is a guest inbox file that is stored but has not landed; it beats every other state.
    """
    if row.get("held"):
        return {"state": "held", "track_id": track_id}
    if not row.get("file_ack"):
        return None
    reason = row.get("land_conflict_reason")
    landed_elsewhere = bool(row.get("landed")) and _another_bed_holds(
        project, track_id, session_id or "", str(row.get("participant_id", ""))
    )
    state: RoomToneHostState = (
        "kept"
        if landed_elsewhere
        else "saved"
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
    people: Sequence[dict[str, Any]],
    rows: Sequence[Mapping[str, Any]],
    project: EpisodeProject,
    session_id: str,
) -> list[dict[str, Any]]:
    by_person = {str(row["participant_id"]): row for row in rows}
    return [
        dict(
            person,
            room_tone=room_tone_summary(
                by_person[person["participant_id"]],
                person["track_id"],
                project=project,
                session_id=session_id,
            )
            if person["participant_id"] in by_person
            else None,
        )
        for person in people
    ]
