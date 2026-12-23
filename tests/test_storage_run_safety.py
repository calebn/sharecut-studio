"""A release or sync beside other work: the ledger, the result and the summary stay true."""

from __future__ import annotations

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
    _release,
    profiles,
    project,
    store,
    synced,
)

from podcast_mcp.services.media import storage_release
from podcast_mcp.services.media.storage_sync import StorageSyncError, sync_project
from podcast_mcp.util.workspace_admission import WorkspaceBusyError

__all__ = ["_dispatcher_grant", "profiles", "project", "store", "synced"]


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
