"""Persisted stores and external SQLite locks share one connection-opening module."""

from __future__ import annotations

import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.config.defaults import repo_root
from podcast_mcp.services.collaboration.share_registry import SqliteShareRegistry
from podcast_mcp.services.session_sync.sqlite import connect_session_db
from podcast_mcp.services.share_auth.store import ShareIdentityStore
from podcast_mcp.util import sqlite_open
from podcast_mcp.util.sqlite_open import open_lock_sqlite, open_sqlite
from podcast_relay import reports
from sqlite_helpers import sqlite_connect_target


def _pragma(connection: sqlite3.Connection, name: str) -> object:
    return connection.execute(f"PRAGMA {name}").fetchone()[0]


def test_lock_database_refuses_persisted_wal_mode(tmp_path: Path) -> None:
    path = tmp_path / "workspace.lease"
    with closing(open_lock_sqlite(path, timeout=0.2)) as connection:
        assert _pragma(connection, "journal_mode") == "delete"
        assert _pragma(connection, "busy_timeout") == 200

    with closing(open_sqlite(path)) as connection:
        assert _pragma(connection, "journal_mode") == "wal"

    with pytest.raises(sqlite3.OperationalError, match="requires DELETE journal mode"):
        open_lock_sqlite(path, timeout=0.2)


def test_session_sync_store_is_wal_with_the_default_busy_timeout(tmp_path: Path) -> None:
    with closing(connect_session_db(tmp_path / "sync.db")) as connection:
        assert _pragma(connection, "journal_mode") == "wal"
        assert _pragma(connection, "busy_timeout") == 5000
        assert connection.isolation_level is None
        assert connection.row_factory is sqlite3.Row


def test_share_identity_store_is_wal_with_the_default_busy_timeout(tmp_path: Path) -> None:
    store = ShareIdentityStore(tmp_path / "identity.sqlite")
    try:
        assert _pragma(store._conn, "journal_mode") == "wal"
        assert _pragma(store._conn, "busy_timeout") == 5000
        assert store._conn.isolation_level == "DEFERRED"
        assert store._conn.row_factory is sqlite3.Row
    finally:
        store.close()


def test_share_registry_is_wal_normal_sync_with_the_default_busy_timeout(tmp_path: Path) -> None:
    with closing(SqliteShareRegistry(tmp_path / "registry.db")) as registry:
        connection = registry._conn
        assert _pragma(connection, "journal_mode") == "wal"
        assert _pragma(connection, "busy_timeout") == 5000
        assert _pragma(connection, "synchronous") == 1
        assert connection.isolation_level is None


def test_relay_reports_are_wal_with_a_ten_second_busy_timeout(tmp_path: Path) -> None:
    with reports._db(tmp_path) as db:
        assert _pragma(db, "journal_mode") == "wal"
        assert _pragma(db, "busy_timeout") == 10000
        assert db.isolation_level is None


def test_open_sqlite_defaults_and_closes_the_connection_when_a_check_fails(
    tmp_path: Path,
) -> None:
    path = tmp_path / "plain.db"
    with closing(open_sqlite(path)) as connection:
        assert _pragma(connection, "journal_mode") == "wal"
        assert _pragma(connection, "busy_timeout") == 5000

    seen: list[sqlite3.Connection] = []

    class Refused(Exception):
        pass

    def refuse() -> None:
        raise Refused

    original = sqlite3.connect
    target = path.resolve()

    def spy(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection = original(*args, **kwargs)
        if sqlite_connect_target(args, kwargs) == target:
            seen.append(connection)
        return connection

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sqlite3, "connect", spy)
        with pytest.raises(Refused):
            open_sqlite(path, verify=refuse)
    with pytest.raises(sqlite3.ProgrammingError):
        seen[0].execute("select 1")


