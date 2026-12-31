"""A segment the host may save mid-take is never refused by what happens after (#6521).

Random rooms: joins, pauses, reconnects, declines, accepts again, removals and Stop. At random
moments segments are asked about. Every later command is stamped no earlier than the margin
before the check, as one committed late would be. The computer's clock is set back and forward
under the room's own, which goes on.
"""

from __future__ import annotations

import contextlib
import random
from dataclasses import dataclass

import pytest

from podcast_mcp.services.record.commands import RecordCommand
from podcast_mcp.services.record.reducer import RecordStateError, apply_record_command
from podcast_mcp.services.record.state import (
    HOST_PARTICIPANT_ID,
    RecordSnapshot,
    empty_record_snapshot,
    find_participant,
    recording_ms_at,
)
from podcast_mcp.services.record.take_wall import starts_in_take
from podcast_mcp.services.record.video_landing_authority import (
    HOLD_MARGIN_MS,
    hold_agreed,
    segment_agreed,
)

GUEST = "p_guest"
START_MS = 1_000_000_000


@dataclass(frozen=True)
class Said:
    """What the guest's page said of a segment, and when it was asked about."""

    start_sec: float
    duration_sec: float
    reserved_ns: int


class Room:
    def __init__(self, rng: random.Random) -> None:
        self.rng = rng
        self.now = START_MS
        #: How far the computer's clock is behind the room's.
        self.ahead = 0
        self.seq = 0
        self.snap: RecordSnapshot = empty_record_snapshot("sid")
        self.send("Join", HOST_PARTICIPANT_ID, "host", {"display_name": "Host"})
        self.send("Join", GUEST, "guest", {"display_name": "Ava"})
        self.send("Consent", GUEST, "guest", {"accepted": rng.random() < 0.85})
        self.send("HeadphonesAck", GUEST, "guest", {"ok": True})
        self.send("HeadphonesAck", HOST_PARTICIPANT_ID, "host", {"ok": True})
        self.send("Start", HOST_PARTICIPANT_ID, "host", {"without": [GUEST]})

    def send(self, kind: str, who: str, role: str, payload: dict | None = None) -> None:
        self.seq += 1
        command = RecordCommand(kind, payload or {}, who, role, who, self.seq)
        with contextlib.suppress(RecordStateError):
            removed = {p.participant_id for p in self.snap.participants if p.removed}
            self.snap = apply_record_command(self.snap, command, now_wall_ms=self.now)
            for person in self.snap.participants:
                if person.removed and person.participant_id not in removed:
                    person.removed_clock_ms = self.now - self.ahead

    def act(self) -> None:
        host, guest = (HOST_PARTICIPANT_ID, "host"), (GUEST, "guest")
        self.rng.choice(
            [
                lambda: self.send("Pause", *host),
                lambda: self.send("Resume", *host),
                lambda: self.send("Resume", *host),
                lambda: self.send("Consent", *guest, {"accepted": False}),
                lambda: self.send("Consent", *guest, {"accepted": True}),
                lambda: self.send("Leave", *guest),
                lambda: self.send("Join", *guest, {"display_name": "Ava"}),
                lambda: self.send("Leave", *host),
                lambda: self.send("Join", *host, {"display_name": "Host"}),
                lambda: self.send("Heartbeat", *host),
                lambda: (
                    self.send("RemoveParticipant", *host, {"participant_id": GUEST})
                    if self.rng.random() < 0.3
                    else None
                ),
                lambda: self.send("Stop", *host) if self.rng.random() < 0.2 else None,
            ]
        )()

    def step(self) -> None:
        self.now += self.rng.choice([0, 1, 50, 400, 1500, 2500, 8000, 15000])
        if self.rng.random() < 0.05:
            self.ahead += self.rng.choice([-3_600_000, -5000, 5000, 3_600_000])
        self.act()


