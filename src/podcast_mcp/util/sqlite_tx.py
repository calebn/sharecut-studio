"""One ``BEGIN IMMEDIATE`` write-transaction helper for every sqlite store, busy detection, and the shared busy timeout."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager

from podcast_mcp.util import host_platform

_WINDOWS_SHARING_ERRORS = frozenset({5, 32, 33})
_BUSY_CODES = frozenset({sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED})
_TRANSIENT_READONLY_CODES = frozenset(
    {
        sqlite3.SQLITE_READONLY,
        sqlite3.SQLITE_READONLY_RECOVERY,
        getattr(sqlite3, "SQLITE_READONLY_CANTLOCK", 520),
        getattr(sqlite3, "SQLITE_READONLY_ROLLBACK", 776),
        getattr(sqlite3, "SQLITE_READONLY_CANTINIT", 1288),
    }
)
_TRANSIENT_SIDECAR_IO_CODES = frozenset(
    {
        sqlite3.SQLITE_CANTOPEN,
        getattr(sqlite3, "SQLITE_CANTOPEN_DIRTYWAL", 1294),
        getattr(sqlite3, "SQLITE_IOERR_RDLOCK", 2314),
        getattr(sqlite3, "SQLITE_IOERR_DELETE", 2570),
        getattr(sqlite3, "SQLITE_IOERR_ACCESS", 3338),
        getattr(sqlite3, "SQLITE_IOERR_CHECKRESERVEDLOCK", 3594),
        getattr(sqlite3, "SQLITE_IOERR_LOCK", 3850),
        getattr(sqlite3, "SQLITE_IOERR_SHMOPEN", 4618),
        getattr(sqlite3, "SQLITE_IOERR_SHMLOCK", 5130),
        getattr(sqlite3, "SQLITE_IOERR_SHMMAP", 5386),
    }
)

SQLITE_SIDECARS = ("-wal", "-shm", "-journal")

# Busy timeout every sqlite store sets on its connection: wait up to 5 s for another
# connection's write lock before raising SQLITE_BUSY (sqlite3.connect's default).
DEFAULT_BUSY_TIMEOUT_MS = 5000
DEFAULT_BUSY_TIMEOUT_PRAGMA = f"PRAGMA busy_timeout={DEFAULT_BUSY_TIMEOUT_MS}"
_BEGIN_RETRY_TIMEOUT_SEC = 2.0
_BEGIN_RETRY_STEP_SEC = 0.02


def is_sqlite_busy(exc: BaseException) -> bool:
    """True for a sqlite busy/locked error: another connection held the write lock past the busy timeout."""
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    code = getattr(exc, "sqlite_errorcode", None)
    if code is not None:
        return (code & 0xFF) in _BUSY_CODES
    text = str(exc).lower()
    return "locked" in text or "busy" in text


def is_transient_readonly_code(exc: sqlite3.OperationalError) -> bool:
    """True for extended ``SQLITE_READONLY*`` lock/WAL/recovery codes (excludes ``DBMOVED``)."""
    code = getattr(exc, "sqlite_errorcode", None)
    if code is None:
        return "readonly" in str(exc).lower()
    return code in _TRANSIENT_READONLY_CODES


def is_transient_sidecar_code(exc: sqlite3.OperationalError) -> bool:
    """True for transient WAL/SHM sidecar open/lock I/O codes (excludes bare ``SQLITE_IOERR``)."""
    code = getattr(exc, "sqlite_errorcode", None)
    return code is not None and code in _TRANSIENT_SIDECAR_IO_CODES


def transient_windows_sharing(exc: BaseException) -> bool:
    """True for transient Windows sharing/access-denied ``PermissionError`` (5, 32, 33)."""
    return (
        host_platform.current().is_nt
        and isinstance(exc, PermissionError)
        and getattr(exc, "winerror", None) in _WINDOWS_SHARING_ERRORS
    )


def writable_db_file(
    path: str | os.PathLike[str],
    *,
    access: Callable[[str | os.PathLike[str], int], bool] = os.access,
) -> bool:
    """True when *path* names an existing regular database file writable by this process."""
    text = os.fspath(path)
    return bool(text) and os.path.isfile(text) and access(text, os.W_OK)


def connection_main_writable(
    conn: sqlite3.Connection,
    *,
    access: Callable[[str | os.PathLike[str], int], bool] = os.access,
) -> bool:
    """True when *conn*'s ``main`` database is an existing writable file."""
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
    except (sqlite3.Error, TypeError, AttributeError):
        return False
    try:
        path = next((row[2] for row in rows if row[1] == "main"), "")
    except (TypeError, IndexError):
        return False
    return writable_db_file(path, access=access)


def _begin_immediate_with_retry(conn: sqlite3.Connection) -> None:
    deadline = time.monotonic() + _BEGIN_RETRY_TIMEOUT_SEC
    while True:
        try:
            conn.execute("BEGIN IMMEDIATE")
            return
        except sqlite3.OperationalError as exc:
            transient = (
                is_transient_readonly_code(exc) or is_transient_sidecar_code(exc)
            ) and connection_main_writable(conn)
            if not transient or time.monotonic() >= deadline:
                raise
            time.sleep(_BEGIN_RETRY_STEP_SEC)


@contextmanager
def immediate_transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """Run the body in ``BEGIN IMMEDIATE`` ... ``COMMIT`` on *conn* (``isolation_level=None``).

    ``BEGIN IMMEDIATE`` takes the database write lock up front, so every connection to
    the file (other processes included) serializes on it. If the body raises or ``COMMIT``
    fails (SQLITE_FULL, IOERR, BUSY), it attempts rollback. A failing ``ROLLBACK``
    with a SQLite error is suppressed so the original error propagates; the owner must
    close a connection that remains in a transaction after failure. Not re-entrant:
    callers that nest keep their own depth count.
    """
    _begin_immediate_with_retry(conn)
    try:
        yield
        conn.execute("COMMIT")
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            conn.execute("ROLLBACK")
        raise


def _missing_columns(conn: sqlite3.Connection, table: str, names: Mapping[str, str]) -> list[str]:
    present = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
    return [name for name in names if name not in present]


def add_missing_columns(
    conn: sqlite3.Connection,
    table: str,
    columns: Mapping[str, str],
    *,
    backfills: Mapping[str, str] | None = None,
) -> None:
    """Add whichever of *columns* (name to definition) *table* does not have yet.

    A complete table is only read, so opening it never waits for a writer. Otherwise the
    columns are read again under the write lock before each ``ALTER``, so two openers
    cannot both add one (#6828). The ``backfills`` statement for an added column commits
    with it. *table*, *columns* and *backfills* are interpolated or run as SQL: pass
    constants only. *conn* must not already be in a transaction.
    """
    if not _missing_columns(conn, table, columns):
        return
    with immediate_transaction(conn):
        for name in _missing_columns(conn, table, columns):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {columns[name]}")
            if backfills and name in backfills:
                conn.execute(backfills[name])
