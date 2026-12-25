"""Place what waits in temporary storage beside the record sessions it belongs to (#5268).

Pure: it reads the session list and the last pickup's view, never a store.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from typing_extensions import TypedDict

from podcast_mcp.engines.guest_inbox_wire import ROOM_TONE_TAKE_INDEX
from podcast_mcp.services.record.inbox.view import InboxView, ItemReason, ItemState, ViewItem
from podcast_mcp.services.record.upload_marks import InboxSegment

Segment = tuple[int, int]
"""``(take_index, segment_index)``."""


@dataclass(frozen=True)
class InboxFacts:
    """What one session's disk says, for placing the items; it never reaches the response."""

    settled: frozenset[str]
    """Envelopes whose exact segment is landed with the digest pickup noted."""
    removed: frozenset[str]
    """Participants the host removed."""
    tombstoned: frozenset[int]
    owed: Mapping[str, Mapping[int, int]]
    """By participant and take: how many segments, from index 0, are expected."""
    arrived: Mapping[str, frozenset[Segment]]
    """By participant: segments landed, held, failed or sending."""


@dataclass
class InboxFactsBuilder:
    """Collects one session's ``InboxFacts`` as its participants are read."""

    noted: Sequence[InboxSegment]
    tombstoned: set[int]
    removed: frozenset[str]
    room_tone_rows: Sequence[Mapping[str, Any]]
    _digests: dict[tuple[str, int, int], str] = field(default_factory=dict)
    _owed: dict[str, Mapping[int, int]] = field(default_factory=dict)
    _arrived: dict[str, frozenset[Segment]] = field(default_factory=dict)

    def person(
        self,
        participant_id: str,
        rows: Sequence[Mapping[str, Any]],
        landed: set[Segment],
        arrived: set[Segment],
        owed: Mapping[int, int],
    ) -> None:
        for row in rows:
            key = (participant_id, int(row["take_index"]), int(row["segment_index"]))
            if key[1:] in landed and row.get("file_sha256"):
                self._digests[key] = str(row["file_sha256"])
        self._arrived[participant_id] = frozenset(landed | arrived)
        self._owed[participant_id] = dict(owed)

    def facts(self) -> InboxFacts:
        beds = {
            (str(row["participant_id"]), str(row.get("file_sha256")))
            for row in self.room_tone_rows
            if row.get("landed") and not row.get("held")
        }
        return InboxFacts(
            settled=frozenset(
                note.envelope_id
                for note in self.noted
                if note.file_sha256 is not None
                and (
                    (note.participant_id, note.file_sha256) in beds
                    if note.take_index == ROOM_TONE_TAKE_INDEX
                    else self._digests.get(
                        (note.participant_id, note.take_index, note.segment_index)
                    )
                    == note.file_sha256
                )
            ),
            removed=self.removed,
            tombstoned=frozenset(self.tombstoned),
            owed=self._owed,
            arrived=self._arrived,
        )


_NO_FACTS = InboxFacts(frozenset(), frozenset(), frozenset(), {}, {})


class InboxItemWire(TypedDict):
    envelope_id: str
    state: ItemState
    reason: ItemReason
    kind: Literal["take", "room_tone"] | None
    take_index: int | None
    session_id: str | None
    sent_at: str
    delete_by: str
    duration_ms: int


class SessionsWithInbox(TypedDict):
    sessions: list[dict[str, Any]]
    inbox_other: list[InboxItemWire]
    inbox_checked_at: str | None


def _iso(ns: int) -> str:
    return datetime.fromtimestamp(ns // 10**9, tz=UTC).isoformat()


def _is_room_tone(item: ViewItem) -> bool:
    return item.about is not None and item.about.take_index == ROOM_TONE_TAKE_INDEX


def _wire(item: ViewItem, listed: bool) -> InboxItemWire:
    about = item.about
    take_index = None if about is None else about.take_index
    room_tone = _is_room_tone(item)
    return {
        "envelope_id": item.envelope_id,
        "state": item.state,
        "reason": item.reason,
        "kind": None if take_index is None else "room_tone" if room_tone else "take",
        "take_index": None if room_tone else take_index,
        "session_id": about.session_id if about is not None and listed else None,
        "sent_at": _iso(item.completed_ns),
        "delete_by": _iso(item.expires_ns),
        "duration_ms": item.duration_ms,
    }


def _settled(item: ViewItem, facts: InboxFacts) -> bool:
    """Whether the item's envelope is no longer wanted: its audio landed, or the host said so.

    Never from a take's status, another segment or a segment with another digest.
    """
    about = item.about
    return item.envelope_id in facts.settled or (
        about is not None
        and (about.take_index in facts.tombstoned or about.participant_id in facts.removed)
    )


def _absent_takes(
    facts: InboxFacts, participant_id: str, stored: set[Segment]
) -> tuple[list[int], list[int]]:
    """Takes with segments neither here nor on a line: none of the take arrived, or some did."""
    here = facts.arrived.get(participant_id, frozenset()) | stored
    left = {
        take
        for take, count in facts.owed.get(participant_id, {}).items()
        if sum(1 for t, segment in here if t == take and segment < count) < count
    }
    some = {take for take, _ in here}
    return sorted(left - some), sorted(left & some)


def with_inbox(sessions: Sequence[dict[str, Any]], view: InboxView | None) -> SessionsWithInbox:
    """Each listed person gets their ``inbox`` items; the rest go to ``inbox_other``."""
    facts = {s["session_id"]: s.get("inbox_facts", _NO_FACTS) for s in sessions}
    people = {
        (session["session_id"], person["participant_id"])
        for session in sessions
        for person in session["participants"]
    }
    by_person: dict[tuple[str, str], list[InboxItemWire]] = {}
    stored: dict[tuple[str, str], set[Segment]] = {}
    other: list[InboxItemWire] = []
    ordered = sorted(
        () if view is None else view.items, key=lambda i: (i.expires_ns, i.envelope_id)
    )
    for item in ordered:
        about = item.about
        key = None if about is None else (about.session_id, about.participant_id)
        listed = about is not None and about.session_id in facts
        if about is not None and listed and _settled(item, facts[about.session_id]):
            continue
        if key is None or key not in people:
            other.append(_wire(item, listed))
            continue
        by_person.setdefault(key, []).append(_wire(item, listed))
        if about is not None and about.take_index is not None:
            stored.setdefault(key, set()).add((about.take_index, item.segment_index))

    listed_sessions: list[dict[str, Any]] = []
    for session in sessions:
        participants = []
        for person in session["participants"]:
            key = (session["session_id"], person["participant_id"])
            absent, partly = _absent_takes(facts[key[0]], key[1], stored.get(key, set()))
            participants.append(
                {
                    **person,
                    "inbox": by_person.get(key, []),
                    "absent_takes": absent,
                    "partly_absent_takes": partly,
                }
            )
        body = {k: v for k, v in session.items() if k != "inbox_facts"}
        listed_sessions.append({**body, "participants": participants})
    return {
        "sessions": listed_sessions,
        "inbox_other": other,
        "inbox_checked_at": None if view is None else _iso(view.checked_ns),
    }
