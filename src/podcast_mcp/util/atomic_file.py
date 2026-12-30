from __future__ import annotations

import contextlib
import errno
import os
import secrets
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import IO, TypeVar
from zipfile import ZIP_STORED, ZipFile

from podcast_mcp.util import host_platform

# Keep atomic_file self-contained for scripts/ffmpeg_payload.py (no sqlite_tx or filelock imports).
_WINDOWS_SHARING_ERRORS = frozenset({5, 32, 33})
_REPLACE_RETRY_TIMEOUT_SEC = 2.0
_REPLACE_RETRY_STEP_SEC = 0.02


def is_windows_sharing_error(exc: BaseException) -> bool:
    return (
        host_platform.current().is_nt
        and isinstance(exc, PermissionError)
        and getattr(exc, "winerror", None) in _WINDOWS_SHARING_ERRORS
    )


_MAX_TEMP_NAME_UTF8_BYTES = 180
_MAX_TEMP_NAME_NFD_BYTES = 255


def _temp_sibling_name(dest_name: str, token: str) -> str:
    """Build a hidden sibling temp filename bounded within POSIX/macOS NAME_MAX."""
    suffix = f".{token}.tmp"
    if not dest_name:
        return suffix
    full = f".{dest_name}{suffix}"
    if (
        len(full.encode("utf-8")) <= _MAX_TEMP_NAME_UTF8_BYTES
        and len(unicodedata.normalize("NFD", full).encode("utf-8")) <= _MAX_TEMP_NAME_NFD_BYTES
    ):
        return full

    utf8_budget = _MAX_TEMP_NAME_UTF8_BYTES - 1 - len(suffix.encode("utf-8"))
    nfd_budget = (
        _MAX_TEMP_NAME_NFD_BYTES - 1 - len(unicodedata.normalize("NFD", suffix).encode("utf-8"))
    )
    if utf8_budget <= 0 or nfd_budget <= 0:
        return suffix

    prefix_chars: list[str] = []
    utf8_used = 0
    nfd_used = 0
    for char in dest_name:
        char_utf8 = len(char.encode("utf-8"))
        char_nfd = len(unicodedata.normalize("NFD", char).encode("utf-8"))
        if utf8_used + char_utf8 > utf8_budget or nfd_used + char_nfd > nfd_budget:
            break
        prefix_chars.append(char)
        utf8_used += char_utf8
        nfd_used += char_nfd

    prefix = "".join(prefix_chars).rstrip(".")
    if not prefix:
        return suffix
    return f".{prefix}{suffix}"


def name_taken(path: Path) -> bool:
    """Whether a write to ``path`` could replace something, even through a link or ``..``."""
    spellings = {os.fspath(path), os.path.expanduser(path)}
    return any(os.path.lexists(p) or os.path.lexists(os.path.realpath(p)) for p in spellings)


def folder_in_use(path: Path) -> bool:
    """Whether writing files under names of the writer's choosing in ``path`` could replace one."""
    return name_taken(path) and not (path.is_dir() and not any(path.iterdir()))


def holds_episode_files(folder: Path) -> bool:
    """Whether creating an episode in ``folder`` would write over what another one left there."""
    base = Path(os.path.expanduser(folder))
    return any(name_taken(base / left) for left in ("history", "artifacts/session"))


