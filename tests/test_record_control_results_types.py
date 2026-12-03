import ast
import dataclasses
import typing
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.routes import record_host
from podcast_mcp.gui.routes.record_host import (
    RecordAssignTrackBody,
    RecordCommandBody,
    RecordDiscardTakeBody,
    get_host_record_tracks,
    post_host_record_assign_track,
    post_host_record_discard_take,
    post_host_record_land,
    post_record_command,
)
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record import control_results as results
from podcast_mcp.services.record.commands import RecordCommand
from podcast_mcp.services.record.control import RecordControlService
from podcast_mcp.services.record.control_results import RecordTracks
from podcast_mcp.services.record.service import (
    RecordSessionService,
    next_record_client_seq,
    reset_record_runtime_for_tests,
)
from podcast_mcp.services.record.track_match import TrackMatch

SENT = {"participants": [], "state": "lobby"}

MAPPING_METHODS = [
    "snapshot",
    "start",
    "pause",
    "resume",
    "stop",
    "room_tone_countdown",
    "set_target",
    "set_guests_see_notes",
    "marker",
    "land",
    "discard_take",
    "assign_track",
    "submit_host",
    "_host",
]


class _FakeControl:
    def __init__(self, _ws):
        pass

    def submit_host(self, *_a):
        return SENT

    def land(self, *_a):
        return SENT

    def discard_take(self, *_a):
        return SENT

    def tracks(self, *_a):
        return SENT

    def assign_track(self, *_a):
        return SENT


class _FakeWorkspace:
    @staticmethod
    def open(_path):
        return object()


def test_module_has_no_future_import():
    tree = ast.parse(Path(results.__file__).read_text(encoding="utf-8"))
    imports = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert "__future__" not in {n.module for n in imports}


def test_typed_dicts_come_from_typing_extensions():
    source = Path(results.__file__).read_text(encoding="utf-8")
    assert "from typing_extensions import TypedDict" in source


def test_tracks_is_closed():
    assert RecordTracks.__required_keys__ == frozenset({"participants"})
    assert RecordTracks.__optional_keys__ == frozenset()


def test_tracks_hints_are_pinned():
    assert typing.get_type_hints(RecordTracks) == {"participants": list[dict[str, Any]]}


def test_module_defines_only_the_closed_type():
    public = {
        name
        for name, value in vars(results).items()
        if not name.startswith("_")
        and getattr(value, "__module__", results.__name__) == results.__name__
    }
    assert public == {"RecordTracks"}


def test_tracks_return_hint_is_the_closed_type():
    hints = typing.get_type_hints(RecordControlService.tracks)
    assert hints["return"] is RecordTracks


@pytest.mark.parametrize("name", MAPPING_METHODS)
def test_control_return_hints(name):
    hints = typing.get_type_hints(getattr(RecordControlService, name))
    assert hints["return"] == Mapping[str, Any]


def test_tracks_runtime_matches_the_closed_type(minimal_project, sample_wav, monkeypatch):
    reset_record_runtime_for_tests()
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    room = ShareService(ws).create_record_room()
    RecordSessionService(ws.project, session_id=room["session_id"]).submit(
        RecordCommand.parse(
            command_type="Join",
            payload={"display_name": "Host"},
            client_id="c-p_host",
            role="host",
            participant_id="p_host",
            client_seq=next_record_client_seq(),
        ),
        now_wall_ms=0,
    )
    out = RecordControlService(ws).tracks()
    assert type(out) is dict
    assert set(out) == set(RecordTracks.__annotations__)
    assert out["participants"]
    fields = {f.name for f in dataclasses.fields(TrackMatch)}
    for row in out["participants"]:
        assert type(row) is dict
        assert set(row) == fields
    monkeypatch.delenv("PODCAST_SESSION_AUTHZ", raising=False)
    client = TestClient(create_app())
    resp = client.get("/api/record/tracks", params={"path": str(minimal_project)})
    assert resp.json() == out


@pytest.mark.parametrize(
    "call",
    [
        lambda: post_record_command(RecordCommandBody(path="x", command_type="Pause"), None),
        lambda: post_host_record_land(None, path="x"),
        lambda: post_host_record_discard_take(RecordDiscardTakeBody(path="x", take_index=0), None),
        lambda: get_host_record_tracks(None, path="x"),
        lambda: post_host_record_assign_track(
            RecordAssignTrackBody(path="x", participant_id="p", track="new"), None
        ),
    ],
    ids=["command", "land", "discard_take", "tracks", "assign_track"],
)
def test_routes_copy_control_results(call, monkeypatch):
    monkeypatch.setattr(record_host, "resolve_project", lambda p, r=None: Path(p))
    monkeypatch.setattr(record_host, "ProjectWorkspace", _FakeWorkspace)
    monkeypatch.setattr(record_host, "RecordControlService", _FakeControl)
    out = call()
    assert type(out) is dict
    assert out == SENT
    assert out is not SENT
