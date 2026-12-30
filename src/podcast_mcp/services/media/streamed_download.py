from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import logging
import os
import shutil
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_file import retry_windows_sharing
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.file_locks import flock_exclusive_nonblocking
from podcast_mcp.util.object_store import (
    ObjectChangedError,
    ObjectRange,
    RangeReadError,
    RangeRejectedError,
    StoredObjects,
)
from podcast_mcp.util.write_failure import is_disk_full

log = logging.getLogger(__name__)

RANGE_BYTES = 64 * 1024**2
WINDOW = 2
DISK_RESERVE_BYTES = 2 * 1024**3
RANGE_ATTEMPTS = 3
RANGE_BACKOFF_S = 0.5
RANGE_BACKOFF_MAX_S = 5.0
PARTIAL_SUFFIX = ".partial"
PARTIAL_OPEN_ATTEMPTS = 3
NOTE_SUFFIX = ".meta"
HASH_CHUNK_BYTES = 1024**2
#: A partial is cut to a multiple of this when the download goes on.
RESUME_STEP_BYTES = 8 * 1024**2


@dataclass(frozen=True)
class DownloadResult:
    path: Path
    size: int
    sha256: str


@dataclass(frozen=True)
class ExpectedObject:
    """What the staged object must be, and the most it may be."""

    size: int
    sha256: str
    max_bytes: int


@dataclass(frozen=True)
class Ranges:
    """Ranges of *size* bytes, *at_once* of them in flight."""

    size: int
    at_once: int


@dataclass(frozen=True)
class FetchPlan:
    """How a download goes about it: what it leaves free on the disk, and how it reads."""

    reserve_bytes: int = DISK_RESERVE_BYTES
    #: None is ``RANGE_BYTES``, ``WINDOW`` at once.
    ranges: Ranges | None = None
    #: Called after each piece of a partial that is read again.
    on_hash: Callable[[int], None] | None = None


class DownloadPaused(CodedError):
    code = "download_paused_disk_full"

    def __init__(self, message: str, *, need_bytes: int, free_bytes: int) -> None:
        super().__init__(message)
        self.need_bytes = need_bytes
        self.free_bytes = free_bytes


class DownloadHashMismatch(CodedError):
    code = "download_sha256_mismatch"


class DownloadObjectChanged(CodedError):
    code = "download_object_changed"


class DownloadObjectRejected(CodedError):
    code = "download_object_rejected"


class DownloadRangeFailed(CodedError):
    code = "download_range_failed"


class DownloadBusy(CodedError):
    code = "download_busy"


class DownloadCancelled(CodedError):
    code = "download_cancelled"


def free_disk_bytes(directory: Path) -> int:
    return shutil.disk_usage(directory).free


class RangeStore(Protocol):
    def get_range(
        self, object_key: str, start: int, end: int, *, if_match: str, into: memoryview
    ) -> ObjectRange: ...


def _read_range(
    client: RangeStore,
    object_key: str,
    start: int,
    end: int,
    etag: str,
    buffer: bytearray,
    sleep: Callable[[float], None],
    size: int,
    patience_s: float,
    stopped: Callable[[], bool],
) -> memoryview:
    view = memoryview(buffer)[: end - start + 1]
    gives_up = time.monotonic() + patience_s
    attempt = 0
    while True:
        attempt += 1
        try:
            got = client.get_range(object_key, start, end, if_match=etag, into=view)
            if (got.total >= 0 and got.total != size) or (
                got.etag and got.etag.strip('"') != etag.strip('"')
            ):
                raise ObjectChangedError(object_key)
            return view
        except RangeRejectedError as exc:
            raise DownloadRangeFailed(
                "The store refused to hand over the staged copy. Check the bucket access and try again."
            ) from exc
        except RangeReadError as exc:
            tried = attempt >= RANGE_ATTEMPTS and time.monotonic() >= gives_up
            if tried or stopped():
                raise DownloadRangeFailed(
                    "The staged copy could not be read. Check the connection and try again."
                ) from exc
            log.warning("range %d-%d retry after %s", start, end, type(exc).__name__)
            sleep(min(RANGE_BACKOFF_S * attempt, RANGE_BACKOFF_MAX_S))


def _write_all(fd: int, data: memoryview) -> None:
    offset = 0
    while offset < len(data):
        offset += os.write(fd, data[offset:])


def _fsync_dir(directory: Path) -> None:
    if host_platform.current().is_nt:
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _acquire_download_lock(lock_path: Path) -> int | None:
    if not host_platform.current().is_posix:
        return None
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    for _ in range(PARTIAL_OPEN_ATTEMPTS):
        fd = os.open(lock_path, flags, 0o600)
        try:
            flock_exclusive_nonblocking(fd)
            try:
                same = os.path.samestat(os.fstat(fd), os.stat(lock_path))
            except FileNotFoundError:
                same = False
            if same:
                return fd
        except BlockingIOError as exc:
            os.close(fd)
            raise DownloadBusy("Another download to this file is already running.") from exc
        except BaseException:
            os.close(fd)
            raise
        os.close(fd)
    raise DownloadBusy("Another download to this file is already running.")