def atomic_write(
    dest: Path,
    write: Callable[[IO[bytes]], object],
    *,
    mode: int | None = None,
    creation_mode: int = 0o600,
    prepare_temp: Callable[[Path], object] | None = None,
) -> Path:
    """Write bytes to a unique sibling, then publish them durably."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp: Path | None = None

    def prepare(path: Path) -> None:
        if mode is not None:
            os.chmod(path, mode)
        if prepare_temp is not None:
            prepare_temp(path)

    try:
        for _ in range(10):
            candidate = dest.with_name(_temp_sibling_name(dest.name, secrets.token_hex(8)))
            try:
                with open(
                    candidate, "xb", opener=lambda path, flags: os.open(path, flags, creation_mode)
                ) as handle:
                    temp = candidate
                    write(handle)
                    handle.flush()
            except FileExistsError:
                if temp is not None:
                    raise
                continue
            break
        else:
            raise FileExistsError(f"could not create temporary file for {dest}")
        assert temp is not None
        return publish_completed_file(temp, dest, prepare_temp=prepare)
    finally:
        if temp is not None:
            with contextlib.suppress(OSError):
                temp.unlink(missing_ok=True)


def write_zip_atomic(
    dest: Path,
    write_members: Callable[[ZipFile], None],
    *,
    compression: int = ZIP_STORED,
    creation_mode: int = 0o600,
) -> Path:
    def write(handle: IO[bytes]) -> None:
        with ZipFile(handle, "w", compression=compression) as archive:
            write_members(archive)

    return atomic_write(dest, write, creation_mode=creation_mode)


def retry_windows_sharing(action: Callable[[], object]) -> None:
    """Run a rename or replace, retrying for up to 2 s while Windows reports a sharing violation.

    Antivirus and indexers briefly hold new files open on Windows; any other error, or one
    that lasts past the deadline, is raised.
    """
    deadline = time.monotonic() + _REPLACE_RETRY_TIMEOUT_SEC
    while True:
        try:
            action()
            return
        except PermissionError as exc:
            if not is_windows_sharing_error(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(_REPLACE_RETRY_STEP_SEC)


_T = TypeVar("_T")


def read_text_shared(path: Path, *, wait_sec: float = _REPLACE_RETRY_TIMEOUT_SEC) -> str:
    """Read a UTF-8 file that another process may be replacing, waiting *wait_sec* on Windows.

    Windows refuses to open a file for the moment it is replaced or an antivirus holds it.
    ``open`` reports that as ``EACCES`` without the ``winerror`` that a rename gives, so a
    real denial looks the same and is raised after the wait. Elsewhere it is raised at once.
    """
    return _wait_out_windows_hold(lambda: path.read_text(encoding="utf-8"), wait_sec)


def read_bytes_shared(path: Path, *, wait_sec: float = _REPLACE_RETRY_TIMEOUT_SEC) -> bytes:
    """``read_text_shared`` for a binary file."""
    return _wait_out_windows_hold(path.read_bytes, wait_sec)


def _wait_out_windows_hold(read: Callable[[], _T], wait_sec: float) -> _T:
    deadline = time.monotonic() + wait_sec
    while True:
        try:
            return read()
        except PermissionError:
            if not host_platform.current().is_nt or time.monotonic() >= deadline:
                raise
            time.sleep(_REPLACE_RETRY_STEP_SEC)


def _replace_with_windows_retry(temp: Path, dest: Path) -> None:
    retry_windows_sharing(lambda: os.replace(temp, dest))


def publish_completed_file(
    temp: Path,
    dest: Path,
    *,
    prepare_temp: Callable[[Path], object] | None = None,
    before_replace: Callable[[], object] | None = None,
) -> Path:
    """Fsync a complete temp file, then replace its destination and fsync the directory."""
    try:
        with _open_to_sync(temp) as handle:
            if prepare_temp is not None:
                prepare_temp(temp)  # may make it read-only, so after the open
            os.fsync(handle.fileno())
        if before_replace is not None:
            before_replace()
        _replace_with_windows_retry(temp, dest)
        fsync_directory(dest.parent)
        return dest
    finally:
        with contextlib.suppress(OSError):
            temp.unlink(missing_ok=True)


class NoClobberUnsupported(OSError):
    """The filesystem cannot publish a file without risking an overwrite (no hard links)."""


_LINK_UNSUPPORTED = frozenset({errno.EPERM, errno.ENOSYS, errno.EXDEV, errno.ENOTSUP})
#: ERROR_INVALID_FUNCTION and ERROR_NOT_SUPPORTED, which exFAT gives on Windows.
_WINDOWS_LINK_UNSUPPORTED = frozenset({1, 50})


def _no_hard_links(exc: OSError) -> bool:
    return not isinstance(exc, FileExistsError) and (
        exc.errno in _LINK_UNSUPPORTED
        or getattr(exc, "winerror", None) in _WINDOWS_LINK_UNSUPPORTED
    )


def _claim_and_replace(staged: Path, dest: Path) -> None:
    """Create ``dest`` empty, which fails if anything is there, then replace that empty file."""
    os.close(os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    try:
        _replace_with_windows_retry(staged, dest)
    except BaseException:
        with contextlib.suppress(OSError):
            if dest.stat().st_size == 0:
                dest.unlink()
        raise


def publish_no_clobber(staged: Path, dest: Path, *, claim: bool = False) -> Path:
    """Hard-link a complete staged file to ``dest``; never replace what is there.

    Raises ``FileExistsError`` when ``dest`` exists and ``NoClobberUnsupported`` when the
    filesystem has no hard links, as exFAT disks. There *claim* takes the name with an empty file
    first, which can replace what another program writes into that file in the same moment. The
    staged file is removed on every path.
    """
    try:
        try:
            os.link(staged, dest)
        except OSError as exc:
            if not _no_hard_links(exc):
                raise
            if not claim:
                raise NoClobberUnsupported(exc.errno, "hard links unsupported") from exc
            _claim_and_replace(staged, dest)
        staged.unlink(missing_ok=True)
        fsync_directory(dest.parent)
        return dest
    finally:
        with contextlib.suppress(OSError):
            staged.unlink(missing_ok=True)


def atomic_create_new(
    dest: Path,
    write: Callable[[IO[bytes]], object],
    *,
    creation_mode: int = 0o600,
    claim: bool = False,
) -> Path:
    """Write ``dest`` durably only if nothing exists there at publish time.

    Raises ``FileExistsError`` when something appeared at ``dest``; that file is untouched.
    """
    staged = dest.with_name(_temp_sibling_name(dest.name, f"staged-{secrets.token_hex(8)}"))
    atomic_write(staged, write, creation_mode=creation_mode)
    return publish_no_clobber(staged, dest, claim=claim)


def grow_file(path: Path, offset: int, data: bytes, *, sync: bool) -> None:
    """Write *data* at *offset* of an existing file.

    Only for a file whose reader copes with an unfinished end, such as a fragmented MP4 while
    it is recorded: nothing here is all or nothing.
    """
    with path.open("r+b") as handle:
        handle.seek(offset)
        handle.write(data)
        if sync:
            handle.flush()
            os.fsync(handle.fileno())


def _open_to_sync(path: Path) -> IO[bytes]:
    """Open a finished file for ``fsync``, which Windows refuses on a handle that can't write."""
    return path.open("r+b" if host_platform.current().is_nt else "rb")


def fsync_file(path: Path) -> None:
    with _open_to_sync(path) as handle:
        os.fsync(handle.fileno())


def sync_to_disk(path: Path) -> None:
    """Flush a written file through to the drive. A plain ``fsync`` on macOS stops at its cache."""
    with path.open("rb+") as handle:
        if host_platform.syscall_kernel() == "darwin":
            import fcntl

            full = getattr(fcntl, "F_FULLFSYNC", None)
            if full is not None:
                # Some filesystems refuse it; fsync is then all there is.
                with contextlib.suppress(OSError):
                    fcntl.fcntl(handle.fileno(), full)
                    return
        os.fsync(handle.fileno())


def fsync_directory(directory: Path) -> None:
    if not host_platform.current().is_posix:
        return
    with contextlib.suppress(OSError):
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