def _said(room: Room) -> Said:
    """Any segment a page could declare by now, on a clock that may have missed pauses."""
    take = room.snap.takes[0]
    reach = (room.now - take.session_start_wall_ms) / 1000
    clock = recording_ms_at(take, wall_ms=room.now) / 1000
    duration = room.rng.choice([0.01, 0.3, 2.0, room.rng.uniform(0.01, 20.0)])
    start = room.rng.choice(
        [
            room.rng.uniform(0, reach + 1),
            max(0.0, clock - duration - HOLD_MARGIN_MS / 1000),
            max(0.0, clock - duration + room.rng.uniform(-0.5, 0.5)),
            0.0,
        ]
    )
    reserved_ms = room.now - room.rng.choice([0, 500, HOLD_MARGIN_MS, 3000, 20_000])
    return Said(round(start, 3), duration, (reserved_ms - room.ahead) * 1_000_000)


def _asked(room: Room, said: Said, now_ms: int) -> bool:
    person = find_participant(room.snap, GUEST)
    assert person is not None
    return hold_agreed(
        room.snap,
        person,
        room.snap.takes[0],
        said.start_sec,
        said.duration_sec,
        reserved_ns=said.reserved_ns,
        now_wall_ms=now_ms - room.ahead,
        ahead_ms=room.ahead,
    )


def _refusals(room: Room, said: Said) -> list[float]:
    """The places a landing could now put the segment where it would refuse it: any files of the
    page before it, in any order of arrival."""
    person = find_participant(room.snap, GUEST)
    assert person is not None
    take = room.snap.takes[0]
    places = set()
    for _ in range(6):
        before = []
        end = said.start_sec
        for _ in range(room.rng.randrange(3)):
            length = room.rng.uniform(0.01, 20.0)
            end = max(0.0, end - length)
            before.insert(0, (end, length))
        places.add(starts_in_take(take, [*before, (said.start_sec, 0.0)])[-1])
    return [
        place
        for place in places
        # A file that was saved, as ``may_land`` dates it.
        if not segment_agreed(room.snap, person, take, place, said.duration_sec, reserved_ns=0)
    ]


def test_a_resume_is_old_before_anything_is_held() -> None:
    room = Room(random.Random(0))
    room.now += 20_000
    room.send("Pause", HOST_PARTICIPANT_ID, "host")
    room.now += 10_000
    room.send("Resume", HOST_PARTICIPANT_ID, "host")
    said = Said(0.0, 5.0, START_MS * 1_000_000)
    # A Stop in the Resume's millisecond would leave the take paused from 20 s on.
    assert not _asked(room, said, room.now + HOLD_MARGIN_MS)
    assert _asked(room, said, room.now + HOLD_MARGIN_MS + 1)


@pytest.mark.parametrize("first_seed", range(0, 1500, 375))
def test_a_yes_to_holding_is_never_a_no_later(first_seed: int) -> None:
    yes_mid_take = yes_after = declined_after = removed_after = paused_after = 0
    for seed in range(first_seed, first_seed + 375):
        rng = random.Random(seed)
        room = Room(rng)
        if not room.snap.takes:
            continue
        held: list[tuple[Said, int]] = []
        for _ in range(rng.randrange(4, 30)):
            room.step()
            for _ in range(3):
                said = _said(room)
                # The check reads the room as it is now, a little after the last command.
                asked_ms = room.now + rng.choice([0, 100, 3000])
                if _asked(room, said, asked_ms):
                    held.append((said, asked_ms))
                    live = room.snap.takes[0].stopped_wall_ms is None
                    yes_mid_take += live
                    yes_after += not live
                    room.now = max(room.now, asked_ms - HOLD_MARGIN_MS + 1)
            windows = len(room.snap.takes[0].consent_windows.get(GUEST, []))
            pauses = len(room.snap.takes[0].pauses)
            removed = find_participant(room.snap, GUEST).removed
            before = [w.end_wall_ms for w in room.snap.takes[0].consent_windows.get(GUEST, [])]
            room.step()
            take = room.snap.takes[0]
            if held:
                declined_after += (
                    before != [w.end_wall_ms for w in take.consent_windows.get(GUEST, [])][:windows]
                )
                paused_after += len(take.pauses) > pauses
                removed_after += find_participant(room.snap, GUEST).removed and not removed
            for said, asked_ms in held:
                assert _refusals(room, said) == [], (seed, said, asked_ms, room.snap)
    # The histories reach what they are meant to test.
    assert yes_mid_take > 300 and yes_after > 30
    assert declined_after > 30 and paused_after > 30 and removed_after > 30
