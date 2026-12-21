from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlencode

from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app
from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import ShareService
from podcast_mcp.services.record import HOST_PARTICIPANT_ID
from podcast_mcp.services.record.service import reset_record_runtime_for_tests


def _project(tmp_workspace: Path) -> Path:
    project = EpisodeProject.create("pin_episode", str(tmp_workspace))
    project.ensure_dirs()
    return save_project(project)


def _url(path: Path, **extra: str) -> str:
    return "/api/host/ws?" + urlencode(
        {"path": str(path), "client_id": "pin-host", "document_client_id": "pin-doc", **extra}
    )


def _until(socket, predicate, limit: int = 40) -> dict:
    for _ in range(limit):
        frame = socket.receive_json()
        if predicate(frame):
            return frame
    raise AssertionError("expected frame not received")


def _hello(socket) -> None:
    first, second = socket.receive_json(), socket.receive_json()
    assert (first["plane"], first["type"]) == ("session", "Snapshot")
    assert (second["plane"], second["type"]) == ("document", "Snapshot")
    return first, second


def test_session_command_echo_and_unknown_type_is_ignored(tmp_workspace):
    path = _project(tmp_workspace)
    with TestClient(create_app()).websocket_connect(_url(path)) as socket:
        _hello(socket)
        socket.send_json({"plane": "session", "type": "Nonsense"})
        socket.send_json(
            {
                "plane": "session",
                "type": "Command",
                "command_type": "SetPlayhead",
                "payload": {"playhead_sec": 3.5},
                "client_seq": 10,
            }
        )
        echo = _until(socket, lambda f: f.get("type") == "Echo")
        assert echo["plane"] == "session"
        assert echo["client_id"] == "pin-host"
        assert echo["snapshot"]["playhead_sec"] == 3.5


def test_bad_command_answers_invalid_message_and_socket_stays_open(tmp_workspace):
    path = _project(tmp_workspace)
    with TestClient(create_app()).websocket_connect(_url(path)) as socket:
        _hello(socket)
        socket.send_json({"plane": "session", "type": "Command", "payload": {}})
        error = _until(socket, lambda f: f.get("type") == "Error")
        assert (error["plane"], error["code"]) == ("session", "invalid_message")
        assert "client_seq" in error["detail"]
        socket.send_json({"type": "RosterRequest"})
        roster = _until(socket, lambda f: f.get("plane") == "session" and f.get("type") != "Error")
        assert roster["plane"] == "session"


def test_non_object_and_document_plane_frames_are_dropped(tmp_workspace):
    path = _project(tmp_workspace)
    with TestClient(create_app()).websocket_connect(_url(path)) as socket:
        _hello(socket)
        socket.send_text(json.dumps([1, 2]))
        socket.send_json({"plane": "document", "type": "Command", "command_type": "SetPlayhead"})
        socket.send_json({"type": "ViewerState", "snapshot": 5})
        error = _until(socket, lambda f: f.get("type") == "Error")
        assert (error["plane"], error["code"]) == ("session", "invalid_viewer_state")


def test_record_frames_without_a_room_are_ignored_and_no_room_snapshot_sent_once(tmp_workspace):
    reset_record_runtime_for_tests()
    path = _project(tmp_workspace)
    with TestClient(create_app()).websocket_connect(_url(path)) as socket:
        _hello(socket)
        none = _until(socket, lambda f: f.get("plane") == "record")
        assert none["type"] == "Snapshot" and none["snapshot"] is None
        socket.send_json({"type": "Record", "command_type": "Consent", "payload": {}})
        socket.send_json({"type": "Nonsense"})
        socket.send_json(
            {
                "type": "Command",
                "command_type": "SetPlayhead",
                "payload": {"playhead_sec": 1.0},
                "client_seq": 5,
            }
        )
        frames = []
        while True:
            frame = socket.receive_json()
            frames.append(frame)
            if frame.get("type") == "Echo":
                break
        assert [f for f in frames if f["plane"] == "record"] == []


def test_host_joins_a_room_and_record_commands_route_to_it(tmp_workspace):
    reset_record_runtime_for_tests()
    path = _project(tmp_workspace)
    workspace = ProjectWorkspace.open(path)
    created = ShareService(workspace).create_record_room()
    with TestClient(create_app()).websocket_connect(_url(path, label="Pin")) as socket:
        _hello(socket)
        echo = _until(socket, lambda f: f.get("plane") == "record" and f.get("type") == "Echo")
        assert echo["client_id"] == "pin-host"
        assert echo["participant_id"] == HOST_PARTICIPANT_ID
        snap = _until(socket, lambda f: f.get("plane") == "record" and f.get("type") == "Snapshot")
        assert snap["snapshot"]["state"] == "lobby"
        assert any(
            p["participant_id"] == HOST_PARTICIPANT_ID for p in snap["snapshot"]["participants"]
        )
        assert created["session_id"]
        socket.send_json(
            {"type": "Record", "command_type": "NoSuchCommand", "payload": {}, "client_seq": 2}
        )
        error = _until(socket, lambda f: f.get("plane") == "record" and f.get("type") == "Error")
        assert error["code"] in {"invalid_state", "forbidden"}
