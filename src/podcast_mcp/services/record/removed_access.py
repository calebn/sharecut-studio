"""Whether a saved lease still lets a removed guest send their recording (#6521)."""

from __future__ import annotations

from podcast_mcp.services.record import room_clock
from podcast_mcp.services.record.service import RecordSessionService
from podcast_mcp.services.record.state import (
    HOST_PARTICIPANT_ID,
    REMOVED_SEND_MS,
    RemovedSend,
    RemovedTakeTiming,
    TakeState,
    find_participant,
    finished_pauses,
    removed_send_limits,
)
from podcast_mcp.services.record.upload import RecordUploadService
from podcast_mcp.services.record.upload_verified import refused_people
from podcast_mcp.util.workspace_admission import operation


def removed_and_refused(
    room: RecordSessionService, participant_id: str, lease: str, *, share_id: str
) -> bool:
    """Whether this lease is a removed guest's whom the host accepts no more recordings from.

    It opens nothing: it only lets the upload routes say so to that guest.
    """
    with operation(room._workspace):
        if not room._participants.matches(
            participant_id, lease, share_id=share_id, session_id=room.session_id
        ):
            return False
        if not room.participant_removed(participant_id):
            return False
    uploader = RecordUploadService(room.project)
    return participant_id in refused_people(uploader, room.session_id)


def _timing(take: TakeState, participant_id: str, removed_at: int) -> RemovedTakeTiming:
    def cutoff(time: int | None, limit: int) -> int:
        return limit if time is None else min(limit, time)

    # Upload budgets can include rounding slack. Only the actual recording
    # boundaries can authorize pending microphone samples.
    end = cutoff(take.stopped_wall_ms, removed_at)
    return {
        "session_start_wall_ms": take.session_start_wall_ms,
        "stopped_wall_ms": end,
        "pauses": [
            {
                "seq": pause.seq,
                "pause_wall_ms": pause.pause_wall_ms,
                "resume_wall_ms": cutoff(pause.resume_wall_ms, end),
            }
            for pause in take.pauses
            if pause.pause_wall_ms < end
        ],
        "consent_windows": {
            participant_id: [
                {
                    "start_wall_ms": window.start_wall_ms,
                    "end_wall_ms": cutoff(window.end_wall_ms, end),
                }
                for window in take.consent_windows[participant_id]
                if window.start_wall_ms < end
            ]
        },
    }


def removed_send(
    room: RecordSessionService, participant_id: str, lease: str, *, share_id: str
) -> RemovedSend | None:
    """What a removed guest may still upload, or None. For the upload helpers only."""
    if participant_id == HOST_PARTICIPANT_ID:
        return None
    with operation(room._workspace):
        if not room._participants.matches(
            participant_id, lease, share_id=share_id, session_id=room.session_id
        ):
            return None
        snap = room._model()
    limits = removed_send_limits(snap, participant_id, now_wall_ms=room_clock.now_ms(room._hub_key))
    if not limits:
        return None
    uploader = RecordUploadService(room.project)
    if participant_id in refused_people(uploader, room.session_id):
        return None
    discarded = uploader.tombstoned_takes(room.session_id)
    takes = {index: limit for index, limit in limits.items() if index not in discarded}
    person = find_participant(snap, participant_id)
    if not takes or person is None or person.removed_wall_ms is None:
        return None
    removed_at = person.removed_wall_ms
    pauses = {
        take.take_index: finished_pauses(take, before_wall_ms=removed_at)
        for take in snap.takes
        if take.take_index in takes
    }
    timing = {
        take.take_index: _timing(take, participant_id, removed_at)
        for take in snap.takes
        if take.take_index in takes
    }
    return RemovedSend(removed_at + REMOVED_SEND_MS, takes, pauses, frozenset(discarded), timing)
