"""No edit is lost, made twice or stuck when a synced file, a full disk or a crash gets in between."""

from __future__ import annotations

import errno
import io
import itertools
import json
import os
import sqlite3
import zipfile
from contextlib import suppress
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from edit_wire_helpers import build_workspace
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import EpisodeProject, load_project
from podcast_mcp.models.history import HISTORY_ENTRY_LIMIT
from podcast_mcp.project import newer_history, object_sweep, store
from podcast_mcp.project.archive import project_archive
from podcast_mcp.project.damaged_file import restore_damaged_file
from podcast_mcp.project.history import manager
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


def _comment_and_sweep(client: TestClient, path: Path, text: str) -> None:
    """An edit an hour after the last sweep: what nothing names goes, blobs included."""
    swept = object_sweep.sweep_state_path(path.parent)
    swept.unlink(missing_ok=True)
    orphan = path.parent / "history" / "snapshots" / f"{'0' * 12}.json"
    orphan.write_text("{}", encoding="utf-8")
    for blob in (path.parent / "objects").iterdir():
        os.utime(blob, (0, 0))
    assert _comment(client, path, text).status_code == 200
    assert swept.is_file() and not orphan.exists(), "the sweep did not run"


def _go_back(client: TestClient, path: Path, snapshot_id: str) -> None:
    head = ProjectWorkspace.open(path).project.history.head_id()
    back = {"target": {"snapshot_id": snapshot_id}, "expected_head_id": head}
    assert _post(client, path, "RestoreHistory", back).status_code == 200


def test_the_edits_that_an_older_file_lacks_stay_in_history(
    client: TestClient, episode: Path
) -> None:
    _older_file_comes_back(client, episode, 3)
    assert _comments(episode) == ["yesterday"]
    (found,) = _snapshots(episode)
    assert (found.name, found.author) == (newer_history.FOUND_NAME, newer_history.FOUND_IN_HISTORY)

    _comment_and_sweep(client, episode, "after")
    _comment_and_sweep(client, episode, "after that")
    assert [saved.id for saved in _snapshots(episode)] == [found.id]

    _go_back(client, episode, found.id)
    assert _comments(episode) == ["yesterday", "today 0", "today 1", "today 2"]


def _unzip_over(path: Path, copy: bytes) -> None:
    zipfile.ZipFile(io.BytesIO(copy)).extractall(path.parent)


def test_a_downloaded_copy_put_back_over_the_folder_keeps_the_newer_edits(
    client: TestClient, episode: Path
) -> None:
    _comment(client, episode, "yesterday")
    copy, _ = project_archive(episode)
    for n in range(3):
        _comment(client, episode, f"today {n}")
    assert _post(client, episode, "SaveSnapshot", {"name": "Before lunch"}).status_code == 200
    _unzip_over(episode, copy)
    assert _comments(episode) == ["yesterday"]
    names = ["Before lunch", newer_history.FOUND_NAME]
    assert [saved.name for saved in _snapshots(episode)] == names

    for text in ("after", "after that"):
        _comment_and_sweep(client, episode, text)
    kept = _snapshots(episode)
    assert [saved.name for saved in kept] == names
    for saved in kept:
        _go_back(client, episode, saved.id)
        assert _comments(episode) == ["yesterday", "today 0", "today 1", "today 2"]
        assert _comment(client, episode, "so the next one differs").status_code == 200


@pytest.fixture(params=["copy", "older file"])
def put_back(request: pytest.FixtureRequest, client: TestClient, episode: Path) -> Any:
    """Today's edits, and what puts yesterday's project file back over them."""
    if request.param == "copy":
        copy, _ = project_archive(episode)
        back = partial(_unzip_over, episode, copy)
    else:
        _comment(client, episode, "yesterday")
        older = episode.read_bytes()
        back = partial(episode.write_bytes, older)
    for n in range(3):
        _comment(client, episode, f"today {n}")
    back()
    return back


@pytest.mark.parametrize("name", [None, "My real edit"])
@pytest.mark.parametrize("edits", [0, 1, 3])
def test_a_version_found_before_stays_when_the_older_file_comes_back_again(
    client: TestClient, episode: Path, put_back: Any, name: str | None, edits: int
) -> None:
    (found,) = _snapshots(episode)
    if name:
        named = {"snapshot_id": found.id, "name": name}
        assert _post(client, episode, "RenameSnapshot", named).status_code == 200
    for n in range(edits):
        _comment(client, episode, f"later {n}")
    put_back()
    for text in ("c", "d"):
        _comment_and_sweep(client, episode, text)
    kept = _snapshots(episode)
    assert (kept[0].id, kept[0].name) == (found.id, name or newer_history.FOUND_NAME)
    assert len(kept) == (2 if edits == 3 else 1)
    for saved in kept:
        assert store.stored_snapshot_document(episode, saved.id)
    _go_back(client, episode, found.id)
    assert _comments(episode)[-3:] == ["today 0", "today 1", "today 2"]


