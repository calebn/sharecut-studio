"""The room's clock stands apart from corrections of the computer's clock during a take."""

from __future__ import annotations

from functools import cache

import pytest

from podcast_mcp.models import load_project
from podcast_mcp.services.record import room_clock
from podcast_mcp.services.record.commands import RecordCommand
from podcast_mcp.services.record.inbox.facts import _removal
from podcast_mcp.services.record.service import (
    RecordSessionService,
    begin_record_session,
    next_record_client_seq,
    record_hub_key,
    reset_record_runtime_for_tests,
)
from podcast_mcp.services.record.sessions import saved_session_snapshot
from podcast_mcp.services.record.sessions_inbox import refusable_people
from podcast_mcp.services.record.state import (
    HOST_PARTICIPANT_ID,
    TakeState,
    find_participant,
    recording_ms_at,
)
from podcast_mcp.util import host_platform

START_S = 1_800_000_000


class _Computer:
    """A wall clock someone can set, and the time since boot, which nobody can."""

    def __init__(self) -> None:
        self.wall = START_S * 10**9
        self.elapsed = 7 * 10**9
        self.boot = "before"

    def run(self, seconds: float) -> None:
        self.wall += int(seconds * 10**9)
        self.elapsed += int(seconds * 10**9)

    def set_clock(self, by_seconds: float) -> None:
        self.wall += int(by_seconds * 10**9)


@pytest.fixture
def computer(monkeypatch) -> _Computer:
    reset_record_runtime_for_tests()
    fake = _Computer()
    monkeypatch.setattr(room_clock, "_wall_ns", lambda: fake.wall)
    monkeypatch.setattr(room_clock, "_elapsed_ns", lambda: fake.elapsed)
    monkeypatch.setattr(room_clock, "_boot", lambda: fake.boot)
    return fake


def _join_host(svc: RecordSessionService, connection_id: str) -> None:
    svc.join(
        role="host",
        display_name="Host",
        client_id="host",
        connection_id=connection_id,
        capabilities=["join", "monitor"],
    )


def _room(minimal_project, session_id: str = "room-1") -> RecordSessionService:
    project = load_project(minimal_project)
    begin_record_session(project, session_id)
    svc = RecordSessionService(project, session_id=session_id)
    _join_host(svc, "h1")
    return svc


def _consenting_guest(svc: RecordSessionService) -> str:
    who = {"role": "guest", "client_id": "guest"}
    caps = ["join", "monitor"]
    echo, _ = svc.join(
        **who, share_id="s1", display_name="Ava", connection_id="g1", capabilities=caps
    )
    pid = echo["participant_id"]
    consent = RecordCommand.parse(
        command_type="Consent",
        payload={"accepted": True},
        participant_id=pid,
        client_seq=next_record_client_seq(),
        **who,
    )
    svc.submit(consent, capabilities=caps)
    return pid


def _host(svc: RecordSessionService, command: str, **payload) -> dict:
    return dict(
        svc.submit(
            RecordCommand.parse(
                command_type=command,
                payload=payload,
                client_id="host-commands",
                role="host",
                participant_id=HOST_PARTICIPANT_ID,
                client_seq=next_record_client_seq(),
            )
        )
    )


@pytest.mark.parametrize("correction_s", [-30, 3600], ids=["back", "forward"])
def test_a_corrected_clock_keeps_the_take_and_its_pause(
    minimal_project, tmp_workspace, computer, correction_s
):
    svc = _room(minimal_project)
    _host(svc, "Start")
    computer.run(20)
    computer.set_clock(correction_s)
    computer.run(20)
    running = svc.snapshot()
    assert running["recording_ms"] == 40_000
    assert running["server_time_ns"] == (START_S + 40) * 10**9
    _host(svc, "Pause")
    computer.run(5)
    computer.set_clock(correction_s)
    computer.run(5)
    _host(svc, "Resume")
    computer.run(20)
    [take] = _host(svc, "Stop")["takes"]
    state = TakeState.model_validate({k: v for k, v in take.items() if k != "discarded"})
    assert recording_ms_at(state, wall_ms=state.stopped_wall_ms) == 60_000
    assert take["stopped_wall_ms"] - take["session_start_wall_ms"] == 70_000
    [pause] = take["pauses"]
    assert pause["resume_wall_ms"] - pause["pause_wall_ms"] == 10_000


