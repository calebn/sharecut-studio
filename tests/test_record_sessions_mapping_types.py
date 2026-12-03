import json
import typing
from collections.abc import Mapping
from typing import Any

from podcast_mcp.models import load_project
from podcast_mcp.services.record import sessions
from podcast_mcp.util.atomic_json import write_json_atomic

ID_B = "rec-bbbbbbbbbbbb-0001"
ID_A = "rec-aaaaaaaaaaaa-0001"
ID_NEW = "rec-cccccccccccc-0001"
TAKES = [{"take_index": 0, "recording_ms": 5}]
PEOPLE = [{"participant_id": "p_aa", "display_name": "Zoë", "role": "guest", "track_id": None}]


def _seed(minimal_project, monkeypatch):
    project = load_project(minimal_project)
    workspace = project.workspace_path()
    workspace.mkdir(parents=True, exist_ok=True)
    seed = {
        ID_B: {"session_id": ID_B, "takes": [], "participants": []},
        ID_A: {
            "session_id": ID_A,
            "takes": [{"take_index": 1, "recording_ms": 9}],
            "participants": [
                {"participant_id": "p_bb", "display_name": "Zoë", "role": "host", "track_id": None}
            ],
        },
    }
    write_json_atomic(sessions._summaries_path(workspace), seed, ensure_ascii=False)
    monkeypatch.setattr(
        sessions, "_snapshot", lambda *a, **k: ({"state": "stopped", "takes": [{}]}, {})
    )
    monkeypatch.setattr(sessions, "_takes", lambda *a, **k: TAKES)
    monkeypatch.setattr(sessions, "_participants", lambda *a, **k: PEOPLE)
    return project, workspace, seed


def _entry(session_id):
    return {"session_id": session_id, "takes": TAKES, "participants": PEOPLE}


def test_return_hints():
    hints = typing.get_type_hints
    assert hints(sessions._session_rows)["return"] == Mapping[str, list[dict[str, Any]]]
    assert hints(sessions._read_summaries)["return"] == Mapping[str, dict[str, Any]] | None
    assert hints(sessions._load_summaries)["return"] == Mapping[str, dict[str, Any]]
    assert hints(sessions.list_record_sessions)["return"] == list[dict[str, Any]]


def test_persist_writes_byte_identical_json(minimal_project, monkeypatch, tmp_path):
    project, workspace, seed = _seed(minimal_project, monkeypatch)
    sessions.persist_session_summary(project, ID_NEW)
    expected = tmp_path / "expected.json"
    write_json_atomic(expected, {**seed, ID_NEW: _entry(ID_NEW)}, ensure_ascii=False)
    written = sessions._summaries_path(workspace).read_bytes()
    assert written == expected.read_bytes()
    assert list(json.loads(written)) == [ID_B, ID_A, ID_NEW]


def test_persist_keeps_the_first_summary(minimal_project, monkeypatch):
    project, workspace, _seed_rows = _seed(minimal_project, monkeypatch)
    path = sessions._summaries_path(workspace)
    before = path.read_bytes()
    sessions.persist_session_summary(project, ID_A)
    assert path.read_bytes() == before


def test_persist_does_not_mutate_the_read_result(minimal_project, monkeypatch):
    project, workspace, _seed_rows = _seed(minimal_project, monkeypatch)
    fixed = {ID_B: {"session_id": ID_B, "takes": [], "participants": []}}
    monkeypatch.setattr(sessions, "_read_summaries", lambda *a, **k: fixed)
    sessions.persist_session_summary(project, ID_NEW)
    assert list(fixed) == [ID_B]
    saved = json.loads(sessions._summaries_path(workspace).read_bytes())
    assert saved == {**fixed, ID_NEW: _entry(ID_NEW)}


def test_unreadable_sidecar_is_kept_aside(minimal_project, monkeypatch):
    project, workspace, _seed_rows = _seed(minimal_project, monkeypatch)
    path = sessions._summaries_path(workspace)
    path.write_bytes(b"not json")
    sessions.persist_session_summary(project, ID_NEW)
    aside = list(path.parent.glob(f"{path.name}.corrupt-*"))
    assert len(aside) == 1
    assert aside[0].read_bytes() == b"not json"
    assert json.loads(path.read_bytes()) == {ID_NEW: _entry(ID_NEW)}


def test_read_summaries_drops_non_dict_rows(minimal_project, monkeypatch):
    _project, workspace, seed = _seed(minimal_project, monkeypatch)
    path = sessions._summaries_path(workspace)
    write_json_atomic(path, {**seed, "bad1": 5, "bad2": [], "bad3": None}, ensure_ascii=False)
    out = sessions._read_summaries(workspace)
    assert out == seed
    assert list(out) == [ID_B, ID_A]


def test_read_summaries_rejects_a_top_level_list(minimal_project, monkeypatch):
    _project, workspace, _seed_rows = _seed(minimal_project, monkeypatch)
    sessions._summaries_path(workspace).write_text("[1, 2]", encoding="utf-8")
    assert sessions._read_summaries(workspace) is None
    assert sessions._load_summaries(workspace) == {}


def test_list_record_sessions_reads_saved_summaries(minimal_project, monkeypatch):
    project, _workspace, seed = _seed(minimal_project, monkeypatch)
    monkeypatch.setattr(sessions, "_snapshot", lambda *a, **k: ({}, {}))
    monkeypatch.setattr(sessions, "_session_rows", lambda *a, **k: {ID_B: [], ID_A: []})
    out = sessions.list_record_sessions(project)
    by_id = {row["session_id"]: row for row in out}
    assert set(by_id) == {ID_A, ID_B}
    assert by_id[ID_A]["takes"] == seed[ID_A]["takes"]
    assert by_id[ID_A]["participants"] == seed[ID_A]["participants"]
    assert by_id[ID_B]["takes"] == []
    assert all(type(row) is dict for row in out)