def _release_download_lock(lock_fd: int | None, lock_path: Path) -> None:
    if lock_fd is None:
        return
    with contextlib.suppress(OSError):
        lock_path.unlink(missing_ok=True)
    os.close(lock_fd)


def partial_files(dest: Path) -> tuple[Path, Path, Path]:
    """The partial of a download to *dest*, its note of which object it holds, and its lock."""
    partial = dest.with_name(dest.name + PARTIAL_SUFFIX)
    return (
        partial,
        partial.with_name(partial.name + NOTE_SUFFIX),
        partial.with_name(partial.name + ".lock"),
    )


def _resumable_bytes(partial: Path, note: Path, etag: str, size: int) -> int:
    """How much of *partial* is whole ranges of the object *note* names; 0 starts over."""
    if not etag or partial.is_symlink() or note.is_symlink():
        return 0
    try:
        held = partial.stat().st_size
        noted = json.loads(note.read_bytes())
    except (OSError, ValueError):
        return 0
    if noted != {"etag": etag, "size": size} or held > size:
        return 0
    return held if held == size else held - held % min(RANGE_BYTES, RESUME_STEP_BYTES)


def _write_note(note: Path, etag: str, size: int) -> None:
    # Atomic sibling write + os.replace never follows a symlink at *note*.
    write_json_atomic(note, {"etag": etag, "size": size}, compact=True)


def _discard_partial(partial: Path, note: Path) -> None:
    for path in (partial, note):
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)


def _open_partial(partial: Path, keep: int) -> int:
    if partial.is_symlink():
        partial.unlink()
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(partial, flags, 0o600)
    try:
        os.ftruncate(fd, keep)
    except BaseException:
        os.close(fd)
        raise
    return fd


def stream_object(
    client: RangeStore,
    object_key: str,
    write: Callable[[memoryview], object],
    *,
    size: int,
    etag: str,
    range_bytes: int | Ranges,
    cancel: Callable[[], bool] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    patience_s: float = 0.0,
    offset: int = 0,
) -> None:
    """Hand the object from *offset* to *write* in order, reading a range again where the
    connection drops.

    A range is tried ``RANGE_ATTEMPTS`` times, and for at least *patience_s* seconds.
    """
    ended = threading.Event()

    def stopped() -> bool:
        return ended.is_set() or (cancel is not None and cancel())

    ranges = range_bytes if isinstance(range_bytes, Ranges) else Ranges(range_bytes, WINDOW)
    range_bytes, window = ranges.size, ranges.at_once
    starts = list(range(offset, size, range_bytes))
    buffers = [bytearray(min(range_bytes, size)) for _ in range(min(window, len(starts)))]
    pending: dict[int, Future[memoryview]] = {}

    def submit(pool: ThreadPoolExecutor, index: int) -> None:
        start = starts[index]
        end = min(start + range_bytes, size) - 1
        pending[index] = pool.submit(
            _read_range,
            client,
            object_key,
            start,
            end,
            etag,
            buffers[index % window],
            sleep,
            size,
            patience_s,
            stopped,
        )

    with ThreadPoolExecutor(max_workers=window) as pool:
        try:
            for index in range(len(buffers)):
                submit(pool, index)
            for index in range(len(starts)):
                if cancel is not None and cancel():
                    raise DownloadCancelled("The download was cancelled.")
                try:
                    read = pending.pop(index).result()
                except DownloadRangeFailed as exc:
                    if cancel is not None and cancel():
                        raise DownloadCancelled("The download was cancelled.") from exc
                    raise
                write(read)
                if index + window < len(starts):
                    submit(pool, index + window)
        finally:
            ended.set()
            for future in pending.values():
                future.cancel()


def _hash_prefix(
    fd: int,
    length: int,
    digest: hashlib._Hash,
    cancel: Callable[[], bool] | None,
    on_hash: Callable[[int], None] | None,
) -> None:
    """Read the first *length* bytes of the partial into *digest*, leaving *fd* after them."""
    os.lseek(fd, 0, os.SEEK_SET)
    left = length
    while left:
        if cancel is not None and cancel():
            raise DownloadCancelled("The download was cancelled.")
        chunk = os.read(fd, min(left, HASH_CHUNK_BYTES))
        if not chunk:
            raise OSError("the partial download is shorter than it was")
        digest.update(chunk)
        left -= len(chunk)
        if on_hash is not None:
            on_hash(len(chunk))


