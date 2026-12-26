"""What a removed guest may still send, derived from real reducer snapshots."""

from __future__ import annotations

from typing import Any

import pytest

from podcast_mcp.services.record.commands import RecordCommand
from podcast_mcp.services.record.reducer import apply_record_command
from podcast_mcp.services.record.state import (
    REMOVED_SEND_MS,
    REMOVED_SEND_SLACK_MS,
    RecordSnapshot,
    empty_record_snapshot,
    find_participant,
    finished_pauses,
    removed_send_limits,
)

_HOST = "p_host"
_AVA = "p_ava"


class _Room:
    def __init__(self, role: str = "guest") -> None:
        self.snap = empty_record_snapshot("room1")
        self.seq = 0
        self.role = role
        self.do(0, "Join", role="host", pid=_HOST, payload={"display_name": "Host"})
        self.do(0, "Join", role=role, pid=_AVA, payload={"display_name": "Ava"})

    def do(
        self,
        at: int,
        ctype: str,
        *,
        role: str = "host",
        pid: str = _HOST,
        payload: dict[str, Any] | None = None,
    ) -> _Room:
        self.seq += 1
        cmd = RecordCommand.parse(
            command_type=ctype,
            payload=payload or {},
            client_id=f"c-{pid}",
            role=role,  # type: ignore[arg-type]
            participant_id=pid,
            client_seq=self.seq,
        )
        self.snap = apply_record_command(self.snap, cmd, now_wall_ms=at)
        return self

    def consent(self, at: int, accepted: bool = True) -> _Room:
        return self.do(at, "Consent", role=self.role, pid=_AVA, payload={"accepted": accepted})

    def remove(self, at: int) -> _Room:
        return self.do(at, "RemoveParticipant", payload={"participant_id": _AVA})

    def limits(self, now: int) -> dict[int, tuple[int, int, bool]]:
        return removed_send_limits(self.snap, _AVA, now_wall_ms=now)


def _started() -> _Room:
    return _Room().consent(500).do(1_000, "Start")


_SLACK = REMOVED_SEND_SLACK_MS


@pytest.mark.parametrize(
    ("room", "expected"),
    [
        pytest.param(lambda: _started().remove(61_000), {0: (60_000, 60_500, True)}, id="mid_take"),
        pytest.param(
            lambda: _started().do(31_000, "Pause").remove(61_000),
            {0: (30_000 + _SLACK, 30_000 + _SLACK, False)},
            id="during_pause",
        ),
        pytest.param(
            lambda: _started().do(11_000, "Pause").do(21_000, "Resume").remove(31_000),
            {0: (20_000, 20_000 + _SLACK, True)},
            id="after_resume",
        ),
        pytest.param(
            lambda: _started().do(21_000, "Stop").remove(61_000),
            {0: (20_000 + _SLACK, 20_000 + _SLACK, False)},
            id="after_stop",
        ),
        pytest.param(
            lambda: _started().consent(21_000, False).remove(61_000), {}, id="after_decline"
        ),
        pytest.param(
            lambda: _started().consent(11_000, False).consent(21_000).remove(31_000),
            {0: (30_000, 20_000 + _SLACK, True)},
            id="declined_then_accepted",
        ),
        pytest.param(
            lambda: (
                _Room()
                .do(1_000, "Start", payload={"without": [_AVA], "expected_take_index": -1})
                .consent(21_000)
                .remove(31_000)
            ),
            {0: (30_000, 10_000 + _SLACK, True)},
            id="accepted_late",
        ),
        pytest.param(lambda: _Room().consent(500).remove(900), {}, id="before_any_take"),
        pytest.param(
            lambda: (
                _Room()
                .do(1_000, "Start", payload={"without": [_AVA], "expected_take_index": -1})
                .remove(9_000)
            ),
            {},
            id="never_accepted",
        ),
        pytest.param(
            lambda: _started().do(11_000, "Stop").do(21_000, "Start").remove(31_000),
            {
                0: (10_000 + _SLACK, 10_000 + _SLACK, False),
                1: (10_000, 10_000 + _SLACK, True),
            },
            id="earlier_take_and_removal_take",
        ),
        pytest.param(
            lambda: _started().do(11_000, "Stop").remove(21_000).do(31_000, "Start"),
            {0: (10_000 + _SLACK, 10_000 + _SLACK, False)},
            id="take_started_later",
        ),
    ],
)
def test_limits(room, expected: dict[int, tuple[int, int, bool]]) -> None:
    assert room().limits(62_000) == expected


def test_a_producer_has_no_limits() -> None:
    room = _Room("producer").do(1_000, "Start").remove(9_000)
    assert room.limits(9_000) == {}


def test_a_take_stored_without_consent_windows_has_no_limit() -> None:
    room = _started().do(11_000, "Stop")
    room.snap.takes[0].consent_windows = {}
    assert room.remove(21_000).limits(21_000) == {}


def test_a_present_guest_has_no_limits() -> None:
    assert _started().limits(2_000) == {}


def test_the_send_ends_24_hours_after_the_removal() -> None:
    room = _started().remove(61_000)
    assert room.limits(61_000 + REMOVED_SEND_MS - 1) == {0: (60_000, 60_500, True)}
    assert room.limits(61_000 + REMOVED_SEND_MS) == {}


def test_a_second_removal_moves_neither_the_end_nor_the_cut() -> None:
    room = _started().remove(61_000).do(90_000, "Stop").do(100_000, "Start").remove(200_000)
    assert find_participant(room.snap, _AVA).removed_wall_ms == 61_000
    assert room.limits(200_000) == {0: (60_000, 60_500, True)}
    assert room.limits(61_000 + REMOVED_SEND_MS) == {}


def test_a_person_removed_without_a_removal_time_stays_refused() -> None:
    room = _started().do(11_000, "Stop").remove(21_000)
    stored = room.snap.model_dump()
    for person in stored["participants"]:
        person.pop("removed_wall_ms", None)
    room.snap = RecordSnapshot.model_validate(stored)
    assert room.limits(22_000) == {}
    assert room.remove(30_000).limits(30_000) == {}


@pytest.mark.parametrize(
    ("room", "expected"),
    [
        pytest.param(
            lambda: (
                _started()
                .do(3_000, "Pause")
                .do(6_000, "Resume")
                .do(8_000, "Pause")
                .do(12_000, "Resume")
                .remove(14_000)
            ),
            [(2_000, 3_000), (4_000, 4_000)],
            id="two_pauses",
        ),
        pytest.param(lambda: _started().do(3_000, "Pause").remove(6_000), [], id="still_paused"),
        pytest.param(
            lambda: _started().do(3_000, "Pause").do(6_000, "Stop").remove(9_000),
            [],
            id="closed_by_stop",
        ),
        pytest.param(
            lambda: _started().do(3_000, "Pause").remove(5_000).do(6_000, "Resume"),
            [],
            id="resumed_after_the_removal",
        ),
    ],
)
def test_only_a_pause_that_recording_resumed_from_is_finished(
    room: Any, expected: list[tuple[int, int]]
) -> None:
    snap = room().snap
    person = find_participant(snap, _AVA)
    assert finished_pauses(snap.takes[0], before_wall_ms=person.removed_wall_ms) == expected
