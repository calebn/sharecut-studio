from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import cast

import pytest
from fastapi import WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from podcast_mcp.gui.routes import guest_ws_common, record_share
from podcast_mcp.gui.routes.guest_errors import GUEST_INTERNAL_ERROR, guest_ws_error
from podcast_mcp.gui.routes.record_ws_guest import (
    GuestRecordSocket,
    RecordAdmission,
    RecordSocketPorts,
)
from podcast_mcp.gui.routes.ws_quiescence import WsQuiesceParticipant
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.services.app import ProjectWorkspace, QuiesceRefused, WorkspaceQuiescingError
from podcast_mcp.services.collaboration import (
    SHARE_KIND_RECORD,
    ShareService,
    lookup_share,
    share_id_of,
)
from podcast_mcp.services.record import (
    GuestRecordAttachment,
    GuestRecordTurns,
    LeaseInUseError,
    RecordAuthzError,
    RecordSessionService,
    RecordStateError,
    RoomFullError,
    record_hub_key,
)
from podcast_mcp.services.record import service as record_service
from podcast_mcp.services.record.service import (
    InviteClosure,
    reset_record_runtime_for_tests,
)
from podcast_mcp.services.remote_mcp import get_host_limiters
from podcast_mcp.services.remote_mcp.limits import reset_host_limiters_for_tests
from podcast_mcp.services.session_sync import get_hub
from podcast_mcp.util.coded_error import GENERIC_GUEST_MESSAGE
from podcast_mcp.util.rate_limit import RateLimitDecision

JOIN_FIRST = {"plane": "record", "type": "Error", "code": "join_first"}
INVITE_CLOSED = {"plane": "record", "type": "Error", "code": "invite_closed"}


def _error(code: str) -> dict:
    return {"plane": "record", "type": "Error", "code": code}


def _refused(error_code: str) -> dict:
    return {
        **_error("invalid_state"),
        "detail": GENERIC_GUEST_MESSAGE,
        "error_code": error_code,
    }


@pytest.fixture
def room(tmp_workspace: Path):
    reset_record_runtime_for_tests()
    project = EpisodeProject.create("pin_episode", str(tmp_workspace))
    project.ensure_dirs()
    workspace = ProjectWorkspace.open(save_project(project))
    created = ShareService(workspace).create_record_room()
    with TestClient(create_app()) as client:
        yield workspace, created, client


def _connect(room, link: str = "guest", query: str = ""):
    _ws, created, client = room
    return client.websocket_connect(f"/api/rec/{created[link]['token']}/ws{query}")


def _record(command_type: str, payload: dict | None = None, seq: object = 2) -> dict:
    return {
        "type": "Record",
        "command_type": command_type,
        "payload": payload or {},
        "client_seq": seq,
    }


def _join(socket, **payload) -> tuple[dict, dict]:
    socket.send_json(_record("Join", {"display_name": "Ava", **payload}, seq=1))
    return socket.receive_json(), socket.receive_json()


def _until(socket, predicate) -> dict:
    for _ in range(20):
        frame = socket.receive_json()
        if predicate(frame):
            return frame
    raise AssertionError("expected frame not received")


def _closed(socket) -> tuple[int, str]:
    with pytest.raises(WebSocketDisconnect) as failure:
        for _ in range(20):
            socket.receive_json()
    return failure.value.code, failure.value.reason


@pytest.fixture
def cleanup_calls(monkeypatch):
    calls: list[tuple] = []
    disconnect = RecordSessionService.disconnect
    unwatch = RecordSessionService.unwatch

    def spy_disconnect(self, participant_id, **kwargs):
        calls.append(("disconnect", participant_id, kwargs["grace"]))
        return disconnect(self, participant_id, **kwargs)

    def spy_unwatch(self, connection_id):
        calls.append(("unwatch",))
        return unwatch(self, connection_id)

    monkeypatch.setattr(RecordSessionService, "disconnect", spy_disconnect)
    monkeypatch.setattr(RecordSessionService, "unwatch", spy_unwatch)
    return calls


@pytest.fixture
def participants(monkeypatch):
    registered: list[WsQuiesceParticipant] = []
    register = WsQuiesceParticipant.register

    def spy(self, path):
        registered.append(self)
        return register(self, path)

    monkeypatch.setattr(WsQuiesceParticipant, "register", spy)
    return registered


