from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tests.video_fixtures import talk_project

from actors import HOST_AGENT, guest_actor
from podcast_mcp.models import EpisodeProject, Program, load_project, save_project
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync import policy as gate_policy
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.host_submit import (
    submit_host_command_result,
    submit_host_document_command,
)
from podcast_mcp.util.coded_error import CodedError

REPLY_KEYS = {"changed", "switch_count", "summary", "history_head_id", "edit_head_id"}


def _saved(tmp_path: Path, project: EpisodeProject) -> Path:
    project.meta.workspace_dir = str(tmp_path.resolve())
    return save_project(project)


def _manual(tmp_path: Path) -> Path:
    return _saved(tmp_path, talk_project(enabled=False))


def _send(path: Path, command: str, payload: dict[str, Any]) -> dict[str, Any]:
    return dict(submit_host_command_result(path, command, payload))


def _program(path: Path) -> Program:
    return load_project(path).timeline.program


def _entries(path: Path) -> int:
    return len(load_project(path).history.entries)


def _undo(path: Path) -> None:
    head = load_project(path).history.head_id()
    submit_host_document_command(path, "UndoHistory", {"expected_head_id": head})


def _types(path: Path) -> list[str]:
    return [row["type"] for row in DocumentSyncService.open(str(path)).store.commands_after(0)]


def _refused(path: Path, command: str, payload: dict[str, Any]) -> str:
    with pytest.raises(CodedError) as raised:
        _send(path, command, payload)
    return raised.value.code


def test_auto_directs_the_show_in_one_undo_step(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    before = _program(path)

    reply = _send(path, "SetProgramMode", {"mode": "auto"})

    assert set(reply) == REPLY_KEYS
    assert reply["changed"] is True
    assert reply["summary"] == f"Director made {reply['switch_count']} switches"
    after = _program(path)
    assert after.director.enabled is True
    assert after.shots != before.shots
    assert reply["history_head_id"] == load_project(path).history.head_id()
    assert _types(path) == ["SetProgramMode"]
    _undo(path)
    assert _program(path).model_dump_json() == before.model_dump_json()


def test_the_same_mode_twice_changes_nothing_the_second_time(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _send(path, "SetProgramMode", {"mode": "auto"})
    entries, program = _entries(path), _program(path).model_dump_json()

    again = _send(path, "SetProgramMode", {"mode": "auto"})

    assert again["changed"] is False
    assert _entries(path) == entries
    assert _program(path).model_dump_json() == program


def test_manual_keeps_the_shots_as_they_are(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _send(path, "SetProgramMode", {"mode": "auto"})
    directed = _program(path).shots

    reply = _send(path, "SetProgramMode", {"mode": "manual"})

    assert reply["changed"] is True
    assert _program(path).director.enabled is False
    assert _program(path).shots == directed


def test_auto_without_cameras_is_refused(tmp_path: Path) -> None:
    project = talk_project(enabled=False)
    project.timeline.cameras = []
    path = _saved(tmp_path, project)
    assert _refused(path, "SetProgramMode", {"mode": "auto"}) == "project_has_no_video"


def test_director_settings_on_an_audio_only_project_are_refused(tmp_path: Path) -> None:
    project = talk_project(enabled=False)
    project.timeline.cameras = []
    path = _saved(tmp_path, project)
    entries = _entries(path)
    assert _refused(path, "SetDirectorParams", {"min_shot_sec": 3.0}) == "project_has_no_video"
    assert _entries(path) == entries


def test_a_program_mode_with_an_unknown_field_is_refused(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    assert _refused(path, "SetProgramMode", {"mode": "auto", "x": 1}) == "invalid_payload"


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({}, "director_params_empty"),
        ({"min_shot_sec": 4.0, "max_shot_sec": 6.0}, "invalid_director_params"),
        ({"max_shot_sec": 1.5}, "invalid_director_params"),
        ({"min_shot_sec": -1.0}, "invalid_payload"),
        ({"cut_lead": 0.1}, "invalid_payload"),
    ],
)
def test_bad_director_settings_are_refused(tmp_path: Path, payload: dict, code: str) -> None:
    path = _manual(tmp_path)
    before = _program(path).model_dump_json()
    assert _refused(path, "SetDirectorParams", payload) == code
    assert _program(path).model_dump_json() == before


def test_a_recut_window_change_alone_does_not_re_direct(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _send(path, "SetProgramMode", {"mode": "auto"})
    shots = _program(path).shots

    reply = _send(path, "SetDirectorParams", {"recut_window_sec": 8.0})

    assert reply["changed"] is True
    assert _program(path).director.recut_window_sec == 8.0
    assert _program(path).shots == shots


def test_a_shot_length_change_in_auto_re_directs_around_locked_shots(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _send(path, "SetProgramMode", {"mode": "auto"})
    project = load_project(path)
    shots = project.timeline.program.shots
    shots[3] = shots[3].model_copy(update={"source": "pinned"})
    shots[7] = shots[7].model_copy(update={"reviewed": True})
    save_project(project)
    kept = [shots[3], shots[7]]

    reply = _send(path, "SetDirectorParams", {"min_shot_sec": 3.0, "max_shot_sec": 8.0})

    after = _program(path).shots
    assert reply["changed"] is True
    assert after != shots
    assert all(s in after for s in kept)
    assert max(s.end - s.start for s in after if s.source == "auto") <= 8.0 + 1e-6


def test_a_host_agent_change_waits_for_the_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gate_policy, "HOST_AGENT_GATE_ROW", "host_agent")
    path = _manual(tmp_path)
    before = _program(path).model_dump_json()
    known = {e.id for e in load_project(path).edit_decisions}

    DocumentSyncService.open(str(path)).submit(
        DocumentCommand(
            type="SetProgramMode",
            payload={"mode": "auto"},
            client_id="agent",
            client_seq=None,
            role="agent",
        ),
        actor=HOST_AGENT,
    )

    held = [e for e in load_project(path).edit_decisions if e.id not in known]
    assert _program(path).model_dump_json() == before
    assert len(held) == 1
    assert held[0].command_proposal is not None


@pytest.mark.parametrize("role", ["viewer", "commenter", "editor"])
def test_a_share_role_is_refused(tmp_path: Path, role: str) -> None:
    path = _manual(tmp_path)
    with pytest.raises(PermissionError) as raised:
        DocumentSyncService.open(str(path)).submit(
            DocumentCommand(
                type="SetDirectorParams",
                payload={"recut_window_sec": 8.0},
                client_id="guest",
                client_seq=1,
                role="guest",
            ),
            actor=guest_actor(capabilities_for_role(role)),
        )
    assert raised.value.code == "share_capability_required"