def _stream_to_partial(
    client: StoredObjects,
    object_key: str,
    fd: int,
    size: int,
    etag: str,
    cancel: Callable[[], bool] | None,
    sleep: Callable[[float], None],
    kept: int,
    plan: FetchPlan,
) -> str:
    digest = hashlib.sha256()
    _hash_prefix(fd, kept, digest, cancel, plan.on_hash)

    def write(view: memoryview) -> None:
        digest.update(view)
        _write_all(fd, view)

    stream_object(
        client,
        object_key,
        write,
        size=size,
        etag=etag,
        range_bytes=plan.ranges or RANGE_BYTES,
        cancel=cancel,
        sleep=sleep,
        offset=kept,
    )
    os.fsync(fd)
    return digest.hexdigest()


def download_object_to_file(
    client: StoredObjects,
    object_key: str,
    dest: Path,
    *,
    expected: ExpectedObject,
    ack: Callable[[DownloadResult], None],
    free_bytes: Callable[[Path], int] = free_disk_bytes,
    cancel: Callable[[], bool] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    resume: bool = False,
    plan: FetchPlan | None = None,
) -> DownloadResult:
    """Fetch the object to *dest*, delete it once *ack* has taken the file.

    With *resume*, a download that stops keeps its partial and the next call goes on from the
    last whole range of the same object. A partial is dropped when the object changed, or the
    disk is full or fails, also when a read raises ``DownloadPaused`` to make room.
    """
    head = client.head_object(object_key)
    if head is None:
        raise DownloadObjectRejected("The staged copy is no longer in the bucket.")
    if head.size > expected.max_bytes:
        raise DownloadObjectRejected("The staged copy is larger than this upload may be.")
    if head.size != expected.size:
        raise DownloadObjectRejected("The staged copy is not the size the upload declared.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial, note, lock_path = partial_files(dest)
    plan = plan or FetchPlan()
    need = head.size + plan.reserve_bytes

    def filled_up() -> DownloadPaused:
        return DownloadPaused(
            "The disk filled up during this download. Free some space, then resume.",
            need_bytes=need,
            free_bytes=free_bytes(dest.parent),
        )

    try:
        lock_fd = _acquire_download_lock(lock_path)
    except OSError as exc:
        if is_disk_full(exc):
            raise filled_up() from exc
        raise
    try:
        kept = _resumable_bytes(partial, note, head.etag, head.size) if resume else 0
        need -= kept
        try:
            fd = _open_partial(partial, kept)
        except OSError as exc:
            if is_disk_full(exc):
                raise filled_up() from exc
            raise
        try:
            try:
                free = free_bytes(dest.parent)
                if free < need:
                    _discard_partial(partial, note)
                    raise DownloadPaused(
                        "There is not enough free disk space for this download. "
                        "Free some space, then resume.",
                        need_bytes=need,
                        free_bytes=free,
                    )
                if resume and head.etag and not kept:
                    _write_note(note, head.etag, head.size)
                stream = functools.partial(
                    _stream_to_partial,
                    client,
                    object_key,
                    fd,
                    head.size,
                    head.etag,
                    cancel,
                    sleep,
                    plan=plan,
                )
                sha256 = stream(kept)
                if kept and sha256 != expected.sha256.lower():
                    # The partial may be what is damaged: the object gets its own try.
                    log.warning("resumed download does not match; fetching it from the start")
                    os.ftruncate(fd, 0)
                    os.lseek(fd, 0, os.SEEK_SET)
                    sha256 = stream(0)
            finally:
                os.close(fd)
        except BaseException as exc:
            if not resume or isinstance(exc, ObjectChangedError | OSError | DownloadPaused):
                _discard_partial(partial, note)
            if isinstance(exc, ObjectChangedError):
                raise DownloadObjectChanged(
                    "The staged copy changed while it was being read."
                ) from exc
            if is_disk_full(exc):
                raise filled_up() from exc
            raise
        if sha256 != expected.sha256.lower():
            _discard_partial(partial, note)
            _delete_staged(client, object_key)
            raise DownloadHashMismatch("The downloaded file does not match the recorded checksum.")
        retry_windows_sharing(lambda: os.replace(partial, dest))
        with contextlib.suppress(OSError):
            note.unlink(missing_ok=True)
        _fsync_dir(dest.parent)
        result = DownloadResult(dest, head.size, sha256)
        ack(result)
        _delete_staged(client, object_key)
        return result
    finally:
        _release_download_lock(lock_fd, lock_path)


def _delete_staged(client: StoredObjects, object_key: str) -> None:
    try:
        client.delete_object(object_key)
    except Exception as exc:
        log.warning("staged object not deleted: %s", type(exc).__name__)


__all__ = [
    "DISK_RESERVE_BYTES",
    "RANGE_BYTES",
    "WINDOW",
    "DownloadBusy",
    "DownloadCancelled",
    "DownloadHashMismatch",
    "DownloadObjectChanged",
    "DownloadObjectRejected",
    "DownloadPaused",
    "DownloadRangeFailed",
    "DownloadResult",
    "ExpectedObject",
    "FetchPlan",
    "RangeStore",
    "Ranges",
    "download_object_to_file",
    "free_disk_bytes",
    "partial_files",
    "stream_object",
]
