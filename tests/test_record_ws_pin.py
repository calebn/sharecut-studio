from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from podcast_mcp.gui.routes.ws_quiescence import WsQuiesceParticipant
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.services.app import ProjectWorkspace, QuiesceRefused, WorkspaceQuiescingError
from podcast_mcp.services.collaboration import ShareService
from podcast_mcp.services.record import (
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
from podcast_mcp.services.session_sync import get_hub
from podcast_mcp.util.coded_error import GENERIC_GUEST_MESSAGE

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
        (RuntimeError("boom"), [], (1011, "internal error")),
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
        assert _closed(socket) == (1011, "internal error")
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


def test_room_move_is_refused_only_while_this_room_is_open(room, monkeypatch):
    participants: list[WsQuiesceParticipant] = []
    register = WsQuiesceParticipant.register

    def spy(self, path):
        participants.append(self)
        return register(self, path)

    monkeypatch.setattr(WsQuiesceParticipant, "register", spy)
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
