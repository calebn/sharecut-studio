"""A project write that failed for a reason the user can fix, in plain words."""

from __future__ import annotations

import errno
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from filelock import Timeout

from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.process import CalledProcessError

PROJECT_WRITE_FAILED_CODE = "project_write_failed"
#: The project file has the change, and what comes after it could not be written.
PROJECT_SAVED_WRITE_FAILED_CODE = "project_saved_write_failed"

_DISK_FULL_ERRNOS = {errno.ENOSPC, errno.EDQUOT}
#: What FFmpeg prints for the two errors above. macOS spells the second one "Disc".
_DISK_FULL_WORDS = ("no space left on device", "quota exceeded")
#: FFmpeg's exit code for ENOSPC, for when its log had no room either.
_FFMPEG_NO_SPACE_EXIT = 228
#: Less than this is no room: a save writes more.
_NO_ROOM_BYTES = 1 << 20
_NOT_WRITABLE_ERRNOS = {errno.EACCES, errno.EPERM, errno.EROFS}

_DISK_FULL_TEXT = (
    "The disk is full, so the project could not be written. Free some space, then try again."
)
_NOT_WRITABLE_TEXT = (
    "Studio could not write to the project folder. "
    "Check that it is not read-only and that Studio may use it, then try again."
)
_DISK_ERROR_TEXT = (
    "The disk reported an error, so the project could not be written. "
    "Check the drive, then try again."
)

_SAVED_DISK_FULL_TEXT = (
    "Your change is saved, but the disk is full now. Free some space before the next one."
)
_SAVED_DISK_ERROR_TEXT = (
    "Your change is saved, but Studio could not write in the project folder after it. "
    "Check the drive before the next one."
)


def is_disk_full(exc: BaseException) -> bool:
    """Whether *exc* is a write, ours or a finished child's (FFmpeg), that found no room."""
    if isinstance(exc, CalledProcessError):
        said = exc.stderr or b""
        text = said.decode("utf-8", "replace") if isinstance(said, bytes) else str(said)
        return exc.returncode == _FFMPEG_NO_SPACE_EXIT or any(
            words in text.lower() for words in _DISK_FULL_WORDS
        )
    return isinstance(exc, OSError) and exc.errno in _DISK_FULL_ERRNOS


def is_not_writable(exc: BaseException) -> bool:
    return isinstance(exc, OSError) and exc.errno in _NOT_WRITABLE_ERRNOS


class DiskSpaceShortError(OSError):
    """A job refused up front for lack of disk space; its message is what the user is told."""

    def __init__(self, message: str) -> None:
        super().__init__(errno.ENOSPC, message)

    def __str__(self) -> str:
        return str(self.strerror)


class ProjectWriteFailedError(CodedError):
    """The project could not be written; ``status`` is the HTTP status that fits the cause."""

    code = PROJECT_WRITE_FAILED_CODE

    def __init__(self, message: str, *, status: int, code: str | None = None) -> None:
        super().__init__(message, code=code)
        self.status = status

    def after_the_save(self) -> ProjectWriteFailedError:
        """The same failure where the project file has the change, so nobody makes it twice."""
        full = self.status == 507
        return ProjectWriteFailedError(
            _SAVED_DISK_FULL_TEXT if full else _SAVED_DISK_ERROR_TEXT,
            status=self.status,
            code=PROJECT_SAVED_WRITE_FAILED_CODE,
        )


def _has_no_room(folder: Path) -> bool:
    try:
        return shutil.disk_usage(folder).free < _NO_ROOM_BYTES
    except OSError:
        return False


def project_write_failed(exc: BaseException, folder: Path) -> ProjectWriteFailedError | None:
    """The plain-words error for a disk-full, read-only, permission or I/O failure, else ``None``.

    *folder* holds the project. SQLite calls a full disk a disk error when it can't grow its
    index of recent writes, so a disk error on a disk without room is a full disk.

    A coded refusal and a lock timeout are never a write failure. The text names the cause and
    the fix and never the file path.
    """
    if isinstance(exc, (CodedError, Timeout)):
        return None
    if isinstance(exc, DiskSpaceShortError):
        return ProjectWriteFailedError(str(exc), status=507)
    if isinstance(exc, sqlite3.OperationalError):
        code = getattr(exc, "sqlite_errorcode", None)
        base = (code & 0xFF) if code is not None else None
        full = base == sqlite3.SQLITE_FULL
        not_writable = base == sqlite3.SQLITE_READONLY
        disk_error = base == sqlite3.SQLITE_IOERR
    elif isinstance(exc, OSError):
        full = is_disk_full(exc)
        not_writable = is_not_writable(exc)
        disk_error = exc.errno == errno.EIO
    else:
        return None
    if full or (disk_error and _has_no_room(folder)):
        return ProjectWriteFailedError(_DISK_FULL_TEXT, status=507)
    if not_writable:
        return ProjectWriteFailedError(_NOT_WRITABLE_TEXT, status=500)
    if disk_error:
        return ProjectWriteFailedError(_DISK_ERROR_TEXT, status=500)
    return None


@contextmanager
def full_disk_told(folder: Path) -> Iterator[None]:
    """Say a full disk in a plain sentence with a code, also where FFmpeg met it."""
    try:
        yield
    except (OSError, CalledProcessError) as exc:
        if not is_disk_full(exc):
            raise
        met = exc if isinstance(exc, OSError) else OSError(errno.ENOSPC, "No space left on device")
        raise project_write_failed(met, folder) or met from exc