@pytest.mark.parametrize("correction_s", [-300, 900], ids=["back", "forward"])
def test_after_stop_the_room_counts_on(minimal_project, tmp_workspace, computer, correction_s):
    """So a note from before Stop finds its place, and an upload that is owed is still awaited."""
    svc = _room(minimal_project)
    _host(svc, "Start")
    computer.run(1000)
    computer.set_clock(correction_s)
    computer.run(40)
    before = svc.snapshot()["server_time_ns"]
    stopped = _host(svc, "Stop")
    assert (stopped["state"], stopped["server_time_ns"]) == ("stopped", before)
    computer.run(5)
    assert svc.snapshot()["server_time_ns"] == before + 5 * 10**9
    [note] = _host(svc, "Comment", id="live-1", body="Here", pressed_ago_ms=15_000)["comments"]
    assert note["recording_ms"] == 1_030_000
    # What to add to the time of an uploaded part before it is compared with these.
    assert room_clock.ahead_ms(record_hub_key(svc.project)) == -correction_s * 1000


def test_a_clock_set_back_before_the_first_take_does_not_stretch_it(
    minimal_project, tmp_workspace, computer
):
    svc = _room(minimal_project)
    computer.run(30)
    computer.set_clock(-3600)
    assert _host(svc, "Start")["recording_ms"] == 0
    computer.run(10)
    [take] = _host(svc, "Stop")["takes"]
    assert take["stopped_wall_ms"] - take["session_start_wall_ms"] == 10_000


def test_the_lobby_follows_the_clock_forward_but_not_back(minimal_project, tmp_workspace, computer):
    svc = _room(minimal_project)
    first = svc.snapshot()["server_time_ns"]
    computer.set_clock(-300)
    computer.run(5)
    assert svc.snapshot()["server_time_ns"] == first + 5 * 10**9
    counting = _host(svc, "RoomToneCountdown", duration_ms=60_000)
    assert counting["countdown_left_ms"] == 60_000
    computer.run(20)
    assert svc.snapshot()["countdown_left_ms"] == 40_000
    computer.set_clock(86_400)
    assert svc.snapshot()["server_time_ns"] == computer.wall
    take = _host(svc, "Start")["takes"][0]
    assert take["session_start_wall_ms"] == computer.wall // 10**6


@pytest.mark.parametrize("ahead_s", [600, 1.2])
def test_a_take_follows_the_process_that_started_it(
    minimal_project, tmp_workspace, computer, ahead_s
):
    """Another process read the lobby after the clock went forward, and nobody wrote since."""
    svc = _room(minimal_project)
    ours = dict(room_clock._ANCHORS)
    computer.set_clock(ahead_s)
    svc.snapshot()
    theirs = dict(room_clock._ANCHORS)
    room_clock._ANCHORS.update(ours)
    computer.set_clock(-ahead_s)
    _host(svc, "Start")
    computer.run(10)
    room_clock._ANCHORS.update(theirs)
    [take] = _host(svc, "Stop")["takes"]
    assert take["stopped_wall_ms"] - take["session_start_wall_ms"] == 10_000


def test_this_computers_start_has_a_name():
    if host_platform.syscall_kernel() in ("linux", "darwin"):
        assert room_clock._boot()


def test_a_failed_look_up_of_that_name_is_tried_again(monkeypatch):
    answers = iter([OSError("busy"), "boot-1"])

    @cache
    def read() -> str:
        answer = next(answers)
        if isinstance(answer, OSError):
            raise answer
        return answer

    monkeypatch.setattr(room_clock, "_read_boot", read)
    assert [room_clock._boot() for _ in range(3)] == [None, "boot-1", "boot-1"]


def _studio_restarts() -> None:
    room_clock.reset_for_tests()


