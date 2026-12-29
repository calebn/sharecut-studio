"""Characterization tests for extracted ``services.session_sync.store_cache`` and facade exports."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from podcast_mcp.services import session_sync
from podcast_mcp.services.session_sync import store_cache


class _FakeStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.closed = False

    def close(self) -> None:
        self.closed = True


def test_session_sync_facade_resolves_store_cache_and_log_exports() -> None:
    expected = (
        "ClientSequenceConflictError",
        "StoreCachePin",
        "SyncStore",
        "cached_store",
        "cached_sync_store",
        "cached_sync_store_if_exists",
        "cross_process_command",
        "drain_cached_stores_under",
        "drop_cached_stores_for_tests",
        "drop_cached_stores_under",
        "open_store_operation",
        "pin_cached_stores",
        "register_workspace_store",
        "store_access",
        "store_workspace",
        "wait_store_operations_idle",
    )
    for name in expected:
        assert name in session_sync.__all__
        assert getattr(session_sync, name) is not None


def test_store_cache_pin_blocks_test_drop_until_released_and_drain_closes(tmp_path: Path) -> None:
    db_path = tmp_path / "artifacts" / "session" / "sync.sqlite"
    db_path.parent.mkdir(parents=True)
    db_path.touch()

    store = store_cache.cached_store(
        db_path,
        kind="char_test",
        factory=lambda: _FakeStore(db_path),
    )
    assert store is not None
    pin = store_cache.pin_cached_stores([db_path])
    try:
        with pytest.raises(RuntimeError, match="pinned"):
            store_cache.drop_cached_stores_for_tests(kind="char_test")
        assert store_cache.drain_cached_stores_under(tmp_path, deadline=time.monotonic()) is False
        assert store.closed is False
    finally:
        pin.release()

    assert store_cache.drain_cached_stores_under(tmp_path, deadline=time.monotonic() + 1.0) is True
    assert store.closed is True


def test_register_workspace_store_drained_with_cached_stores(tmp_path: Path) -> None:
    ep_dir = tmp_path / "ep"
    ep_dir.mkdir()
    extra = _FakeStore(ep_dir / "direct.sqlite")
    store_cache.register_workspace_store(extra, ep_dir)
    assert store_cache.drain_cached_stores_under(ep_dir, deadline=time.monotonic() + 1.0) is True
    assert extra.closed is True
