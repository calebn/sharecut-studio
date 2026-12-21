"""Shared session SQLite initialization stays safe under concurrent stores."""

from __future__ import annotations

import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier
from typing import Any
from unittest.mock import Mock

import pytest

from podcast_mcp.services.record.live_comments import RecordLiveCommentStore
from podcast_mcp.services.record.participants import RecordParticipantStore
from podcast_mcp.services.record.upload import RecordUploadStore
from podcast_mcp.services.session_sync import sqlite as session_sqlite
from podcast_mcp.services.session_sync.log import SyncStore
from podcast_mcp.util.sqlite_tx import DEFAULT_BUSY_TIMEOUT_PRAGMA
from sqlite_helpers import sqlite_connect_target


def test_concurrent_store_construction_initializes_wal_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "sync.db"
    target = path.resolve()
    start = Barrier(4)
    connect = sqlite3.connect
    wal_writes: list[str] = []

    def observed_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection = connect(*args, **kwargs)

        def observe(sql: str) -> None:
            if sql.lower() == "pragma journal_mode=wal":
                wal_writes.append(sql)

        if sqlite_connect_target(args, kwargs) == target:
            connection.set_trace_callback(observe)
        return connection

    monkeypatch.setattr(sqlite3, "connect", observed_connect)
    constructors = (
        lambda: SyncStore(path, table_prefix="record_"),
        lambda: RecordParticipantStore(path),
        lambda: RecordLiveCommentStore(path),
        lambda: RecordUploadStore(path),
    )

    def construct_store(index: int) -> None:
        start.wait()
        store = constructors[index]()
        store.close()

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(construct_store, range(4)))

    with closing(sqlite3.connect(path)) as connection, connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert len(wal_writes) == 1


def test_wal_initialization_does_not_disturb_active_writer(tmp_path: Path) -> None:
    path = tmp_path / "sync.db"
    seed = RecordParticipantStore(path)
    seed.close()
    with closing(sqlite3.connect(path, isolation_level=None)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute(
            "INSERT INTO record_participant_leases VALUES (?, ?, ?, ?, ?)",
            ("p1", "s", "share", "l", 1),
        )
        with closing(RecordParticipantStore(path)) as connection:
            assert connection._conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        writer.rollback()


@pytest.mark.parametrize(
    ("journal_mode", "failure"),
    [
        (None, RuntimeError("could not read journal mode")),
        ("delete", RuntimeError("could not enable WAL")),
    ],
)
def test_pragma_failure_closes_connection_and_propagates_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    journal_mode: str | None,
    failure: RuntimeError,
) -> None:
    connection = Mock()
    if journal_mode is None:
        connection.execute.side_effect = failure
    else:
        connection.execute.side_effect = [
            Mock(fetchone=Mock(return_value=(journal_mode,))),
            failure,
        ]
    monkeypatch.setattr(session_sqlite.sqlite3, "connect", Mock(return_value=connection))

    with pytest.raises(RuntimeError, match=str(failure)):
        session_sqlite.connect_session_db(tmp_path / "sync.db")

    connection.close.assert_called_once_with()


def test_wal_initialization_retries_while_another_process_holds_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection = Mock()
    connection.execute.side_effect = [
        sqlite3.OperationalError("database is locked"),
        Mock(fetchone=Mock(return_value=("wal",))),
        Mock(),
    ]
    connect = Mock(return_value=connection)
    monkeypatch.setattr(session_sqlite.sqlite3, "connect", connect)
    sleep = Mock()
    monkeypatch.setattr(time, "sleep", sleep)

    assert session_sqlite.connect_session_db(tmp_path / "sync.db") is connection

    sleep.assert_called_once_with(session_sqlite._WAL_INIT_RETRY_SEC)
    connection.close.assert_not_called()
    connect.assert_called_once_with(
        str(tmp_path / "sync.db"),
        check_same_thread=False,
        isolation_level=None,
        timeout=0,
        uri=False,
    )
    connection.execute.assert_called_with(DEFAULT_BUSY_TIMEOUT_PRAGMA)


def test_wal_initialization_gives_up_after_the_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection = Mock()
    connection.execute.side_effect = sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(session_sqlite.sqlite3, "connect", Mock(return_value=connection))
    monkeypatch.setattr(session_sqlite, "_WAL_INIT_TIMEOUT_SEC", 0.0)
    monkeypatch.setattr(time, "sleep", Mock())

    with pytest.raises(sqlite3.OperationalError, match="locked"):
        session_sqlite.connect_session_db(tmp_path / "sync.db")

    connection.close.assert_called_once_with()


def test_wal_initialization_does_not_retry_other_sqlite_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection = Mock()
    connection.execute.side_effect = sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(session_sqlite.sqlite3, "connect", Mock(return_value=connection))
    sleep = Mock()
    monkeypatch.setattr(time, "sleep", sleep)

    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        session_sqlite.connect_session_db(tmp_path / "sync.db")

    sleep.assert_not_called()
    connection.close.assert_called_once_with()


def test_connection_restores_default_busy_timeout_after_wal_setup(tmp_path: Path) -> None:
    connection = session_sqlite.connect_session_db(tmp_path / "sync.db")
    try:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    finally:
        connection.close()


def test_wal_init_lock_is_per_database(tmp_path: Path) -> None:
    first = session_sqlite._wal_init_lock(tmp_path / "a" / "sync.db")
    assert first is session_sqlite._wal_init_lock(tmp_path / "a" / ".." / "a" / "sync.db")
    assert first is not session_sqlite._wal_init_lock(tmp_path / "b" / "sync.db")