@pytest.mark.usefixtures("put_back")
def test_an_edit_that_never_landed_takes_no_place_of_a_found_version(
    client: TestClient, episode: Path
) -> None:
    (found,) = _snapshots(episode)
    before = episode.read_bytes()
    _comment(client, episode, "never landed")
    episode.write_bytes(before)
    assert [saved.id for saved in _snapshots(episode)] == [found.id]
    _comment_and_sweep(client, episode, "after")
    assert [saved.id for saved in _snapshots(episode)] == [found.id]
    assert store.stored_snapshot_document(episode, found.id)


def test_the_version_beside_a_downloaded_copy_is_restored_as_the_first_step(
    client: TestClient, episode: Path
) -> None:
    copy, _ = project_archive(episode)
    for n in range(3):
        _comment(client, episode, f"today {n}")
    _unzip_over(episode, copy)
    (found,) = _snapshots(episode)
    back = {"target": {"snapshot_id": found.id}, "expected_head_id": "root"}
    assert _post(client, episode, "RestoreHistory", back).status_code == 200
    assert _comments(episode) == ["today 0", "today 1", "today 2"]


def test_a_copy_of_the_newest_state_takes_its_history_back(
    client: TestClient, episode: Path
) -> None:
    for n in range(3):
        _comment(client, episode, f"today {n}")
    before = ProjectWorkspace.open(episode).project.history
    _unzip_over(episode, project_archive(episode)[0])
    assert ProjectWorkspace.open(episode).project.history == before