def test_frames_before_join(room, cleanup_calls):
    workspace = room[0]
    with _connect(room) as socket:
        socket.send_text("[1]")
        assert socket.receive_json() == JOIN_FIRST
        socket.send_json({"type": "Nonsense"})
        assert socket.receive_json() == JOIN_FIRST
        socket.send_text("not json")
        socket.send_json(_record("Heartbeat"))
        assert socket.receive_json() == JOIN_FIRST
        socket.send_json(_record("Join", seq="nope"))
        assert socket.receive_json() == _refused("invalid_record_request")
    assert cleanup_calls == []
    assert get_hub().listener_count(record_hub_key(workspace.project)) == 0


def test_join_commands_and_disconnect(room, cleanup_calls):
    workspace = room[0]
    with _connect(room, query="?client_id=pin") as socket:
        echo, snapshot = _join(socket)
        assert sorted(echo) == ["lease", "participant_id", "plane", "type"]
        assert (echo["plane"], echo["type"]) == ("record", "Echo")
        assert sorted(snapshot) == ["plane", "snapshot", "type"]
        assert (snapshot["plane"], snapshot["type"]) == ("record", "Snapshot")
        person = snapshot["snapshot"]["participants"][-1]
        assert (person["participant_id"], person["display_name"]) == (echo["participant_id"], "Ava")
        _until(socket, lambda f: f.get("type") == "Applied")
        socket.send_json(_record("NoSuchCommand"))
        assert socket.receive_json() == _refused("invalid_record_request")
        socket.send_json(_record("Heartbeat", seq="nope"))
        assert socket.receive_json() == _refused("invalid_record_request")
        socket.send_json(_record("Start"))
        assert socket.receive_json() == _error("forbidden")
        socket.send_json(_record("Heartbeat", seq=7))
        reply = _until(socket, lambda f: f.get("type") == "Echo")
        assert reply["command_type"] == "Heartbeat"
        assert "lease" not in reply
    assert cleanup_calls == [("disconnect", echo["participant_id"], True)]
    assert get_hub().listener_count(record_hub_key(workspace.project)) == 0


def test_placeholder_join_uses_the_stand_in_name(room):
    with _connect(room, query="?name=Ignored") as socket:
        _echo, snapshot = _join(socket, display_name="Guest 7", placeholder=True)
        assert snapshot["snapshot"]["participants"][-1]["display_name"] == "Guest"


def test_leave_close_code_skips_the_reconnect_hold(room, cleanup_calls):
    with _connect(room) as socket:
        echo, _snapshot = _join(socket)
        socket.close(code=4100)
    assert cleanup_calls == [("disconnect", echo["participant_id"], False)]


@pytest.mark.parametrize(
    ("error", "frame"),
    [
        (LeaseInUseError(), _error("lease_in_use")),
        (RoomFullError("full"), _error("room_full")),
        (RecordAuthzError("invalid_lease"), _error("invalid_lease")),
        (RecordAuthzError("participant_removed"), _error("participant_removed")),
        (RecordAuthzError("private reason"), _error("forbidden")),
        (RecordStateError("private reason"), _refused("record_state_refused")),
    ],
)
def test_join_refusals_keep_the_socket_open(room, monkeypatch, cleanup_calls, error, frame):
    def refuse(self, **_kwargs):
        raise error

    monkeypatch.setattr(RecordSessionService, "join", refuse)
    with _connect(room) as socket:
        socket.send_json(_record("Join", seq=1))
        assert socket.receive_json() == frame
        socket.send_json(_record("Heartbeat"))
        assert socket.receive_json() == JOIN_FIRST
    assert cleanup_calls == []


@pytest.mark.parametrize(
    ("error", "frames", "close"),
    [
        (RecordAuthzError("invite_closed"), [INVITE_CLOSED], (4403, "invite closed")),
        (RuntimeError("boom"), [], (1011, GUEST_INTERNAL_ERROR)),
        (WorkspaceQuiescingError("busy"), [], (1000, "")),
    ],
)
def test_join_failures_that_end_the_socket(room, monkeypatch, error, frames, close):
    def fail(self, **_kwargs):
        raise error

    monkeypatch.setattr(RecordSessionService, "join", fail)
    with _connect(room) as socket:
        socket.send_json(_record("Join", seq=1))
        for frame in frames:
            assert socket.receive_json() == frame
        if close != (1000, ""):
            assert _closed(socket) == close