def test_open_sqlite_runs_verify_after_connect_and_after_the_wal_switch(tmp_path: Path) -> None:
    modes: list[object] = []
    path = tmp_path / "verify.db"

    def verify() -> None:
        with closing(sqlite3.connect(path)) as probe:
            modes.append(_pragma(probe, "journal_mode"))

    with closing(open_sqlite(path, verify=verify)):
        pass
    assert modes == ["delete", "wal"]


def test_only_the_opener_and_the_registry_backup_target_call_sqlite_connect() -> None:
    src = repo_root() / "src"
    callers = sorted(
        str(path.relative_to(src))
        for path in src.rglob("*.py")
        if "sqlite3.connect(" in path.read_text(encoding="utf-8")
    )
    assert callers == [
        "podcast_mcp/services/collaboration/share_registry.py",
        "podcast_mcp/util/sqlite_open.py",
    ]


def test_open_sqlite_retries_the_setup_with_the_wal_switch_on_a_transient_readonly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    attempts: list[int] = []

    def setup(connection: sqlite3.Connection) -> None:
        attempts.append(1)
        if len(attempts) <= 2:
            exc = sqlite3.OperationalError("attempt to write a readonly database")
            exc.sqlite_errorcode = sqlite3.SQLITE_READONLY  # type: ignore[attr-defined]
            raise exc
        connection.executescript("CREATE TABLE IF NOT EXISTS t (x)")

    with closing(open_sqlite(tmp_path / "s.db", setup=setup)) as connection:
        assert len(attempts) == 3
        assert connection.execute("SELECT count(*) FROM t").fetchone()[0] == 0
        assert _pragma(connection, "journal_mode") == "wal"


def test_open_sqlite_retries_a_persistent_readonly_answer_on_a_fresh_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    seen: list[sqlite3.Connection] = []

    def setup(connection: sqlite3.Connection) -> None:
        seen.append(connection)
        if connection is seen[0]:
            exc = sqlite3.OperationalError("attempt to write a readonly database")
            exc.sqlite_errorcode = sqlite3.SQLITE_READONLY  # type: ignore[attr-defined]
            raise exc
        connection.executescript("CREATE TABLE IF NOT EXISTS t (x)")

    with closing(
        open_sqlite(tmp_path / "s.db", setup=setup, row_factory=sqlite3.Row)
    ) as connection:
        assert len(seen) == 2
        assert seen[0] is not seen[1]
        assert connection is seen[1]
        assert connection.row_factory is sqlite3.Row
        assert connection.execute("SELECT count(*) FROM t").fetchone()[0] == 0
        assert _pragma(connection, "journal_mode") == "wal"
        assert _pragma(connection, "busy_timeout") == 5000
    with pytest.raises(sqlite3.ProgrammingError):
        seen[0].execute("SELECT 1")


def test_open_sqlite_closes_the_connection_when_the_setup_fails(tmp_path: Path) -> None:
    opened: list[sqlite3.Connection] = []

    def setup(connection: sqlite3.Connection) -> None:
        opened.append(connection)
        raise sqlite3.OperationalError("disk I/O error")

    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        open_sqlite(tmp_path / "s.db", setup=setup)
    with pytest.raises(sqlite3.ProgrammingError):
        opened[0].execute("SELECT 1")


def test_connect_session_db_applies_the_schema_it_is_given(tmp_path: Path) -> None:
    with closing(
        connect_session_db(tmp_path / "s.db", schema="CREATE TABLE IF NOT EXISTS t (x)")
    ) as c:
        assert c.execute("SELECT count(*) FROM t").fetchone()[0] == 0


def test_open_sqlite_verifies_the_sidecars_before_the_setup_writes(tmp_path: Path) -> None:
    events: list[str] = []
    path = tmp_path / "verify.db"

    def verify() -> None:
        events.append("verify")

    def setup(connection: sqlite3.Connection) -> None:
        events.append("setup")
        connection.executescript("CREATE TABLE IF NOT EXISTS t (x)")

    with closing(open_sqlite(path, verify=verify, setup=setup)):
        pass
    assert events == ["verify", "verify", "setup", "verify"]


