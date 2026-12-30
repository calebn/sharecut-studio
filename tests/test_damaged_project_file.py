"""An episode whose project file is damaged opens again from its history."""

from __future__ import annotations

import errno
import os
import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.test_edits_kept_safe import _comment, _comments, _post
from typer.testing import CliRunner

from edit_wire_helpers import build_workspace
from podcast_mcp.cli.main import app
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project
from podcast_mcp.models.project_errors import ProjectUnreadableError
from podcast_mcp.project import damaged_file, store
from podcast_mcp.project.damaged_file import restorable_step, restore_damaged_file
from podcast_mcp.project.object_sweep import remove_orphan_snapshots
from podcast_mcp.services.media.storage_ledger import (
    LEDGER_RELPATH,
    LedgerEntry,
    SyncState,
    write_ledger,
)
from podcast_mcp.util.coded_error import CodedValueError

DAMAGE = {
    "empty": lambda data: b"",
    "cut in half": lambda data: data[: len(data) // 2],
    "zeros": lambda data: b"\0" * len(data),
    "another kind of file": lambda data: b"[1, 2]",
    "a wrong value": lambda data: data.replace(b'"tracks":', b'"tracks_":3,"tracks":3,"x":', 1),
}


@pytest.fixture
def episode(tmp_path: Path) -> Path:
    with store.write_grant(store.WriteGrantKind.DISPATCHER):
        return build_workspace(tmp_path).path


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(), client=("127.0.0.1", 50000), raise_server_exceptions=False)


@pytest.mark.parametrize("damage", DAMAGE.values(), ids=DAMAGE.keys())
def test_the_file_comes_back_as_it_was(client: TestClient, episode: Path, damage) -> None:
    for n in range(3):
        _comment(client, episode, f"c{n}")
    before = load_project(episode)
    bad = damage(episode.read_bytes())
    episode.write_bytes(bad)
    with pytest.raises(ProjectUnreadableError):
        load_project(episode)

    restored = restore_damaged_file(episode)

    after = load_project(episode)
    skip: Any = {
        "document_sync": True,
        "render": True,
        "meta": {"created_at", "analysis_reads_first_audio_stream"},
    }
    assert after.model_dump(exclude=skip) == before.model_dump(exclude=skip)
    assert restored.made_at == before.history.entries[-1].created_at
    assert episode.with_name(restored.kept_as).read_bytes() == bad
    _comment(client, episode, "after")
    assert _comments(episode) == ["c0", "c1", "c2", "after"]


def test_an_unreadable_step_is_passed_over(client: TestClient, episode: Path) -> None:
    for n in range(3):
        _comment(client, episode, f"c{n}")
    last = load_project(episode).history.entries[-1]
    (episode.parent / last.snapshot_file).write_bytes(b"")
    episode.write_bytes(b"")
    restore_damaged_file(episode)
    assert _comments(episode) == ["c0", "c1"]
    _comment(client, episode, "after")
    head = load_project(episode).history.head_id()
    assert _post(client, episode, "UndoHistory", {"expected_head_id": head}).status_code == 200


def test_a_file_that_can_be_read_is_left_alone(client: TestClient, episode: Path) -> None:
    _comment(client, episode, "one")
    data = episode.read_bytes()
    assert restorable_step(episode) is None
    with pytest.raises(CodedValueError) as refused:
        restore_damaged_file(episode)
    assert refused.value.code == "project_not_damaged"
    assert episode.read_bytes() == data


def test_the_step_it_could_not_read_is_kept(client: TestClient, episode: Path) -> None:
    """A folder that is still syncing brings the rest of the step file later."""
    for n in range(3):
        _comment(client, episode, f"c{n}")
    last = load_project(episode).history.entries[-1]
    whole = (episode.parent / last.snapshot_file).read_bytes()
    (episode.parent / last.snapshot_file).write_bytes(whole[:50])
    episode.write_bytes(b"")
    restore_damaged_file(episode)
    (episode.parent / last.snapshot_file).write_bytes(whole)
    _comment(client, episode, "after")
    remove_orphan_snapshots(episode.parent, load_project(episode).history)

    (found,) = load_project(episode).history.snapshots
    head = load_project(episode).history.head_id()
    back = {"target": {"snapshot_id": found.id}, "expected_head_id": head}
    assert _post(client, episode, "RestoreHistory", back).status_code == 200
    assert _comments(episode) == ["c0", "c1", "c2"]