@pytest.mark.parametrize("correction_s", [100, -7200], ids=["forward", "back"])
@pytest.mark.parametrize("first", ["snapshot", "join", "stop"])
def test_another_process_counts_on_alike(
    minimal_project, tmp_workspace, computer, correction_s, first
):
    """Studio restarted, or the command line stops the take."""
    svc = _room(minimal_project)
    _host(svc, "Start")
    computer.run(3600)
    computer.set_clock(correction_s)
    _studio_restarts()
    computer.run(10)
    if first == "snapshot":
        assert svc.snapshot()["recording_ms"] == 3_610_000
    if first == "join":
        _join_host(svc, "h2")
    [take] = _host(svc, "Stop")["takes"]
    assert take["stopped_wall_ms"] - take["session_start_wall_ms"] == 3_610_000


@pytest.mark.parametrize(
    ("correction_s", "recorded_ms"), [(100, 110_000), (-7200, 10_000)], ids=["forward", "back"]
)
def test_a_restarted_computer_never_goes_back(
    minimal_project, tmp_workspace, computer, correction_s, recorded_ms
):
    svc = _room(minimal_project)
    _host(svc, "Start")
    computer.run(10)
    _host(svc, "Heartbeat")
    computer.set_clock(correction_s)
    computer.elapsed = 30 * 60 * 10**9
    computer.boot = "after"
    _studio_restarts()
    assert svc.snapshot()["recording_ms"] == recorded_ms
    computer.run(10)
    assert svc.snapshot()["recording_ms"] == recorded_ms + 10_000


def test_a_new_room_opened_elsewhere_has_its_own_clock(minimal_project, tmp_workspace, computer):
    """An assistant's server still knows the first room; Studio opened the second."""
    svc = _room(minimal_project)
    _host(svc, "Start")
    _host(svc, "Stop")
    theirs = dict(room_clock._ANCHORS)
    computer.set_clock(-3600)
    second = _room(minimal_project, "room-2")
    _host(second, "Start")
    computer.run(60)
    room_clock._ANCHORS.update(theirs)
    [take] = _host(second, "Stop")["takes"]
    assert take["stopped_wall_ms"] - take["session_start_wall_ms"] == 60_000


def test_a_removal_is_told_in_the_computers_time_too(minimal_project, tmp_workspace, computer):
    """The clock was a day and more slow at Start and is right again when they are removed."""
    svc = _room(minimal_project)
    guest = _consenting_guest(svc)
    _host(svc, "Start")
    computer.run(60)
    computer.set_clock(25 * 3600)
    _host(svc, "Stop")
    wire = _host(svc, "RemoveParticipant", participant_id=guest)
    assert "clock" not in wire
    now_ms = computer.wall // 10**6
    for snap in (svc._model(), saved_session_snapshot(svc.project, "room-1")):
        person = find_participant(snap, guest)
        assert (person.removed_wall_ms, person.removed_clock_ms) == (
            START_S * 1000 + 60_000,
            now_ms,
        )
        removal, _cuts = _removal(snap, person, 0)
        assert removal.at_ms == now_ms
        assert refusable_people(snap, set(), now_ms) == {guest}


def test_time_since_boot_moves_on() -> None:
    first = room_clock._elapsed_ns()
    assert room_clock._elapsed_ns() >= first > 0


def test_upload_arrival_survives_same_boot_reload_but_not_a_reset(
    minimal_project, tmp_workspace, computer
):
    svc = _room(minimal_project)
    _host(svc, "Start")
    computer.run(3)
    arrival = room_clock.upload_arrival_ns()
    expected = svc.snapshot()["server_time_ns"]
    computer.run(0.026)
    computer.set_clock(600)
    _studio_restarts()
    assert svc.upload_clock_ns(arrival) == expected
    assert svc.snapshot()["server_time_ns"] == expected + 26_000_000
    computer.boot = "new boot"
    _studio_restarts()
    assert svc.upload_clock_ns(arrival) is None
    computer.run(1)
    assert svc.upload_clock_ns(room_clock.upload_arrival_ns()) == svc.snapshot()["server_time_ns"]


def test_do_not_project_a_new_room_clock_back_to_an_old_request(
    minimal_project, tmp_workspace, computer
):
    svc = _room(minimal_project)
    computer.run(1)
    arrival = room_clock.upload_arrival_ns()
    computer.run(0.026)
    computer.set_clock(300)
    assert svc.upload_clock_ns(arrival) is None
