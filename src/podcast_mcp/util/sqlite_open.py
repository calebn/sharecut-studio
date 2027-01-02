"""Shared SQLite connection initialization for persisted stores and external locks."""

from __future__ import annotations

import contextlib
import sqlite3
import time
import urllib.parse
import urllib.request
import weakref
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.util.sqlite_tx import (
    DEFAULT_BUSY_TIMEOUT_MS,
    is_sqlite_busy,
    is_transient_readonly_code,
    is_transient_sidecar_code,
    transient_windows_sharing,
    writable_db_file,
)
from podcast_mcp.util.sqlite_wal import retry_transient, switch_to_wal

IsolationLevel = Literal["DEFERRED", "EXCLUSIVE", "IMMEDIATE"] | None


def _close_finalized_sqlite(
    connection: sqlite3.Connection, lock: AbstractContextManager[object] | None
) -> None:
    with lock if lock is not None else contextlib.nullcontext():
        connection.close()


def sqlite_connection_finalizer(
    owner: object,
    connection: sqlite3.Connection,
    *,
    lock: AbstractContextManager[object] | None = None,
) -> weakref.finalize[[sqlite3.Connection, AbstractContextManager[object] | None], object]:
    """Adopt a connection without retaining its owner or waiting on locks at exit."""
    try:
        cleanup = weakref.finalize(owner, _close_finalized_sqlite, connection, lock)
        # Live daemon threads can hold store locks during interpreter shutdown.
        cleanup.atexit = False
        return cleanup
    except BaseException:
        with contextlib.suppress(BaseException):
            connection.close()
        raise


def close_sqlite_connection(
    connection: sqlite3.Connection,
    cleanup: weakref.finalize[[sqlite3.Connection, AbstractContextManager[object] | None], object],
) -> None:
    """Detach lifetime cleanup only after explicit close succeeds."""
    connection.close()
    cleanup.detach()


def schema_setup(script: str) -> Callable[[sqlite3.Connection], None]:
    """A ``setup`` for ``open_sqlite`` that runs an idempotent schema script."""

    def apply(connection: sqlite3.Connection) -> None:
        connection.executescript(script)

    return apply


def open_lock_sqlite(target: Path, *, timeout: float) -> sqlite3.Connection:
    """Open an external lock database in rollback mode so EXCLUSIVE drains readers."""
    connection = sqlite3.connect(
        target, check_same_thread=False, isolation_level=None, timeout=timeout
    )
    try:
        if connection.execute("PRAGMA journal_mode").fetchone() != ("delete",):
            raise sqlite3.OperationalError("external lock database requires DELETE journal mode")
    except BaseException:
        connection.close()
        raise
    return connection


def with_empty_uri_authority(uri: str) -> str:
    """Move a UNC server out of a ``file:`` URI's authority and into its path.

    ``Path.as_uri()`` on a Windows UNC path gives ``file://server/share/...``. SQLite
    rejects any authority other than empty or ``localhost`` ("invalid uri authority")
    unless built with ``SQLITE_ALLOW_URI_AUTHORITY``, and CPython's bundled SQLite is
    not. ``file:////server/share/...`` has an empty authority, and SQLite on Windows
    opens its path as ``\\\\server\\share\\...``. Local paths (``file:///...``) are unchanged.
    """
    prefix = "file://"
    if uri.startswith(prefix) and not uri.startswith("file:///"):
        return "file:////" + uri[len(prefix) :]
    return uri


def open_untouched_sqlite(path: Path, *, timeout: float = 5) -> sqlite3.Connection:
    """Read the database at *path* without changing it or switching its journal mode.

    ``immutable`` leaves no ``-wal`` or ``-shm`` file beside a database that is closed. One
    with a ``-wal`` is open or unclean, so its rows are read through it.
    """
    in_use = path.with_name(f"{path.name}-wal").exists()
    address = with_empty_uri_authority(path.resolve().as_uri())
    uri = f"{address}?{'mode=ro' if in_use else 'immutable=1'}"
    return sqlite3.connect(uri, uri=True, timeout=timeout)