@pytest.mark.parametrize("times", ["kept", "lost"])
def test_a_damaged_index_keeps_every_step_file(
    client: TestClient, episode: Path, times: str
) -> None:
    folder = episode.parent / "history" / "snapshots"
    for n in range(3):
        _comment(client, episode, f"c{n}")
        for path in folder.glob("*.json"):
            os.utime(path, (path.stat().st_mtime - 10 if times == "kept" else 1e9,) * 2)
    steps = set(folder.glob("*.json"))
    (episode.parent / "history" / "index.json").write_bytes(b"")
    episode.write_bytes(b"")
    restore_damaged_file(episode)
    if times == "kept":
        assert _comments(episode) == ["c0", "c1", "c2"]
    _comment(client, episode, "after")
    remove_orphan_snapshots(episode.parent, load_project(episode).history)
    assert steps < set(folder.glob("*.json"))


def test_no_history_is_said(client: TestClient, episode: Path) -> None:
    _comment(client, episode, "one")
    shutil.rmtree(episode.parent / "history")
    episode.write_bytes(b"")
    with pytest.raises(CodedValueError) as refused:
        restore_damaged_file(episode)
    assert refused.value.code == "history_step_missing"
    assert list(episode.parent.glob("*.damaged-*")) == []


def test_a_full_disk_is_said_and_leaves_no_copy(
    client: TestClient, episode: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _comment(client, episode, "one")
    episode.write_bytes(b"")

    def full(*_: Any) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(damaged_file, "save_project", full)
    refused = client.post("/api/project/restore-file", json={"path": str(episode)})
    assert refused.status_code == 507
    assert refused.headers["X-Sharecut-Error-Code"] == "project_write_failed"
    assert list(episode.parent.glob("*.damaged-*")) == []
    assert episode.read_bytes() == b""


def test_originals_that_are_only_in_the_bucket_stay_known(
    client: TestClient, episode: Path
) -> None:
    _comment(client, episode, "one")
    used = load_project(episode).tracks[0].media.path
    ledger = episode.parent / "artifacts" / LEDGER_RELPATH

    def restored_storage(path: str) -> Any:
        row = LedgerEntry(path, 3, "0" * 64, "k", "studio", SyncState.STORED, "2026-01-01")
        write_ledger(ledger, {path: row})
        episode.write_bytes(b"")
        done = client.post("/api/project/restore-file", json={"path": str(episode)})
        storage = load_project(episode).storage
        assert done.json()["needs_sync"] is (storage is not None)
        return storage

    assert restored_storage("raw/not-in-the-episode.wav") is None
    assert restored_storage(used) is None
    (episode.parent / used).unlink()
    storage = restored_storage(used)
    assert (storage.mode, storage.byo_profile) == ("hybrid", "studio")


def test_studio_opens_a_damaged_episode_and_offers_its_history(
    client: TestClient,
    episode: Path,
) -> None:
    _comment(client, episode, "one")
    made_at = load_project(episode).history.entries[-1].created_at
    episode.write_bytes(b"")

    opened = client.post("/api/project/open", json={"path": str(episode)})
    assert (opened.status_code, opened.json()["project_path"]) == (200, str(episode))
    shown = client.get("/api/project", params={"path": str(episode)})
    assert (shown.status_code, shown.headers["X-Sharecut-Error-Code"]) == (
        500,
        "project_unreadable",
    )
    offer = client.get("/api/project/damaged-file", params={"path": str(episode)})
    assert offer.json() == {"restorable_at": made_at}

    restored = client.post("/api/project/restore-file", json={"path": str(episode)})
    assert restored.json()["made_at"] == made_at
    assert _comments(episode) == ["one"]
    offer = client.get("/api/project/damaged-file", params={"path": str(episode)})
    assert offer.json() == {"restorable_at": None}
    again = client.post("/api/project/restore-file", json={"path": str(episode)})
    assert (again.status_code, again.headers["X-Sharecut-Error-Code"]) == (
        409,
        "project_not_damaged",
    )


def test_a_damaged_episode_without_history_does_not_open(client: TestClient, episode: Path) -> None:
    _comment(client, episode, "one")
    shutil.rmtree(episode.parent / "history")
    episode.write_bytes(b"")
    opened = client.post("/api/project/open", json={"path": str(episode)})
    assert (opened.status_code, opened.headers["X-Sharecut-Error-Code"]) == (
        400,
        "project_unreadable",
    )


def test_the_command_line_restores_it(client: TestClient, episode: Path) -> None:
    _comment(client, episode, "one")
    episode.write_bytes(b"")
    done = CliRunner().invoke(app, ["episode", "restore-file", "--project", str(episode)])
    assert done.exit_code == 0, done.output
    assert _comments(episode) == ["one"]
