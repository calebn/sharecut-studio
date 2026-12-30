"""The project's state as the pickup verdict's ``HostFacts``.

A refusal deletes the remote copy, so anything unreadable raises and nothing is assumed.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Protocol

from podcast_mcp.engines.guest_inbox_capability import InboxCapability, Revocation
from podcast_mcp.engines.guest_inbox_pickup import HostFacts, Removal, SegmentKey
from podcast_mcp.engines.guest_inbox_wire import ROOM_TONE_TAKE_INDEX, CapabilityId
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record.sessions import (
    load_session_recovery_state,
    saved_session_snapshot,
    session_summaries_readable,
)
from podcast_mcp.services.record.state import (
    REMOVED_SEND_MS,
    ParticipantState,
    RecordSnapshot,
    RemovedCut,
    find_participant,
    removed_clock_ms,
    removed_send_limits,
)
from podcast_mcp.services.record.upload import RecordUploadService
from podcast_mcp.services.record.upload_verified import refused_people, stored_segment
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
    snapshot = None if state is None else state[0]
    is_empty_lobby = snapshot is not None and not (snapshot.takes or snapshot.participants)
    if snapshot is None or is_empty_lobby:
        return saved_session_snapshot(project, session_id)
    return snapshot


def _removal(
    snap: RecordSnapshot, person: ParticipantState, take_index: int
) -> tuple[Removal, Mapping[int, RemovedCut]]:
    """The removal of *person*, and the takes they had agreed to until then."""
    at_ms = person.removed_wall_ms
    if at_ms is None:
        return Removal(None, None, None), {}
    agreed_until_removal = removed_send_limits(snap, person.participant_id, now_wall_ms=at_ms)
    cut = agreed_until_removal.get(take_index)
    bound = None if cut is None else (cut.end_ms, cut.total_ms)
    # The relay says in wall time when an upload was whole.
    clock_ms = removed_clock_ms(person) or at_ms
    removal = Removal(clock_ms, clock_ms + REMOVED_SEND_MS, bound)
    return removal, agreed_until_removal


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
    removal = None
    if snap is not None and person is not None and person.removed:
        removal, limits = _removal(snap, person, take_index)
        removal = replace(removal, refused=participant_id in refused_people(uploader, session_id))
        consented_takes |= limits.keys()
    room_tone = take_index == ROOM_TONE_TAKE_INDEX
    if room_tone and consented_takes - tombstoned:
        consented_takes.add(ROOM_TONE_TAKE_INDEX)
    known = person is not None and (room_tone or any(t.take_index == take_index for t in takes))
    stored = stored_segment(uploader, key)
    return HostFacts(
        capability=capability,
        known_sessions=frozenset({session_id} if known else ()),
        removal=removal,
        tombstoned_takes=frozenset((session_id, take) for take in tombstoned),
        consented=frozenset((session_id, take, participant_id) for take in consented_takes),
        revocations=revocations.for_capability(capability_id),
        stored={} if stored is None else {key: stored},
    )
