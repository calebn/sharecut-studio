"""The host accepts no more recordings from a removed guest (#6521).

One person in one session, and final. What is in the episode stays, and so does a complete file
the direct route stored, whose page may already have let go of the local copy. The guest's own
copy is untouched, since only a Saved proof releases it. Camera video already sent can still be
added. Room tone already stored lands only beside a take of theirs that is kept, so with none it
stays on disk unused. It is not deleted: a complete take file already sent can still land, and the
room tone with it.
"""

from __future__ import annotations

import logging

from typing_extensions import TypedDict

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record.inbox.facts import session_state
from podcast_mcp.services.record.landing_lock import room_land_lock
from podcast_mcp.services.record.state import find_participant
from podcast_mcp.services.record.upload import (
    RecordUploadService,
    parse_participant_id,
    parse_session_id,
)
from podcast_mcp.services.record.upload_verified import discard_held
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError
from podcast_mcp.util.workspace_admission import operation, project_ref

log = logging.getLogger(__name__)


class RefusedAudio(TypedDict):
    session_id: str
    participant_id: str
    refused: bool


def refuse_removed_audio(
    project: EpisodeProject, session_id: str, participant_id: str
) -> RefusedAudio:
    """Accept no more audio from this removed person of this session, in any room state.

    Raises ``CodedKeyError`` for an unknown session or person, ``CodedValueError`` for someone
    who was not removed, and ``LandBusyError`` while the room is landing; none writes anything.
    """
    sid = parse_session_id(session_id)
    pid = parse_participant_id(participant_id)
    snap = session_state(project, sid)
    if snap is None:
        raise CodedKeyError("unknown recording session", code="record_session_not_found")
    person = find_participant(snap, pid)
    if person is None:
        raise CodedKeyError("no such person in this session", code="record_participant_not_found")
    if not person.removed:
        raise CodedValueError(
            "only someone removed from the room can be refused",
            code="record_participant_not_removed",
        )
    with operation(project_ref(project)), room_land_lock(project.workspace_path(), sid):
        uploader = RecordUploadService(project)
        uploader._store.refuse_person(sid, pid)
        # The refusal stands from here: a copy left behind goes at the next pickup pass.
        try:
            for envelope in uploader._store.held_envelopes_of(sid, pid):
                discard_held(uploader, envelope)
        except Exception as exc:
            log.warning("could not delete a refused recording yet (%s)", type(exc).__name__)
    return {"session_id": sid, "participant_id": pid, "refused": True}