def test_wal_setup_on_one_database_does_not_block_another(tmp_path: Path) -> None:
    (tmp_path / "b").mkdir()
    opened: list[sqlite3.Connection] = []

    def open_b() -> None:
        opened.append(session_sqlite.connect_session_db(tmp_path / "b" / "sync.db"))

    with session_sqlite._wal_init_lock(tmp_path / "a" / "sync.db"):
        worker = threading.Thread(target=open_b)
        worker.start()
        worker.join(timeout=5)
        assert not worker.is_alive()
    assert len(opened) == 1
    opened[0].close()


def test_wal_init_lock_is_dropped_after_successful_switch(tmp_path: Path) -> None:
    db_path = tmp_path / "sync.db"
    connection = session_sqlite.connect_session_db(db_path)
    connection.close()
    assert session_sqlite._wal_init_key(db_path) not in session_sqlite._WAL_INIT_LOCKS


def test_wal_init_lock_is_dropped_when_the_switch_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection = Mock()
    connection.execute.side_effect = sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(session_sqlite.sqlite3, "connect", Mock(return_value=connection))
    db_path = tmp_path / "sync.db"
    with pytest.raises(sqlite3.OperationalError):
        session_sqlite.connect_session_db(db_path)
    assert session_sqlite._wal_init_key(db_path) not in session_sqlite._WAL_INIT_LOCKS


def test_wal_init_lock_is_kept_while_another_thread_waits_after_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection = Mock()
    connection.execute.side_effect = sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(session_sqlite.sqlite3, "connect", Mock(return_value=connection))
    db_path = tmp_path / "sync.db"
    key = session_sqlite._wal_init_key(db_path)
    monkeypatch.setitem(session_sqlite._WAL_INIT_PENDING, key, 1)  # a thread queued on the lock

    with pytest.raises(sqlite3.OperationalError):
        session_sqlite.connect_session_db(db_path)

    assert key in session_sqlite._WAL_INIT_LOCKS
    assert session_sqlite._WAL_INIT_PENDING[key] == 1
    session_sqlite._WAL_INIT_LOCKS.discard_idle(key)


def test_wal_init_lock_is_dropped_when_the_database_is_missing(tmp_path: Path) -> None:
    db_path = tmp_path / "missing.db"
    for _ in range(3):
        with pytest.raises(sqlite3.OperationalError):
            session_sqlite.connect_session_db(db_path, create=False)
    assert session_sqlite._wal_init_key(db_path) not in session_sqlite._WAL_INIT_LOCKS


def test_connect_session_db_without_create_never_creates_the_file(tmp_path) -> None:
    path = tmp_path / "missing.db"
    with pytest.raises(sqlite3.OperationalError):
        session_sqlite.connect_session_db(path, create=False)
    assert not path.exists()


def test_connect_session_db_without_create_opens_an_existing_file(tmp_path) -> None:
    path = tmp_path / "sync.db"
    session_sqlite.connect_session_db(path).close()
    conn = session_sqlite.connect_session_db(path, create=False)
    try:
        assert str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("uri", "expected"),
    [
        (
            "file://server/share/ep/artifacts/session/document.db",
            "file:////server/share/ep/artifacts/session/document.db",
        ),
        ("file:///C:/ep/artifacts/session/sync.db", "file:///C:/ep/artifacts/session/sync.db"),
        ("file:///tmp/a%20b/sync.db", "file:///tmp/a%20b/sync.db"),
    ],
)
def test_with_empty_uri_authority(uri: str, expected: str) -> None:
    assert session_sqlite._with_empty_uri_authority(uri) == expected


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX path form")
def test_sqlite_accepts_the_empty_authority_uri_form(tmp_path) -> None:
    path = tmp_path / "sync.db"
    sqlite3.connect(path).close()
    uri = session_sqlite._with_empty_uri_authority("file://" + str(path).lstrip("/"))
    sqlite3.connect(f"{uri}?mode=rw", uri=True).close()


def test_existing_uri_probe_recovers_from_cantlock_and_cantopen_during_cold_create(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "document.db"
    first = SyncStore(db_path, create=True)
    real_connect = sqlite3.connect
    connect_calls = 0

    def racing_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        nonlocal connect_calls
        connect_calls += 1
        if connect_calls == 1:
            exc = sqlite3.OperationalError("unable to open database file")
            exc.sqlite_errorcode = sqlite3.SQLITE_CANTOPEN  # type: ignore[attr-defined]
            raise exc
        conn = real_connect(*args, **kwargs)
        if connect_calls == 2:

            class _CantLockOnFirstSetup:
                def __init__(self, wrapped: sqlite3.Connection) -> None:
                    self._wrapped = wrapped

                def __getattr__(self, name: str) -> Any:
                    return getattr(self._wrapped, name)

                def executescript(self, _sql_script: str) -> sqlite3.Cursor:
                    err = sqlite3.OperationalError("attempt to write a readonly database")
                    err.sqlite_errorcode = getattr(  # type: ignore[attr-defined]
                        sqlite3, "SQLITE_READONLY_CANTLOCK", 520
                    )
                    raise err

            return _CantLockOnFirstSetup(conn)  # type: ignore[return-value]
        return conn

    monkeypatch.setattr(sqlite3, "connect", racing_connect)
    monkeypatch.setattr("podcast_mcp.util.sqlite_wal.time.sleep", lambda _s: None)
    monkeypatch.setattr("podcast_mcp.util.sqlite_open.time.sleep", lambda _s: None)
    try:
        second = SyncStore(db_path, create=False)
        try:
            assert connect_calls == 3
            assert second._conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        finally:
            second.close()
    finally:
        first.close()
