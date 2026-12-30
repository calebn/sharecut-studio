"""No edit is lost, made twice or stuck when a synced file, a full disk or a crash gets in between."""

from __future__ import annotations

import errno
import itertools
import json
import sqlite3
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from edit_wire_helpers import build_workspace
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project
from podcast_mcp.models.history import HISTORY_ENTRY_LIMIT
from podcast_mcp.project import newer_history, object_sweep, store
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.handlers import context_writes
from podcast_mcp.services.session_sync import SyncStore, drop_cached_stores_under

_SEQ = itertools.count(1)


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(), raise_server_exceptions=False)


@pytest.fixture
def episode(tmp_path: Path) -> Path:
    with store.write_grant(store.WriteGrantKind.DISPATCHER):
        return build_workspace(tmp_path, approve=("m1",)).path


def _post(client: TestClient, path: Path, kind: str, payload: dict[str, Any], **over: Any) -> Any:
    body = {"type": kind, "payload": payload, "client_id": "web", "client_seq": next(_SEQ), **over}
    return client.post("/api/document/command", params={"path": str(path)}, json=body)


def _comment(client: TestClient, path: Path, text: str) -> Any:
    return _post(client, path, "AddComment", {"body": text, "author": "Ana", "timeline_start": 0.5})


def _comments(path: Path) -> list[str]:
    return [comment.body for comment in ProjectWorkspace.open(path).project.comments]


def _snapshots(path: Path) -> list[Any]:
    return ProjectWorkspace.open(path).project.history.snapshots


def _older_file_comes_back(client: TestClient, path: Path, edits: int) -> None:
    _comment(client, path, "yesterday")
    older = path.read_bytes()
    for n in range(edits):
        assert _comment(client, path, f"today {n}").status_code == 200
    path.write_bytes(older)


