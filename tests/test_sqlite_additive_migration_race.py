"""Additive column upgrades: two openers must not both add one column (#6828).

An opener of an already-upgraded store takes no write lock.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any, Protocol

import pytest

from podcast_mcp.services.collaboration.live_approval_store import ReviewApprovalStore
from podcast_mcp.services.collaboration.share_registry import SqliteShareRegistry
from podcast_mcp.services.record.live_comments import RecordLiveCommentStore
from podcast_mcp.services.record.upload import RecordUploadStore
from podcast_mcp.services.record.upload_schema import FILE_COLUMN_MIGRATIONS
from podcast_mcp.services.record.video_segment_store import VideoSegmentStore
from podcast_mcp.util.sqlite_tx import is_sqlite_busy


class _Store(Protocol):
    def close(self) -> None: ...


class _Rows(list[Any]):
    def fetchall(self) -> list[Any]:
        return list(self)


def _race_column_checks(
    monkeypatch: pytest.MonkeyPatch,
    db: Path,
    table: str,
    columns: tuple[str, ...],
    from_read: int = 1,
) -> list[str]:
    """After ``PRAGMA table_info`` reads of *table*, a second opener migrates it.

    The second opener adds whichever of *columns* are missing, without waiting for
    a lock. So a store that reads the columns and then adds them without holding
    the write lock across both raises ``duplicate column name``. Returns one
    ``"added"`` or ``"locked out"`` per attempt. The second opener arrives at the
    *from_read*-th read and every later one.
    """
    real_connect = sqlite3.connect
    attempts: list[str] = []
    reads = 0

    def second_opener() -> None:
        with closing(real_connect(db, timeout=0, isolation_level=None)) as rival:
            present = {row[1] for row in rival.execute(f"PRAGMA table_info({table})")}
            for column in columns:
                if column in present:
                    continue
                try:
                    rival.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
                except sqlite3.OperationalError as exc:
                    assert is_sqlite_busy(exc), exc
                    attempts.append("locked out")
                else:
                    attempts.append("added")

    class Racing(sqlite3.Connection):
        def execute(self, sql: str, *args: Any) -> Any:
            nonlocal reads
            cursor = super().execute(sql, *args)
            if sql != f"PRAGMA table_info({table})":
                return cursor
            rows = _Rows(cursor.fetchall())
            reads += 1
            if reads >= from_read:
                second_opener()
            return rows

    def connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        return real_connect(*args, factory=Racing, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)
    return attempts


def test_fresh_share_registry_survives_a_second_opener(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "registry.db"
    # The first read is the listen columns (already in a fresh schema), the second the pause ones.
    attempts = _race_column_checks(
        monkeypatch, db, "active_shares", ("paused", "paused_at"), from_read=2
    )

    SqliteShareRegistry(db).close()

    assert attempts


@pytest.mark.parametrize(
    ("open_store", "table", "columns"),
    [
        (SqliteShareRegistry, "active_shares", ("participant_id", "deliver_listen")),
        (RecordUploadStore, "record_upload_files", tuple(FILE_COLUMN_MIGRATIONS)),
        (RecordLiveCommentStore, "record_live_comments", ("visibility",)),
        (
            VideoSegmentStore,
            "record_video_segments",
            ("resumed_ns", "purge_owed", "land_attempts"),
        ),
        (ReviewApprovalStore, "review_approvals", ("approved_basis_json",)),
    ],
)
@pytest.mark.parametrize("from_read", [1, 2], ids=["before_the_lock", "under_the_lock"])
def test_store_upgrade_survives_a_second_opener(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    open_store: Callable[[Path], _Store],
    table: str,
    columns: tuple[str, ...],
    from_read: int,
) -> None:
    db = tmp_path / "store.db"
    open_store(db).close()
    with closing(sqlite3.connect(db, isolation_level=None)) as older:
        older.execute("DROP INDEX IF EXISTS record_video_segments_purge")
        for column in columns:
            older.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    attempts = _race_column_checks(monkeypatch, db, table, columns, from_read)

    open_store(db).close()

    assert attempts


@pytest.mark.parametrize(
    "open_store",
    [
        SqliteShareRegistry,
        RecordUploadStore,
        RecordLiveCommentStore,
        VideoSegmentStore,
        ReviewApprovalStore,
    ],
)
def test_opening_an_upgraded_store_does_not_wait_for_a_writer(
    tmp_path: Path, open_store: Callable[[Path], _Store]
) -> None:
    db = tmp_path / "store.db"
    open_store(db).close()

    with closing(sqlite3.connect(db, isolation_level=None)) as writer:
        writer.execute("BEGIN IMMEDIATE")

        open_store(db).close()