def _break_heartbeat(monkeypatch, error: Exception) -> None:
    submit = RecordSessionService.submit

    def fail(self, command, **kwargs):
        if command.type == "Heartbeat":
            raise error
        return submit(self, command, **kwargs)

    monkeypatch.setattr(RecordSessionService, "submit", fail)


def test_command_crash_closes_1011_and_disconnects(room, monkeypatch, cleanup_calls):
    with _connect(room) as socket:
        echo, _snapshot = _join(socket)
        _until(socket, lambda f: f.get("type") == "Applied")
        _break_heartbeat(monkeypatch, RuntimeError("boom"))
        socket.send_json(_record("Heartbeat"))
        assert _closed(socket) == (1011, GUEST_INTERNAL_ERROR)
    assert cleanup_calls == [("disconnect", echo["participant_id"], True)]


def test_live_seat_lease_is_refused_to_a_second_socket(room):
    with _connect(room) as first:
        echo, _snapshot = _join(first)
        seat = {"participant_id": echo["participant_id"], "lease": echo["lease"]}
        with _connect(room) as second:
            second.send_json(_record("Join", seat, seq=1))
            assert second.receive_json() == _error("lease_in_use")


def test_command_from_a_socket_that_lost_its_seat_is_stale(room, monkeypatch):
    with _connect(room) as socket:
        _join(socket)
        _until(socket, lambda f: f.get("type") == "Applied")
        monkeypatch.setattr(record_service, "connection_holds", lambda *_a, **_k: False)
        socket.send_json(_record("Heartbeat"))
        assert socket.receive_json() == _refused("record_state_refused")


def test_look_in_frames_then_join(room, cleanup_calls):
    with _connect(room, "producer", "?observe=1") as socket:
        first = socket.receive_json()
        assert sorted(first) == ["plane", "snapshot", "type"]
        assert (first["plane"], first["type"]) == ("record", "Snapshot")
        assert (first["snapshot"]["watchers"], first["snapshot"]["comments"]) == (1, [])
        socket.send_json(_record("Heartbeat"))
        assert socket.receive_json() == JOIN_FIRST
        echo, snapshot = _join(socket)
        assert echo["type"] == "Echo"
        assert snapshot["snapshot"]["watchers"] == 0
    assert cleanup_calls == [("unwatch",), ("disconnect", echo["participant_id"], True)]


def test_look_disconnect_uncounts_even_when_the_workspace_is_quiescing(room, monkeypatch):
    calls: list[str] = []

    def busy(self, _connection_id):
        calls.append("unwatch")
        raise WorkspaceQuiescingError("busy")

    monkeypatch.setattr(RecordSessionService, "unwatch", busy)
    with _connect(room, "producer", "?observe=1") as socket:
        socket.receive_json()
    assert calls == ["unwatch"]


@pytest.mark.parametrize(
    ("current", "closure", "frames", "close"),
    [
        (False, None, [], (4403, "record room ended")),
        (True, InviteClosure.REMOVED, [INVITE_CLOSED], (4403, "invite closed")),
        (True, None, [], (4429, "too many looking in")),
    ],
)
def test_refused_look(room, monkeypatch, cleanup_calls, current, closure, frames, close):
    monkeypatch.setattr(RecordSessionService, "watch", lambda *_args: None)
    monkeypatch.setattr(RecordSessionService, "is_current_room", lambda _self: current)
    monkeypatch.setattr(RecordSessionService, "invite_closed", lambda *_args: closure)
    with _connect(room, "producer", "?observe=1") as socket:
        for frame in frames:
            assert socket.receive_json() == frame
        assert _closed(socket) == close
    assert cleanup_calls == []


@pytest.mark.parametrize(
    ("still_counted", "close"), [(False, (4403, "record room ended")), (True, None)]
)
def test_refused_join_from_a_look(room, monkeypatch, still_counted, close):
    def refuse(self, **_kwargs):
        raise RoomFullError("full")

    monkeypatch.setattr(RecordSessionService, "join", refuse)
    monkeypatch.setattr(RecordSessionService, "is_watching", lambda *_args: still_counted)
    with _connect(room, "producer", "?observe=1") as socket:
        socket.receive_json()
        socket.send_json(_record("Join", seq=1))
        if close is None:
            assert socket.receive_json() == _error("room_full")
        else:
            assert _closed(socket) == close


