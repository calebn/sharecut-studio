"""Place what waits in temporary storage beside the record sessions it belongs to (#5268).

Pure: it reads the session list and the last pickup's view, never a store.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from typing_extensions import TypedDict

from podcast_mcp.engines.guest_inbox_capability import STAGING_TTL_NS
from podcast_mcp.engines.guest_inbox_wire import ROOM_TONE_TAKE_INDEX
from podcast_mcp.services.record.inbox.view import InboxView, ItemReason, ItemState, ViewItem
from podcast_mcp.services.record.state import (
    REMOVED_SEND_MS,
    RecordSnapshot,
    removed_clock_ms,
    removed_send_limits,
)
from podcast_mcp.services.record.upload_marks import InboxSegment

Segment = tuple[int, int]
"""``(take_index, segment_index)``."""
RemovedAudio = Literal["can_refuse", "refused"]
"""Whether the host can still refuse a removed person's audio, or has."""
#: A file finished within the send time can then wait out its temporary storage.
_REFUSABLE_MS = REMOVED_SEND_MS + STAGING_TTL_NS // 1_000_000


def refusable_people(
    snap: RecordSnapshot | None, tombstoned: set[int], now_ms: int
) -> frozenset[str]:
    """The removed people whose agreed take could still arrive through temporary storage.

    ``now_ms`` is the computer's time: saved sessions have no clock of their own.
    """
    if snap is None:
        return frozenset()
    found: set[str] = set()
    for person in snap.participants:
        at = person.removed_wall_ms
        if not person.removed or at is None:
            continue
        if now_ms >= (removed_clock_ms(person) or at) + _REFUSABLE_MS:
            continue
        pid = person.participant_id
        agreed = {t.take_index for t in snap.takes if pid in t.consented_participant_ids}
        agreed |= removed_send_limits(snap, pid, now_wall_ms=at).keys()
        if agreed - tombstoned:
            found.add(pid)
    return frozenset(found)


@dataclass(frozen=True)
class InboxFacts:
    """What one session's disk says, for placing the items; it never reaches the response."""

    settled: frozenset[str]
    """Envelopes whose exact segment is landed with the digest pickup noted."""
    removed: Mapping[str, str]
    """The label of each person the host removed, by participant."""
    tombstoned: frozenset[int]
    owed: Mapping[str, Mapping[int, int]]
    """By participant and take: how many segments, from index 0, are expected."""
    arrived: Mapping[str, frozenset[Segment]]
    """By participant: segments landed, held, failed or sending."""
    refused: frozenset[str] = frozenset()
    refusable: frozenset[str] = frozenset()
    """Removed people who could still send audio the host has not seen."""
    excluded: Mapping[str, frozenset[Segment]] = field(default_factory=dict)


@dataclass
class InboxFactsBuilder:
    """Collects one session's ``InboxFacts`` as its participants are read."""

    noted: Sequence[InboxSegment]
    tombstoned: set[int]
    removed: Mapping[str, str]
    room_tone_rows: Sequence[Mapping[str, Any]]
    refused: frozenset[str] = frozenset()
    refusable: frozenset[str] = frozenset()
    _digests: dict[tuple[str, int, int], str] = field(default_factory=dict)
    _owed: dict[str, Mapping[int, int]] = field(default_factory=dict)
    _arrived: dict[str, frozenset[Segment]] = field(default_factory=dict)
    _excluded: dict[str, frozenset[Segment]] = field(default_factory=dict)

    def person(
        self,
        participant_id: str,
        rows: Sequence[Mapping[str, Any]],
        landed: set[Segment],
        arrived: set[Segment],
        owed: Mapping[int, int],
        excluded: set[Segment] | None = None,
    ) -> None:
        for row in rows:
            key = (participant_id, int(row["take_index"]), int(row["segment_index"]))
            if key[1:] in landed and row.get("file_sha256"):
                self._digests[key] = str(row["file_sha256"])
        self._arrived[participant_id] = frozenset(landed | arrived)
        self._owed[participant_id] = dict(owed)
        self._excluded[participant_id] = frozenset(excluded or ())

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
            excluded=self._excluded,
            refused=self.refused,
            refusable=self.refusable,
        )


_NO_FACTS = InboxFacts(frozenset(), {}, frozenset(), {}, {})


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
        and (about.take_index in facts.tombstoned or about.participant_id in facts.refused)
    )


def _absent_takes(
    facts: InboxFacts, participant_id: str, stored: set[Segment]
) -> tuple[list[int], list[int]]:
    """Takes with segments neither here nor on a line: none of the take arrived, or some did."""
    here = facts.arrived.get(participant_id, frozenset()) | stored
    accounted = here | facts.excluded.get(participant_id, frozenset())
    left = {
        take
        for take, count in facts.owed.get(participant_id, {}).items()
        if sum(1 for t, segment in accounted if t == take and segment < count) < count
    }
    some = {take for take, _ in here}
    return sorted(left - some), sorted(left & some)


def _removed_audio(pid: str, facts: InboxFacts, waiting: bool) -> RemovedAudio | None:
    if pid in facts.refused:
        return "refused"
    return "can_refuse" if waiting or pid in facts.refusable else None


def _removed_people(
    session: Mapping[str, Any],
    facts: InboxFacts,
    by_person: Mapping[tuple[str, str], list[InboxItemWire]],
) -> list[dict[str, Any]]:
    """The session's removed people with their items, adding a row for one who has items or
    whose audio the host can refuse or has refused."""
    rows = [dict(row) for row in session.get("removed_people", ())]
    listed = {row["participant_id"] for row in rows}
    sid = session["session_id"]
    rows += [
        {"participant_id": pid, "display_name": label, "recorded_until": [], "video": None}
        for pid, label in facts.removed.items()
        if pid not in listed
        and ((sid, pid) in by_person or _removed_audio(pid, facts, False) is not None)
    ]
    out: list[dict[str, Any]] = []
    for row in rows:
        pid = row["participant_id"]
        items = by_person.get((sid, pid), [])
        audio = _removed_audio(pid, facts, bool(items))
        out.append({**row, "inbox": items, "audio": audio})
    return out


def with_inbox(sessions: Sequence[dict[str, Any]], view: InboxView | None) -> SessionsWithInbox:
    """Each listed person gets their ``inbox`` items; the rest go to ``inbox_other``."""
    facts = {s["session_id"]: s.get("inbox_facts", _NO_FACTS) for s in sessions}
    people = {
        (session["session_id"], person["participant_id"])
        for session in sessions
        for person in session["participants"]
    } | {(sid, pid) for sid, known in facts.items() for pid in known.removed}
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
        gone = _removed_people(session, facts[session["session_id"]], by_person)
        listed_sessions.append({**body, "participants": participants, "removed_people": gone})
    return {
        "sessions": listed_sessions,
        "inbox_other": other,
        "inbox_checked_at": None if view is None else _iso(view.checked_ns),
    }