def _target_file_path(target: str | Path, *, uri: bool) -> Path | None:
    text = str(target)
    if not text or text == ":memory:":
        return None
    if not uri:
        return Path(text)
    parts = urllib.parse.urlsplit(text)
    if parts.scheme != "file":
        return None
    if "memory" in urllib.parse.parse_qs(parts.query).get("mode", ()):
        return None
    raw = f"//{parts.netloc}{parts.path}" if parts.netloc else parts.path
    return Path(urllib.request.url2pathname(raw))


def _transient_connect_error(exc: BaseException, target_path: Path | None) -> bool:
    if transient_windows_sharing(exc):
        return True
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    if target_path is not None and writable_db_file(target_path):
        return (
            is_sqlite_busy(exc) or is_transient_readonly_code(exc) or is_transient_sidecar_code(exc)
        )
    return is_sqlite_busy(exc)


def _connect_with_retry(
    connect: Callable[[], sqlite3.Connection],
    *,
    target_path: Path | None,
    timeout_sec: float,
    retry_sec: float,
    deadline: float | None = None,
) -> tuple[sqlite3.Connection, float | None]:
    while True:
        try:
            return connect(), deadline
        except (sqlite3.OperationalError, PermissionError) as exc:
            if not _transient_connect_error(exc, target_path):
                raise
            now = time.monotonic()
            if deadline is None:
                deadline = now + timeout_sec
            if now >= deadline:
                raise
            time.sleep(retry_sec)


def open_sqlite(
    target: str | Path,
    *,
    uri: bool = False,
    isolation_level: IsolationLevel = None,
    row_factory: Callable[..., Any] | None = None,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
    wal_timeout_sec: float = 10.0,
    wal_retry_sec: float = 0.05,
    verify: Callable[[], None] | None = None,
    setup: Callable[[sqlite3.Connection], None] | None = None,
) -> sqlite3.Connection:
    """Open *target* in WAL mode with a busy timeout of *busy_timeout_ms*.

    The WAL switch can return busy without invoking the busy handler, so it runs
    with the handler off (``timeout=0``) and ``retry_transient`` retries it every
    *wal_retry_sec* for up to *wal_timeout_sec*, on a fresh connection after a readonly
    answer; the busy timeout is set after it for the store's own statements. ``setup`` (a store's idempotent schema) runs
    inside that same bounded retry, because the first write after a concurrent first
    open can answer busy or transiently readonly just like the switch (#1932).
    ``verify`` runs after the connect and after the WAL switch and setup so a store
    can check the files sqlite just created. The connection is closed if any step
    raises, including ``KeyboardInterrupt``.
    """

    target_path = _target_file_path(target, uri=uri)
    connect_deadline: float | None = None

    def connect() -> sqlite3.Connection:
        opened = sqlite3.connect(
            str(target),
            check_same_thread=False,
            isolation_level=isolation_level,
            timeout=0,
            uri=uri,
        )
        if row_factory is not None:
            opened.row_factory = row_factory
        return opened

    connection, connect_deadline = _connect_with_retry(
        connect,
        target_path=target_path,
        timeout_sec=wal_timeout_sec,
        retry_sec=wal_retry_sec,
        deadline=connect_deadline,
    )
    try:
        if verify is not None:
            verify()

        def reopen() -> sqlite3.Connection:
            nonlocal connection, connect_deadline
            connection.close()
            connection, connect_deadline = _connect_with_retry(
                connect,
                target_path=target_path,
                timeout_sec=wal_timeout_sec,
                retry_sec=wal_retry_sec,
                deadline=connect_deadline,
            )
            return connection

        def wal_and_setup() -> None:
            switch_to_wal(connection)
            if setup is None:
                return
            if verify is not None:
                verify()  # the new sidecars are checked before the first write
            setup(connection)

        retry_transient(
            connection,
            wal_and_setup,
            timeout_sec=wal_timeout_sec,
            retry_sec=wal_retry_sec,
            monotonic=time.monotonic,
            sleep=time.sleep,
            reopen=reopen,
        )
        if verify is not None:
            verify()
        connection.execute(f"PRAGMA busy_timeout={busy_timeout_ms}")
    except BaseException:
        with contextlib.suppress(BaseException):
            connection.close()
        raise
    return connection