def test_the_first_edit_of_a_new_episode_is_kept_from_its_downloaded_copy(tmp_path: Path) -> None:
    with store.write_grant(store.WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create_new(tmp_path / "ep", "ep")
        copy, _ = project_archive(ws.path)
        ws.mutate("before name", "after name", lambda p: setattr(p.meta, "name", "Rosa"))
    _unzip_over(ws.path, copy)
    assert [saved.name for saved in _snapshots(ws.path)] == [newer_history.FOUND_NAME]


def test_a_first_commit_that_never_landed_is_no_other_version(tmp_path: Path) -> None:
    with store.write_grant(store.WriteGrantKind.DISPATCHER):
        path = build_workspace(tmp_path).path
        never_saved = path.read_bytes()
        assert ProjectWorkspace.open(path).project.history.is_empty()
        ws = ProjectWorkspace.open(path)
        ws.mutate("before name", "after name", lambda p: setattr(p.meta, "name", "Rosa"))
    path.write_bytes(never_saved)
    assert _snapshots(path) == []


def test_a_first_edit_that_never_landed_after_a_snapshot_is_no_other_version(
    client: TestClient, tmp_path: Path
) -> None:
    with store.write_grant(store.WriteGrantKind.DISPATCHER):
        path = build_workspace(tmp_path).path
    assert _post(client, path, "SaveSnapshot", {"name": "Start"}).status_code == 200
    never_saved = path.read_bytes()
    _comment(client, path, "never landed")
    path.write_bytes(never_saved)
    assert ProjectWorkspace.open(path).project.history.is_empty()
    assert [saved.name for saved in _snapshots(path)] == ["Start"]


def test_a_named_snapshot_without_a_later_edit_stays(client: TestClient, episode: Path) -> None:
    _comment(client, episode, "yesterday")
    older = episode.read_bytes()
    assert _post(client, episode, "SaveSnapshot", {"name": "Before lunch"}).status_code == 200
    episode.write_bytes(older)
    assert [saved.name for saved in _snapshots(episode)] == ["Before lunch"]


def test_a_new_episode_in_a_folder_with_an_old_history_has_no_other_version(
    client: TestClient, episode: Path
) -> None:
    for n in range(3):
        _comment(client, episode, f"c{n}")
    assert _post(client, episode, "SaveSnapshot", {"name": "Old"}).status_code == 200
    new = EpisodeProject.create("New", str(episode.parent))
    episode.write_text(new.model_dump_json(by_alias=True), encoding="utf-8")
    assert ProjectWorkspace.open(episode).project.history.is_empty()
    assert _snapshots(episode) == []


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


def _another_computers_copy(client: TestClient, path: Path, copy: bytes, edits: int) -> bytes:
    """The project file of *copy* after *edits* on a computer that has a folder of its own."""
    other = path.parent.parent / "other computer" / path.name
    other.parent.mkdir()
    _unzip_over(other, copy)
    for n in range(edits):
        assert _comment(client, other, f"over there {n}").status_code == 200
    return other.read_bytes()


@pytest.mark.parametrize("edits", [1, 3])
def test_a_copy_with_a_history_of_its_own_keeps_the_edits_made_here(
    client: TestClient, tmp_path: Path, edits: int
) -> None:
    with store.write_grant(store.WriteGrantKind.DISPATCHER):
        episode = build_workspace(tmp_path / "here").path
    copy, _ = project_archive(episode)
    for n in range(edits):
        _comment(client, episode, f"today {n}")
    assert _post(client, episode, "SaveSnapshot", {"name": "Before lunch"}).status_code == 200
    episode.write_bytes(_another_computers_copy(client, episode, copy, 2))
    assert _comments(episode) == ["over there 0", "over there 1"]

    for text in ("after", "after that"):
        _comment_and_sweep(client, episode, text)
    kept = _snapshots(episode)
    assert [saved.name for saved in kept] == ["Before lunch", newer_history.FOUND_NAME]
    for saved in kept:
        _go_back(client, episode, saved.id)
        assert _comments(episode) == [f"today {n}" for n in range(edits)]
        assert _comment(client, episode, "so the next one differs").status_code == 200


def test_a_file_further_behind_than_the_history_limit_keeps_the_newer_edits(
    client: TestClient, episode: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "HISTORY_ENTRY_LIMIT", 4)
    _comment(client, episode, "yesterday")
    older = episode.read_bytes()
    for n in range(6):
        _comment(client, episode, f"today {n}")
    episode.write_bytes(older)
    _comment_and_sweep(client, episode, "after")
    (found,) = _snapshots(episode)
    _go_back(client, episode, found.id)
    assert _comments(episode) == ["yesterday", *(f"today {n}" for n in range(6))]


def test_a_newer_episode_with_edits_in_an_old_ones_folder_has_no_other_version(
    client: TestClient, episode: Path, tmp_path: Path
) -> None:
    for n in range(3):
        _comment(client, episode, f"c{n}")
    assert _post(client, episode, "SaveSnapshot", {"name": "Old"}).status_code == 200
    with store.write_grant(store.WriteGrantKind.DISPATCHER):
        new = build_workspace(tmp_path / "new", approve=("m1",)).path
    episode.write_bytes(new.read_bytes())
    assert ProjectWorkspace.open(episode).project.history.entries
    assert _snapshots(episode) == []


@pytest.mark.parametrize("purged", [True, False])
def test_a_deleted_snapshot_stays_deleted_when_an_older_index_comes_back(
    client: TestClient, episode: Path, monkeypatch: pytest.MonkeyPatch, purged: bool
) -> None:
    assert _post(client, episode, "SaveSnapshot", {"name": "Old"}).status_code == 200
    index = episode.parent / "history" / "index.json"
    older = index.read_bytes()
    (old,) = _snapshots(episode)
    gone = {"snapshot_id": old.id}
    assert _post(client, episode, "DeleteSnapshot", gone).status_code == 200
    if purged:
        monkeypatch.setattr(manager, "SNAPSHOT_UNDELETE_WINDOW", timedelta(seconds=-5))
        assert _post(client, episode, "SaveSnapshot", {"name": "New"}).status_code == 200
        assert not (episode.parent / old.snapshot_file).exists()
    index.write_bytes(older)
    _comment(client, episode, "after")
    live = [saved.name for saved in _snapshots(episode) if saved.deleted_at is None]
    assert live == (["New"] if purged else [])


def test_the_version_beside_a_restored_file_stays_when_the_next_save_never_lands(
    client: TestClient, episode: Path
) -> None:
    """The version is also a step that the restored file could redo, until the next edit."""
    for n in range(4):
        _comment(client, episode, f"c{n}")
    newest = (
        episode.parent / ProjectWorkspace.open(episode).project.history.entries[-1].snapshot_file
    )
    whole = newest.read_bytes()
    newest.write_bytes(whole[:20])
    episode.write_bytes(b"{broken")
    restore_damaged_file(episode)
    newest.write_bytes(whole)
    (found,) = _snapshots(episode)

    before = episode.read_bytes()
    assert _post(client, episode, "SaveSnapshot", {"name": "Never landed"}).status_code == 200
    episode.write_bytes(before)
    _comment_and_sweep(client, episode, "after")
    assert found.id in [saved.id for saved in _snapshots(episode)]
    _go_back(client, episode, found.id)
    assert _comments(episode) == ["c0", "c1", "c2", "c3"]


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


@pytest.mark.parametrize("edits", [1, 2])
def test_a_few_edits_are_kept_from_a_file_with_edits_of_its_own(
    client: TestClient, episode: Path, edits: int
) -> None:
    """No commit that failed to land can go on from a step that the file has left."""
    _comment(client, episode, "both")
    index = episode.parent / "history" / "index.json"
    both, both_index = episode.read_bytes(), index.read_bytes()
    _comment(client, episode, "there")
    there = episode.read_bytes()
    episode.write_bytes(both)
    index.write_bytes(both_index)
    for n in range(edits):
        _comment(client, episode, f"here {n}")
    episode.write_bytes(there)
    (kept,) = _snapshots(episode)
    assert kept.author == "system:found-in-history"


def test_a_file_whose_place_in_its_history_is_damaged_still_opens(
    client: TestClient, episode: Path
) -> None:
    _comment(client, episode, "both")
    older = json.loads(episode.read_bytes())
    _comment(client, episode, "newer")
    older["history"]["cursor"] = 99
    episode.write_text(json.dumps(older), encoding="utf-8")
    ProjectWorkspace.open(episode)
    (kept,) = _snapshots(episode)
    assert kept.author == "system:found-in-history"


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
