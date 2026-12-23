"""A release or sync beside other work: the ledger, the result and the summary stay true."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest
from tests.test_storage_restore import MemStore
from tests.test_storage_safety import (
    _before_first_head,
    _counts,
    _dispatcher_grant,
    _here,
    _raw,
    _release,
    profiles,
    project,
    store,
    synced,
)

from podcast_mcp.models import load_project
from podcast_mcp.services.media import storage_release
from podcast_mcp.services.media.storage_profiles import ByoProfileStore
from podcast_mcp.services.media.storage_sync import StorageSyncError, ledger_path, sync_project
from podcast_mcp.util.workspace_admission import WorkspaceBusyError

__all__ = ["_dispatcher_grant", "profiles", "project", "store", "synced"]


def _unreachable(*_args: Any, **_kwargs: Any) -> Any:
    raise ConnectionError("offline")


def test_release_refuses_while_a_sync_runs_so_the_ledger_stays_true(
    synced: Path, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused: list[str] = []

    def release() -> None:
        try:
            _release(synced)
        except StorageSyncError as exc:
            refused.append(exc.code)

    def beside() -> None:
        thread = threading.Thread(target=release)
        thread.start()
        thread.join(timeout=20)

    _before_first_head(store, monkeypatch, beside)

    sync_project(str(synced))

    assert refused == ["storage_sync_running"]
    assert _here(synced) == ["a.wav", "b.wav"]
    assert _counts(synced) == {"copied": 2}


def test_a_project_move_starting_mid_release_keeps_the_files_already_freed_in_the_result(
    synced: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = storage_release.render_lock
    calls: list[int] = []

    def busy_on_second(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) > 1:
            raise WorkspaceBusyError
        return real(*args, **kwargs)

    monkeypatch.setattr(storage_release, "render_lock", busy_on_second)

    result = _release(synced)

    assert [(i["status"], i["error"]) for i in result.items] == [
        ("released", None),
        ("failed", "storage_release_render_busy"),
    ]
    assert _here(synced) == ["b.wav"]


def test_status_reads_missing_once_sync_finds_the_bucket_copy_gone(
    synced: Path, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _release(synced)
    kept = dict(store.objects)
    store.objects.clear()

    sync_project(str(synced))

    assert _counts(synced) == {"missing": 2}

    store.objects.update(kept)
    sync_project(str(synced), verify_only=True)

    assert _counts(synced) == {"cloud_only": 2}


@pytest.mark.parametrize("freed", [False, True])
def test_status_reads_missing_when_the_bucket_of_an_absent_file_is_gone(
    synced: Path, profiles: ByoProfileStore, freed: bool
) -> None:
    if freed:
        _release(synced)
    else:
        (_raw(synced) / "a.wav").unlink()
        (_raw(synced) / "b.wav").unlink()
    assert profiles.remove("studio")

    assert _counts(synced) == {"missing": 2}


@pytest.mark.parametrize("verify_only", [False, True])
def test_an_unreachable_bucket_leaves_good_copies_stored(
    synced: Path, store: MemStore, monkeypatch: pytest.MonkeyPatch, verify_only: bool
) -> None:
    before = json.loads(ledger_path(load_project(synced)).read_text())
    monkeypatch.setattr(store, "head_object", _unreachable)

    wire = sync_project(str(synced), verify_only=verify_only).wire()

    assert wire["failed"] == 2
    assert {i["error"] for i in wire["items"]} == {"storage_sync_head_failed"}
    assert json.loads(ledger_path(load_project(synced)).read_text()) == before
    assert _counts(synced) == {"copied": 2}


def test_an_unreachable_bucket_leaves_an_old_row_without_a_bucket_id_stored(
    synced: Path, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = ledger_path(load_project(synced))
    data = json.loads(path.read_text())
    for row in data["entries"].values():
        row.pop("bucket_id")
    path.write_text(json.dumps(data))
    monkeypatch.setattr(store, "head_object", _unreachable)

    sync_project(str(synced))

    rows = json.loads(path.read_text())["entries"].values()
    assert [row["state"] for row in rows] == ["stored", "stored"]