def _publish(room, event: dict) -> None:
    get_hub().publish(record_hub_key(room[0].project), event)


@pytest.mark.parametrize("looking", [False, True])
def test_pump_never_relays_another_session(room, looking):
    link, query = ("producer", "?observe=1") if looking else ("guest", "")
    with _connect(room, link, query) as socket:
        if looking:
            socket.receive_json()
        else:
            _join(socket)
        _publish(room, {"plane": "record", "type": "Snapshot", "snapshot": {"session_id": "other"}})
        assert _closed(socket) == (4403, "record room ended")


def test_pump_sends_nothing_before_join(room):
    with _connect(room) as socket:
        _publish(room, {"plane": "record", "type": "Applied"})
        socket.send_json(_record("Heartbeat"))
        assert socket.receive_json() == JOIN_FIRST


def test_room_move_is_refused_only_while_this_room_is_open(room, participants, monkeypatch):
    workspace, created, _client = room
    path = workspace.project.workspace_path()
    with _connect(room) as socket:
        _join(socket)
        with pytest.raises(QuiesceRefused) as refusal:
            participants[0].check_drain_allowed(path)
        assert (refusal.value.code, refusal.value.retryable) == ("move_room_open", False)
        ShareService(workspace).revoke_room(created["session_id"])
        RecordSessionService.active_session_id(workspace.project, bypass_cache=True)
        monkeypatch.setattr(RecordSessionService, "is_current_room", lambda _self: False)
        participants[0].check_drain_allowed(path)


@pytest.fixture
def one_slot(monkeypatch):
    monkeypatch.setenv("PODCAST_GUEST_WS_RECORD_CONCURRENT", "1")
    reset_host_limiters_for_tests()
    yield
    reset_host_limiters_for_tests()


def _slot_is_free(room, link: str = "guest") -> bool:
    token = room[1][link]["token"]
    gate = get_host_limiters().guest_ws_record_concurrent
    if not gate.try_enter(token).allowed:
        return False
    gate.exit(token)
    return True


def _released(room, link: str = "guest") -> bool:
    return (
        _slot_is_free(room, link) and get_hub().listener_count(record_hub_key(room[0].project)) == 0
    )


def _joined(socket, **payload) -> dict:
    echo, _snapshot = _join(socket, **payload)
    _until(socket, lambda f: f.get("type") == "Applied")
    return echo


@pytest.mark.parametrize(
    ("override", "reason"),
    [
        ({"capabilities": ["join"]}, "monitor capability required"),
        ({"role": "host"}, "invalid record role"),
        ({"session_id": ""}, "record room missing"),
    ],
)
def test_admission_refusals(room, one_slot, monkeypatch, override, reason):
    lookup = record_share.guest_ws_share_row

    async def altered(websocket, token, *, kind):
        return {**await lookup(websocket, token, kind=kind), **override}

    monkeypatch.setattr(record_share, "guest_ws_share_row", altered)
    with _connect(room) as socket:
        assert _closed(socket) == (4403, reason)
    assert _released(room)