def test_sqlite_connect_target_handles_positional_keyword_and_uri_forms(tmp_path: Path) -> None:
    db = tmp_path / "sample.db"
    expected = db.resolve()
    assert sqlite_connect_target((db,), {}) == expected
    assert sqlite_connect_target((str(db),), {}) == expected
    assert sqlite_connect_target((), {"database": db}) == expected
    assert sqlite_connect_target((), {"database": str(db)}) == expected
    assert sqlite_connect_target((":memory:",), {}) is None
    assert sqlite_connect_target(("file:mem?mode=memory",), {"uri": True}) is None
    assert sqlite_connect_target(("file:plain.db",), {}) is None
    assert sqlite_connect_target((db,), {"uri": True}) is None
    assert sqlite_connect_target((), {}) is None


def test_open_sqlite_retries_transient_connect_errors_on_existing_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.util.host_platform import WINDOWS, using

    db = tmp_path / "existing.db"
    sqlite3.connect(db).close()
    uri = f"{db.resolve().as_uri()}?mode=rw"
    real_connect = sqlite3.connect
    attempts = 0

    def flaky_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            err = PermissionError(13, "sharing violation")
            err.winerror = 32  # type: ignore[attr-defined]
            raise err
        if attempts == 2:
            exc = sqlite3.OperationalError("unable to open database file")
            exc.sqlite_errorcode = sqlite3.SQLITE_CANTOPEN  # type: ignore[attr-defined]
            raise exc
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", flaky_connect)
    with (
        using(WINDOWS, real_syscalls=False),
        closing(open_sqlite(uri, uri=True, wal_timeout_sec=1.0, wal_retry_sec=0.0)) as conn,
    ):
        assert attempts == 3
        assert _pragma(conn, "journal_mode") == "wal"


def test_open_sqlite_does_not_retry_cantopen_when_uri_target_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = tmp_path / "missing.db"
    uri = f"{missing.resolve().as_uri()}?mode=rw"
    sleeps: list[float] = []
    monkeypatch.setattr("podcast_mcp.util.sqlite_open.time.sleep", sleeps.append)
    with pytest.raises(sqlite3.OperationalError):
        open_sqlite(uri, uri=True, wal_timeout_sec=1.0, wal_retry_sec=0.05)
    assert sleeps == []


def test_open_sqlite_does_not_read_monotonic_before_first_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "clock.db"
    ticks = iter([0.0, 11.0])
    monkeypatch.setattr("podcast_mcp.util.sqlite_open.time.monotonic", lambda: next(ticks))
    with closing(open_sqlite(db)):
        pass
    # Only retry_transient's initial started = monotonic() read is consumed on a clean open.
    assert list(ticks) == [11.0]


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
    assert sqlite_open.with_empty_uri_authority(uri) == expected


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX path form")
def test_sqlite_accepts_the_empty_authority_uri_form(tmp_path) -> None:
    path = tmp_path / "sync.db"
    sqlite3.connect(path).close()
    uri = sqlite_open.with_empty_uri_authority("file://" + str(path).lstrip("/"))
    sqlite3.connect(f"{uri}?mode=rw", uri=True).close()


class _ShareDatabase:
    """A database on a Windows network share, as ``open_untouched_sqlite`` reads its path."""

    name = "document.db"

    def with_name(self, name: str) -> Path:
        return Path("/no-such-folder") / name

    def resolve(self) -> _ShareDatabase:
        return self

    def as_uri(self) -> str:
        return "file://server/share/document.db"


def test_untouched_open_gives_sqlite_an_empty_authority(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(sqlite3, "connect", lambda target, **_kwargs: opened.append(target))

    sqlite_open.open_untouched_sqlite(_ShareDatabase())  # type: ignore[arg-type]

    assert opened == ["file:////server/share/document.db?immutable=1"]
