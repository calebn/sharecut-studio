"""The project's state as the pickup verdict's ``HostFacts``.

A refusal deletes the remote copy, so anything unreadable raises and nothing is assumed.
"""

from __future__ import annotations

from typing import Protocol

from podcast_mcp.engines.guest_inbox_capability import InboxCapability, Revocation
from podcast_mcp.engines.guest_inbox_pickup import HostFacts, SegmentKey
from podcast_mcp.engines.guest_inbox_wire import ROOM_TONE_TAKE_INDEX, CapabilityId
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record.sessions import (
    load_session_recovery_state,
    saved_session_snapshot,
    session_summaries_readable,
)
from podcast_mcp.services.record.state import RecordSnapshot, find_participant
from podcast_mcp.services.record.upload import RecordUploadService
from podcast_mcp.services.record.upload_verified import stored_segment
from podcast_mcp.util.coded_error import CodedError


class FactsUnreadable(CodedError, RuntimeError):
    code = "inbox_facts_unreadable"


class HostInboxRevocations(Protocol):
    """The host's revocation outbox (slice 2)."""

    def for_capability(self, capability_id: CapabilityId) -> tuple[Revocation, ...]: ...


def session_state(project: EpisodeProject, session_id: str) -> RecordSnapshot | None:
    """The session's snapshot, None when this project has no such session."""
    if not session_summaries_readable(project):
        raise FactsUnreadable("the record session summaries cannot be read")
    state = load_session_recovery_state(project, session_id)
    # The room store answers an unknown id with an empty lobby, which hides the summary.
    if state is not None and (state[0].takes or state[0].participants):
        return state[0]
    return saved_session_snapshot(project, session_id)


def load_facts(
    project: EpisodeProject,
    uploader: RecordUploadService,
    revocations: HostInboxRevocations,
    capability_id: CapabilityId,
    capability: InboxCapability | None,
    key: SegmentKey,
) -> HostFacts:
    """Facts about the one segment *key* an envelope names.

    A session without that person, or without that keeper take, counts as unknown, so the
    verdict asks the host instead of reading it as missing consent.
    """
    session_id, take_index, participant_id, _segment = key
    snap = session_state(project, session_id)
    person = None if snap is None else find_participant(snap, participant_id)
    takes = () if snap is None else tuple(snap.takes)
    tombstoned = uploader.tombstoned_takes(session_id)
    consented_takes = {
        take.take_index for take in takes if participant_id in take.consented_participant_ids
    }
    room_tone = take_index == ROOM_TONE_TAKE_INDEX
    if room_tone and consented_takes - tombstoned:
        consented_takes.add(ROOM_TONE_TAKE_INDEX)
    known = person is not None and (room_tone or any(t.take_index == take_index for t in takes))
    stored = stored_segment(uploader, key)
    return HostFacts(
        capability=capability,
        known_sessions=frozenset({session_id} if known else ()),
        removed_participants=frozenset(
            () if snap is None else (p.participant_id for p in snap.participants if p.removed)
        ),
        tombstoned_takes=frozenset((session_id, take) for take in tombstoned),
        consented=frozenset((session_id, take, participant_id) for take in consented_takes),
        revocations=revocations.for_capability(capability_id),
        stored={} if stored is None else {key: stored},
    )