@pytest.mark.parametrize(
    ("error", "close"),
    [
        (RuntimeError("boom"), (1011, GUEST_INTERNAL_ERROR)),
        (RecordStateError("private reason"), (4403, GENERIC_GUEST_MESSAGE)),
    ],
)
def test_admission_failure(room, one_slot, monkeypatch, error, close):
    def fail(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(record_share, "open_share_workspace", fail)
    with _connect(room) as socket:
        assert _closed(socket) == close
    assert _released(room)


def test_unknown_token_and_full_slot(room, one_slot):
    client = room[2]
    with client.websocket_connect("/api/rec/nope/ws") as socket:
        assert _closed(socket) == (4403, "invalid or revoked share token")
    with _connect(room):
        with _connect(room) as second:
            assert _closed(second) == (4429, "guest ws concurrency limit")
    assert _released(room)


def test_busy_workspace_at_registration_releases_the_slot(
    room, one_slot, monkeypatch, cleanup_calls
):
    def busy(self, _path):
        raise WorkspaceQuiescingError("busy")

    monkeypatch.setattr(WsQuiesceParticipant, "register", busy)
    with _connect(room) as socket:
        assert _closed(socket) == (1013, "workspace busy")
    assert cleanup_calls == []
    assert _released(room)


def test_setup_crash_after_accept_closes_1011_and_releases(room, one_slot, monkeypatch):
    def fail(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(type(get_hub()), "subscribe", fail)
    with _connect(room) as socket:
        assert _closed(socket) == (1011, GUEST_INTERNAL_ERROR)
    assert _released(room)


def test_too_many_malformed_frames(room, one_slot, cleanup_calls):
    with _connect(room) as socket:
        echo = _joined(socket)
        for _ in range(guest_ws_common.GUEST_MALFORMED_LIMIT):
            socket.send_text("not json")
        socket.send_json(_record("Heartbeat"))
        assert _until(socket, lambda f: f.get("command_type") == "Heartbeat")["type"] == "Echo"
        socket.send_text("x" * 2_000_000)
        assert _closed(socket) == (4400, "too many malformed frames")
    assert cleanup_calls == [("disconnect", echo["participant_id"], True)]
    assert _released(room)


def test_live_refusals_name_the_request(room):
    live = _record("Live", {"op": "list", "request_id": "r1"})
    with _connect(room) as socket:
        socket.send_json(live)
        assert socket.receive_json() == {
            **_error("join_first"),
            "command_type": "Live",
            "request_id": "r1",
        }
        socket.send_json({"type": "Other", "command_type": "Live", "payload": live["payload"]})
        assert socket.receive_json() == JOIN_FIRST


def test_rate_limit_refuses_all_but_heartbeats(room, monkeypatch):
    def deny(_key, _n=1.0):
        return RateLimitDecision(allowed=False, bucket="pin")

    monkeypatch.setenv("PODCAST_RATE_LIMIT", "1")
    with _connect(room) as socket:
        _joined(socket)
        limiters = get_host_limiters()
        monkeypatch.setattr(limiters.guest_ws_record, "allow", deny)
        monkeypatch.setattr(limiters.guest_ws_record_signal, "allow", deny)
        socket.send_json(_record("Start"))
        assert socket.receive_json() == _error("rate_limited")
        socket.send_json(_record("Live", {"op": "list", "request_id": "r2"}))
        assert socket.receive_json() == {
            **_error("rate_limited"),
            "command_type": "Live",
            "request_id": "r2",
        }
        socket.send_json(_record("Heartbeat"))
        assert _until(socket, lambda f: f.get("command_type") == "Heartbeat")["type"] == "Echo"


@pytest.mark.parametrize(
    ("error", "frame"),
    [
        (LeaseInUseError(), _error("lease_in_use")),
        (RoomFullError("full"), _error("room_full")),
        (RecordAuthzError("private reason"), _error("forbidden")),
    ],
)
def test_command_refusals_keep_the_socket_open(room, monkeypatch, error, frame):
    with _connect(room) as socket:
        _joined(socket)
        _break_heartbeat(monkeypatch, error)
        for _ in range(2):
            socket.send_json(_record("Heartbeat"))
            assert socket.receive_json() == frame


def test_invite_closed_command_ends_the_socket(room, one_slot, monkeypatch, cleanup_calls):
    with _connect(room) as socket:
        echo = _joined(socket)
        _break_heartbeat(monkeypatch, RecordAuthzError("invite_closed"))
        socket.send_json(_record("Heartbeat"))
        assert socket.receive_json() == INVITE_CLOSED
        assert _closed(socket) == (4403, "invite closed")
    assert cleanup_calls == [("disconnect", echo["participant_id"], True)]
    assert _released(room)


def test_quiescing_command_ends_the_loop_and_releases(
    room, one_slot, participants, monkeypatch, cleanup_calls
):
    with _connect(room) as socket:
        echo = _joined(socket)
        _break_heartbeat(monkeypatch, WorkspaceQuiescingError("busy"))
        socket.send_json(_record("Heartbeat"))
        participant = participants[0]
        assert participant.wait_drained(participant.token, time.monotonic() + 10)
        assert cleanup_calls == [("disconnect", echo["participant_id"], True)]
    assert _released(room)


def test_revoked_link_on_a_frame(room, one_slot, monkeypatch, cleanup_calls):
    monkeypatch.setattr(guest_ws_common, "GUEST_SHARE_RECHECK_ON_FRAME_S", 0.0)
    with _connect(room) as socket:
        echo = _joined(socket)
        monkeypatch.setattr(record_share, "_record_still_valid", lambda _token: False)
        socket.send_json(_record("Heartbeat"))
        assert _closed(socket) == (4403, "participant removed or share revoked")
    assert cleanup_calls == [("disconnect", echo["participant_id"], True)]
    assert _released(room)


def test_pump_crash_closes_1011_and_releases(room, one_slot, monkeypatch, cleanup_calls):
    def fail(*_args, **_kwargs):
        raise RuntimeError("boom")

    with _connect(room) as socket:
        echo = _joined(socket)
        monkeypatch.setattr(
            "podcast_mcp.services.record.guest_attach.filter_record_event_for_guest", fail
        )
        _publish(room, {"plane": "record", "type": "Applied"})
        assert _closed(socket) == (1011, "record pump failed")
    assert cleanup_calls == [("disconnect", echo["participant_id"], True)]
    assert _released(room)


def test_workspace_drain_closes_1001_and_releases(room, one_slot, participants, monkeypatch):
    with _connect(room) as socket:
        _joined(socket)
        monkeypatch.setattr(RecordSessionService, "is_current_room", lambda _self: False)
        participant = participants[0]
        deadline = time.monotonic() + 10
        participant.request_drain(participant.token, deadline)
        assert _closed(socket) == (1001, "workspace relocating")
        assert participant.wait_drained(participant.token, deadline)
    assert _released(room)


def test_teardown_waits_for_workers_before_freeing_the_seat_and_slot(room, monkeypatch):
    calls: list[str] = []
    wait = WsQuiesceParticipant.wait_in_flight
    release = guest_ws_common.GuestWsConnection.release
    disconnect = RecordSessionService.disconnect

    async def spy_wait(self):
        calls.append("wait_in_flight")
        await wait(self)

    def spy_release(self):
        calls.append("slot")
        release(self)

    def spy_disconnect(self, *args, **kwargs):
        calls.append("seat")
        return disconnect(self, *args, **kwargs)

    monkeypatch.setattr(WsQuiesceParticipant, "wait_in_flight", spy_wait)
    monkeypatch.setattr(guest_ws_common.GuestWsConnection, "release", spy_release)
    monkeypatch.setattr(RecordSessionService, "disconnect", spy_disconnect)
    with _connect(room) as socket:
        _joined(socket)
    assert calls == ["wait_in_flight", "seat", "slot"]


def test_send_gate_suppresses_outbound_frames_when_participant_removed_in_runtime(
    room, monkeypatch
):
    started: list[guest_ws_common.GuestWsGuard] = []
    start = guest_ws_common.GuestWsConnection.start

    async def capture_guard(self, still_valid, **kwargs):
        guard = await start(self, still_valid, **kwargs)
        started.append(guard)
        return guard

    monkeypatch.setattr(guest_ws_common.GuestWsConnection, "start", capture_guard)
    with _connect(room) as socket:
        _joined(socket)
        assert len(started) == 1
        monkeypatch.setattr(
            RecordSessionService, "participant_not_removed_in_runtime", lambda *_a: False
        )
        room[2].portal.call(started[0].send_json, {"plane": "record", "type": "Keepalive"})
        with pytest.raises(WebSocketDisconnect) as failure:
            socket.receive_json()
        assert (failure.value.code, failure.value.reason) == (4403, "participant removed")


def test_rate_limit_exempts_headphones_ack(room, monkeypatch):
    monkeypatch.setenv("PODCAST_RATE_LIMIT", "1")
    monkeypatch.setenv("PODCAST_GUEST_WS_RECORD_BURST", "1")
    monkeypatch.setenv("PODCAST_GUEST_WS_RECORD_RPM", "0")
    reset_host_limiters_for_tests()
    try:
        with _connect(room) as socket:
            _joined(socket)
            socket.send_json(_record("Start", seq=2))
            assert socket.receive_json() == _error("rate_limited")
            for seq in (3, 4, 5):
                socket.send_json(_record("HeadphonesAck", {"ok": True}, seq=seq))
                while True:
                    frame = socket.receive_json()
                    assert frame.get("type") != "Error", frame
                    if frame.get("type") == "Echo" and frame.get("command_type") == "HeadphonesAck":
                        break
            socket.send_json(_record("Start", seq=6))
            assert socket.receive_json() == _error("rate_limited")
    finally:
        reset_host_limiters_for_tests()


def test_refused_watch_skips_loops_and_releases_resources(
    room, one_slot, monkeypatch, cleanup_calls
):
    started: list[str] = []
    released_attachments: list[bool] = []
    release_attachment = GuestRecordAttachment.release

    async def fail_pump(*_args, **_kwargs):
        started.append("_pump")

    async def fail_keepalive(*_args, **_kwargs):
        started.append("_keepalive")

    async def fail_read(*_args, **_kwargs):
        started.append("_read_frames")

    async def spy_attachment_release(self, *, left: bool):
        released_attachments.append(left)
        await release_attachment(self, left=left)

    monkeypatch.setattr(RecordSessionService, "watch", lambda *_args: None)
    monkeypatch.setattr(GuestRecordSocket, "_pump", fail_pump)
    monkeypatch.setattr(GuestRecordSocket, "_keepalive", fail_keepalive)
    monkeypatch.setattr(GuestRecordSocket, "_read_frames", fail_read)
    monkeypatch.setattr(GuestRecordAttachment, "release", spy_attachment_release)
    with _connect(room, "producer", "?observe=1") as socket:
        assert _closed(socket) == (4429, "too many looking in")
    assert started == []
    assert released_attachments == [False]
    assert cleanup_calls == []
    assert _released(room, "producer")


class _StubWs:
    def __init__(self) -> None:
        self.sent: list[object] = []
        self.closed: list[tuple[int, str]] = []

    async def send_json(self, payload: object) -> None:
        self.sent.append(payload)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed.append((code, reason))


@pytest.mark.asyncio
async def test_pump_exits_cleanly_when_relay_sees_closed_guard(tmp_workspace: Path):
    reset_record_runtime_for_tests()
    project = EpisodeProject.create("pin_pump", str(tmp_workspace))
    project.ensure_dirs()
    workspace = ProjectWorkspace.open(save_project(project))
    created = ShareService(workspace).create_record_room()
    token = created["guest"]["token"]
    share_id = share_id_of(lookup_share(token, kind=SHARE_KIND_RECORD))
    svc = RecordSessionService(workspace.project, session_id=created["session_id"])
    echo, snap = svc.join(
        share_id=share_id,
        role="guest",
        display_name="Ava",
        client_id="c1",
        connection_id="conn1",
        capabilities=["join", "monitor"],
    )
    attachment = GuestRecordAttachment(
        workspace.project,
        session_id=created["session_id"],
        share_id=share_id,
        role="guest",
        client_id="c1",
        connection_id="conn1",
        name="Ava",
        capabilities=["join", "monitor"],
        assistant_made=False,
        watching=False,
    )
    attachment.record = svc
    attachment.seat(echo, snap)

    ws = _StubWs()
    websocket = cast(WebSocket, ws)
    guard = guest_ws_common.GuestWsGuard(websocket, lambda: True)
    await guard.close(1000, "already closed")
    assert guard.closed is True

    send_lock = asyncio.Lock()
    turns = GuestRecordTurns(
        attachment,
        guard,
        run=lambda fn, *a, **kw: asyncio.to_thread(fn, *a, **kw),
        send_lock=send_lock,
        token=token,
        connection_id="conn1",
        classify=lambda exc: guest_ws_error(
            exc, logger=logging.getLogger(__name__), operation="test"
        ),
    )
    conn = guest_ws_common.GuestWsConnection(
        websocket, token, share_id=share_id, gate=None, log_label="record ws"
    )
    admission = RecordAdmission(
        row={"share_id": share_id},
        ws_proj=workspace,
        share_id=share_id,
        role="guest",
        session_id=created["session_id"],
        conn=conn,
    )
    ports = RecordSocketPorts(
        session_service=RecordSessionService,
        share_valid=lambda: True,
        hub=get_hub(),
        send_lock=send_lock,
        keepalive_s=3.0,
        log=logging.getLogger(__name__),
    )
    participant = WsQuiesceParticipant(
        participant_id="record-ws:pin",
        loop=asyncio.get_running_loop(),
    )
    sock = GuestRecordSocket(
        websocket,
        participant,
        admission,
        attachment,
        token=token,
        connection_id="conn1",
        ports=ports,
    )
    queue: asyncio.Queue[dict[str, object]] = asyncio.Queue()
    queue.put_nowait({"plane": "record", "type": "Applied"})
    queue.put_nowait({"plane": "record", "type": "Applied"})

    await asyncio.wait_for(sock._pump(turns, guard, queue), timeout=1.0)
    assert queue.qsize() == 1
    assert ws.sent == []
    assert ws.closed == [(1000, "already closed")]
