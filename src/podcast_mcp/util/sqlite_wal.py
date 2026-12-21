from __future__ import annotations

import os
import sqlite3
import time
from collections.abc import Callable

from podcast_mcp.util.sqlite_tx import (
    connection_main_writable,
    is_sqlite_busy,
    is_transient_readonly_code,
    is_transient_sidecar_code,
)


def _transient_readonly(connection: sqlite3.Connection, exc: sqlite3.OperationalError) -> bool:
    """True for transient ``SQLITE_READONLY*`` answers on a database file this process may write."""
    return is_transient_readonly_code(exc) and connection_main_writable(
        connection, access=os.access
    )


def _transient_sidecar(connection: sqlite3.Connection, exc: sqlite3.OperationalError) -> bool:
    """True for transient WAL/SHM sidecar contention on a database file this process may write."""
    return is_transient_sidecar_code(exc) and connection_main_writable(connection, access=os.access)


WINDOWS_ACCESS_DENIED = 5


def transient_access_denied(exc: BaseException) -> bool:
    """True for ``ERROR_ACCESS_DENIED`` (WinError 5) from opening a file on Windows.

    Windows answers it for a file another process has marked for deletion, such as the
    ``-wal`` and ``-shm`` sidecars SQLite removes when its last connection closes; it clears
    once the delete completes.
    """
    return (
        isinstance(exc, PermissionError) and getattr(exc, "winerror", None) == WINDOWS_ACCESS_DENIED
    )


def retry_access_denied(
    step: Callable[[], None],
    *,
    timeout_sec: float = 10.0,
    retry_sec: float = 0.05,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Run *step* until it stops failing with a transient access-denied, for up to *timeout_sec*.

    *step* must be safe to repeat; any other error is raised at once, and the last
    access-denied at the deadline is raised with a note describing the terminal attempt.
    """
    started = monotonic()
    deadline = started + timeout_sec
    attempts = 0
    while True:
        attempts += 1
        try:
            step()
            return
        except PermissionError as exc:
            now = monotonic()
            if not transient_access_denied(exc) or now >= deadline:
                if transient_access_denied(exc):
                    exc.add_note(
                        f"access-denied retry failed: attempts={attempts} "
                        f"elapsed_sec={now - started:.6f} terminal_reason=deadline"
                    )
                raise
            sleep(retry_sec)


def switch_to_wal(connection: sqlite3.Connection) -> None:
    """Make *connection*'s database WAL; a no-op when it already is."""
    journal_mode = str(connection.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    if journal_mode != "wal":
        connection.execute("PRAGMA journal_mode=WAL")


def retry_transient(
    connection: sqlite3.Connection,
    step: Callable[[], None],
    *,
    timeout_sec: float = 10.0,
    retry_sec: float = 0.05,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    reopen: Callable[[], sqlite3.Connection] | None = None,
) -> None:
    """Run *step* until it stops answering busy or transiently readonly, for up to *timeout_sec*.

    *step* must be safe to repeat; any other error, and the last transient one at the
    deadline, is raised with a note describing the terminal attempt.

    A connection that has answered readonly can keep answering it for the whole window
    while a fresh one to the same file succeeds (Windows CI saw 195 attempts over 10 s fail
    on one connection in a concurrent first open). With *reopen*, each transient readonly
    answer is followed by ``reopen()``, which closes the connection and returns a new one
    that *step* and this loop use from then on.
    """
    started = monotonic()
    deadline = started + timeout_sec
    attempts = 0
    reopens = 0
    while True:
        try:
            attempts += 1
            step()
            return
        except sqlite3.OperationalError as exc:
            busy = is_sqlite_busy(exc)
            needs_reopen = not busy and (
                _transient_readonly(connection, exc) or _transient_sidecar(connection, exc)
            )
            transient = busy or needs_reopen
            now = monotonic()
            if not transient or now >= deadline:
                reason = "deadline" if transient else "not_transient"
                exc.add_note(
                    f"SQLite retry failed: sqlite_errorcode={getattr(exc, 'sqlite_errorcode', None)} "
                    f"sqlite_errorname={getattr(exc, 'sqlite_errorname', None)} "
                    f"sqlite_version={sqlite3.sqlite_version} attempts={attempts} reopens={reopens} "
                    f"elapsed_sec={now - started:.6f} terminal_reason={reason}"
                )
                raise
            sleep(retry_sec)
            if needs_reopen and reopen is not None:
                reopens += 1
                try:
                    connection = reopen()
                except sqlite3.Error as reopen_exc:
                    reopen_exc.add_note(
                        f"SQLite retry failed: reopen after attempt {attempts} "
                        f"(sqlite_errorcode={getattr(exc, 'sqlite_errorcode', None)}) raised"
                    )
                    raise


def ensure_wal(
    connection: sqlite3.Connection,
    *,
    timeout_sec: float = 10.0,
    retry_sec: float = 0.05,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Switch *connection*'s database to WAL, retrying while another process holds the lock.

    A concurrent first open can answer busy or, transiently, readonly (#1880); both are
    retried until *timeout_sec*.
    """
    retry_transient(
        connection,
        lambda: switch_to_wal(connection),
        timeout_sec=timeout_sec,
        retry_sec=retry_sec,
        monotonic=monotonic,
        sleep=sleep,
    )
