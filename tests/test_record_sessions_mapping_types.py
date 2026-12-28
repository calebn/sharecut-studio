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
TAKE_RAW = {
    "take_index": 0,
    "session_start_wall_ms": 1_000,
    "session_start_iso": "2026-01-01T00:00:01Z",
    "stopped_wall_ms": 1_005,
    "pauses": [],
    "consented_participant_ids": ["p_aa"],
    "segment_reports": {},
}
TAKES = [
    {
        "take_index": 0,
        "recording_ms": 5,
        "started_wall_ms": 1_000,
        "session_start_wall_ms": 1_000,
        "session_start_iso": "2026-01-01T00:00:01Z",
        "stopped_wall_ms": 1_005,
        "paused_ms": 0,
        "pauses": [],
        "consented_participants": ["p_aa"],
        "consented_participant_ids": ["p_aa"],
        "segment_reports": {},
        "consent_windows": {},
    }
]
PEOPLE = [
    {
        "participant_id": "p_aa",
        "display_name": "Zoë",
        "role": "guest",
        "track_id": None,
        "removed": False,
        "consented": True,
        "consented_wall_ms": 550,
        "consented_takes": [0],
        "joined_wall_ms": 500,
    }
]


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
        sessions,
        "_snapshot",
        lambda *a, **k: (
            {
                "state": "stopped",
                "target": {"kind": "end"},
                "takes": [TAKE_RAW],
                "participants": [
                    {
                        "participant_id": "p_aa",
                        "display_name": "Zoë",
                        "role": "guest",
                        "removed": False,
                        "consented": True,
                        "consented_wall_ms": 550,
                        "joined_wall_ms": 500,
                    }
                ],
            },
            {},
        ),
    )
    return project, workspace, seed


def _entry(session_id):
    return {
        "session_id": session_id,
        "target": {"kind": "end"},
        "takes": TAKES,
        "participants": PEOPLE,
        "track_choices": {},
    }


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


def test_persist_keeps_identical_summary_and_updates_on_change(minimal_project, monkeypatch):
    project, workspace, _seed_rows = _seed(minimal_project, monkeypatch)
    sessions.persist_session_summary(project, ID_NEW)
    path = sessions._summaries_path(workspace)
    before = path.read_bytes()
    sessions.persist_session_summary(project, ID_NEW)
    assert path.read_bytes() == before

    take_2 = {**TAKE_RAW, "take_index": 1}
    monkeypatch.setattr(
        sessions,
        "_snapshot",
        lambda *a, **k: (
            {
                "state": "stopped",
                "target": {"kind": "end"},
                "takes": [TAKE_RAW, take_2],
                "participants": [
                    {
                        "participant_id": "p_aa",
                        "display_name": "Zoë",
                        "role": "guest",
                        "removed": False,
                        "consented": True,
                        "consented_wall_ms": 550,
                        "joined_wall_ms": 500,
                    }
                ],
            },
            {"p_aa": "track_1"},
        ),
    )
    sessions.persist_session_summary(project, ID_NEW)
    updated = json.loads(path.read_bytes())[ID_NEW]
    assert [t["take_index"] for t in updated["takes"]] == [0, 1]
    assert updated["track_choices"] == {"p_aa": "track_1"}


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
    assert by_id[ID_A]["participants"] == [
        {
            **seed[ID_A]["participants"][0],
            "recovery_status": "received",
            "missing_takes": [],
            "landed_takes": [],
            "land_failed_takes": [],
            "not_recorded_takes": [],
            "undone_takes": [],
            "held_takes": [],
            "conflict_reason": None,
            "recovery_link": None,
            "room_tone": None,
            "recorded_until": [],
            "video": None,
        }
    ]
    assert by_id[ID_B]["takes"] == []
    assert all(type(row) is dict for row in out)