def test_the_edits_that_an_older_file_lacks_stay_in_history(
    client: TestClient, episode: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _older_file_comes_back(client, episode, 3)
    assert _comments(episode) == ["yesterday"]
    (found,) = _snapshots(episode)
    assert (found.name, found.author) == (newer_history.FOUND_NAME, newer_history.FOUND_IN_HISTORY)

    monkeypatch.setattr(object_sweep, "SWEEP_INTERVAL_SEC", 0.0)
    monkeypatch.setattr(object_sweep, "GRACE_SEC", 0.0)
    assert _comment(client, episode, "after").status_code == 200
    assert _comment(client, episode, "after that").status_code == 200
    assert [saved.id for saved in _snapshots(episode)] == [found.id]

    head = ProjectWorkspace.open(episode).project.history.head_id()
    back = {"target": {"snapshot_id": found.id}, "expected_head_id": head}
    assert _post(client, episode, "RestoreHistory", back).status_code == 200
    assert _comments(episode) == ["yesterday", "today 0", "today 1", "today 2"]


def test_a_named_snapshot_that_an_older_file_lacks_stays(client: TestClient, episode: Path) -> None:
    _comment(client, episode, "yesterday")
    older = episode.read_bytes()
    for n in range(3):
        _comment(client, episode, f"today {n}")
    assert _post(client, episode, "SaveSnapshot", {"name": "Before lunch"}).status_code == 200
    episode.write_bytes(older)
    names = [newer_history.FOUND_NAME, "Before lunch"]
    assert sorted(saved.name for saved in _snapshots(episode)) == names


def test_a_version_found_before_makes_room_for_the_one_that_has_it(
    client: TestClient, episode: Path
) -> None:
    _comment(client, episode, "base")
    for _ in range(3):
        older = episode.read_bytes()
        for n in range(3):
            _comment(client, episode, f"c{n}")
        newer, index = episode.read_bytes(), (episode.parent / "history/index.json").read_bytes()
        episode.write_bytes(older)
        assert _comment(client, episode, "on the older file").status_code == 200
        assert len(_snapshots(episode)) == 1
        episode.write_bytes(newer)
        (episode.parent / "history/index.json").write_bytes(index)


def test_two_versions_that_went_separate_ways_have_two_names(
    client: TestClient, episode: Path
) -> None:
    _comment(client, episode, "base")
    for _ in range(2):
        older = episode.read_bytes()
        for n in range(3):
            _comment(client, episode, f"c{n}")
        episode.write_bytes(older)
        _comment(client, episode, "on the older file")
    names = [saved.name for saved in _snapshots(episode)]
    assert names == [newer_history.FOUND_NAME, f"{newer_history.FOUND_NAME} 2"]


def test_a_found_version_that_someone_named_stays(client: TestClient, episode: Path) -> None:
    _comment(client, episode, "base")
    older = episode.read_bytes()
    for n in range(3):
        _comment(client, episode, f"c{n}")
    newer = episode.read_bytes()
    episode.write_bytes(older)
    (found,) = _snapshots(episode)
    named = {"snapshot_id": found.id, "name": "Keep me"}
    assert _post(client, episode, "RenameSnapshot", named).status_code == 200
    older = episode.read_bytes()
    episode.write_bytes(newer)
    for n in range(3):
        _comment(client, episode, f"d{n}")
    episode.write_bytes(older)
    names = [saved.name for saved in _snapshots(episode)]
    assert names == ["Keep me", newer_history.FOUND_NAME]


def test_a_found_version_stays_beside_one_with_fewer_edits(
    client: TestClient, episode: Path
) -> None:
    _comment(client, episode, "base")
    base = episode.read_bytes()
    for n in range(6):
        _comment(client, episode, f"c{n}")
    newer = episode.read_bytes()
    episode.write_bytes(base)
    _comment(client, episode, "on the older file")
    older, (most,) = episode.read_bytes(), _snapshots(episode)
    episode.write_bytes(newer)
    _comment(client, episode, "c6")
    for _ in range(3):
        head = ProjectWorkspace.open(episode).project.history.head_id()
        assert _post(client, episode, "UndoHistory", {"expected_head_id": head}).status_code == 200
    episode.write_bytes(older)
    assert _snapshots(episode)[0].id == most.id
    assert len(_snapshots(episode)) == 2


def test_turns_of_two_project_files_list_nothing(client: TestClient, episode: Path) -> None:
    _comment(client, episode, "base")
    older = episode.read_bytes()
    for n in range(3):
        _comment(client, episode, f"c{n}")
    episode.with_name("episode 2.sharecut").write_bytes(episode.read_bytes())
    episode.write_bytes(older)
    assert _snapshots(episode) == []


def test_the_history_limit_keeps_the_file_of_a_found_version(
    client: TestClient, episode: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _older_file_comes_back(client, episode, 3)
    monkeypatch.setattr(store, "HISTORY_ENTRY_LIMIT", 3)
    for n in range(6):
        assert _comment(client, episode, f"d{n}").status_code == 200
    (found,) = _snapshots(episode)
    assert store.stored_snapshot_document(episode, found.id)


def test_a_found_version_can_be_printed_before_the_next_edit(
    client: TestClient, episode: Path
) -> None:
    _older_file_comes_back(client, episode, 3)
    assert store.stored_snapshot_document(episode, _snapshots(episode)[0].id)


def test_a_step_that_never_reached_the_project_is_no_other_version(
    client: TestClient, episode: Path
) -> None:
    """An app that stops between the index and the project leaves one commit's steps (#576)."""
    _older_file_comes_back(client, episode, 1)
    assert _snapshots(episode) == []


def test_an_undone_step_is_no_other_version(client: TestClient, episode: Path) -> None:
    for n in range(4):
        _comment(client, episode, f"c{n}")
    for _ in range(4):
        head = ProjectWorkspace.open(episode).project.history.head_id()
        _post(client, episode, "UndoHistory", {"expected_head_id": head})
    _comment(client, episode, "again")
    assert _snapshots(episode) == []


@pytest.mark.parametrize("copy", [True, False])
def test_the_history_limit_keeps_the_steps_of_a_second_project_file(
    client: TestClient, episode: Path, monkeypatch: pytest.MonkeyPatch, copy: bool
) -> None:
    for n in range(4):
        _comment(client, episode, f"c{n}")
    other = episode.with_name("episode (Ana's conflicted copy).sharecut")
    named = load_project(episode).history.entries
    if copy:
        other.write_bytes(episode.read_bytes())
    assert HISTORY_ENTRY_LIMIT > 3
    monkeypatch.setattr(store, "HISTORY_ENTRY_LIMIT", 3)
    for n in range(6):
        assert _comment(client, episode, f"d{n}").status_code == 200
    kept = [(episode.parent / entry.snapshot_file).is_file() for entry in named]
    assert all(kept) if copy else not any(kept)


def _pages_lost(data: bytes) -> bytes:
    return data[:4096] + b"z" * 8192 + data[12288:]


@pytest.mark.parametrize("damage", [lambda b: b[: len(b) // 2], lambda b: b"x" * 9000, _pages_lost])
def test_a_damaged_edit_journal_is_set_aside(
    client: TestClient, episode: Path, damage: Any
) -> None:
    seq = _comment(client, episode, "one").json()["server_seq"]
    journal = episode.parent / "artifacts" / "session" / "document.db"
    drop_cached_stores_under(episode.parent)
    journal.write_bytes(damage(journal.read_bytes()))

    state = client.get("/api/document/state", params={"path": str(episode)})
    assert state.status_code == 200
    second = _comment(client, episode, "two")
    assert second.json()["server_seq"] > seq, "an open page ignores an edit that looks old"
    assert _comment(client, episode, "three").status_code == 200
    assert _comments(episode) == ["one", "two", "three"]
    assert len(list(journal.parent.glob("document.db.damaged-*"))) == 1


def test_an_edit_sent_again_after_the_journal_was_damaged_is_made_once(
    client: TestClient, episode: Path
) -> None:
    _comment(client, episode, "one")
    again = {"command_id": "cmd-two", "client_seq": 900}
    payload = {"body": "two", "author": "Ana", "timeline_start": 0.5}
    assert _post(client, episode, "AddComment", payload, **again).status_code == 200
    journal = episode.parent / "artifacts" / "session" / "document.db"
    drop_cached_stores_under(episode.parent)
    journal.write_bytes(journal.read_bytes()[:9000])
    assert _post(client, episode, "AddComment", payload, **again).status_code == 200
    assert _comments(episode) == ["one", "two"]


def test_a_disk_that_fills_up_after_the_save_says_that_the_edit_is_in(
    client: TestClient, episode: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _comment(client, episode, "one")
    real = SyncStore.append_and_apply

    def full(self: SyncStore, **row: Any) -> Any:
        error = sqlite3.OperationalError("database or disk is full")
        error.sqlite_errorcode = sqlite3.SQLITE_FULL
        raise error

    monkeypatch.setattr(SyncStore, "append_and_apply", full)
    refused = _comment(client, episode, "two")
    assert refused.status_code == 507
    assert refused.headers["x-sharecut-error-code"] == "project_saved_write_failed"
    assert refused.json()["detail"].startswith("Your change is saved, but the disk is full")
    monkeypatch.setattr(SyncStore, "append_and_apply", real)
    assert _comments(episode) == ["one", "two"]


def test_a_disk_that_is_full_before_the_save_says_try_again(
    client: TestClient, episode: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_a: Any, **_k: Any) -> Any:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(store, "save_project", full)
    refused = _comment(client, episode, "one")
    assert (refused.status_code, "then try again" in refused.json()["detail"]) == (507, True)


_GLOSSARY = ("AddGlossaryEntry", {"heard": "wazoo", "corrected": "Wazzu"})
_VOCABULARY = (
    "SetTranscriptVocabulary",
    {"terms": ["Wazzu"], "guest_names": [], "base_revision": None},
)


@pytest.mark.parametrize(("kind", "payload"), [_GLOSSARY, _VOCABULARY])
def test_a_word_list_suggestion_that_got_in_before_a_crash_can_be_approved(
    client: TestClient,
    episode: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    payload: dict[str, Any],
) -> None:
    assert _post(client, episode, kind, payload, role="agent").status_code == 200
    ids = [e.id for e in load_project(episode).edit_decisions if e.command_proposal]
    assert len(ids) == 1

    class Killed(BaseException):
        pass

    def killed(_project: Any) -> None:
        raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(context_writes, "settle_without_step", killed)
        patch.setattr(context_writes, "write_bytes_atomic", lambda *_a: None)
        patch.setattr(Path, "unlink", lambda *_a, **_k: None)
        with suppress(Killed):
            _post(client, episode, "ApproveEdits", {"ids": ids})
    words = episode.parent / "transcript_context.yaml"
    assert "Wazzu" in words.read_text(encoding="utf-8")

    result = _post(client, episode, "ApproveEdits", {"ids": ids}).json()
    assert result["command"]["payload"]["result"]["approved_ids"] == ids, json.dumps(result)
    assert not [e for e in load_project(episode).edit_decisions if e.command_proposal]


@pytest.mark.parametrize("raw", [b"terms: [foo\n  bar: {", b"terms:\n- \xff\xfe\n"])
def test_a_word_list_that_can_not_be_read_is_named(
    client: TestClient, episode: Path, raw: bytes
) -> None:
    (episode.parent / "transcript_context.yaml").write_bytes(raw)
    refused = _post(client, episode, *_VOCABULARY)
    assert refused.status_code == 400
    assert "transcript_context.yaml can't be read: there is a mistake on line" in refused.text
