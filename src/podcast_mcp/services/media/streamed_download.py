from __future__ import annotations

import contextlib
import hashlib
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
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.file_locks import flock_exclusive_nonblocking
from podcast_mcp.util.object_store import (
    ObjectChangedError,
    ObjectRange,
    ObjectStoreClient,
    RangeReadError,
    RangeRejectedError,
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


@dataclass(frozen=True)
class DownloadResult:
    path: Path
    size: int
    sha256: str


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


def _open_partial(partial: Path) -> int:
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(partial, flags, 0o600)
    try:
        os.ftruncate(fd, 0)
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
    range_bytes: int,
    cancel: Callable[[], bool] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    patience_s: float = 0.0,
) -> None:
    """Hand the object to *write* in order, reading a range again where the connection drops.

    A range is tried ``RANGE_ATTEMPTS`` times, and for at least *patience_s* seconds.
    """
    ended = threading.Event()

    def stopped() -> bool:
        return ended.is_set() or (cancel is not None and cancel())

    starts = list(range(0, size, range_bytes))
    buffers = [bytearray(min(range_bytes, size)) for _ in range(min(WINDOW, len(starts)))]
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
            buffers[index % WINDOW],
            sleep,
            size,
            patience_s,
            stopped,
        )

    with ThreadPoolExecutor(max_workers=WINDOW) as pool:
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
                if index + WINDOW < len(starts):
                    submit(pool, index + WINDOW)
        finally:
            ended.set()
            for future in pending.values():
                future.cancel()


def _stream_to_partial(
    client: ObjectStoreClient,
    object_key: str,
    fd: int,
    size: int,
    etag: str,
    cancel: Callable[[], bool] | None,
    sleep: Callable[[float], None],
) -> str:
    digest = hashlib.sha256()

    def write(view: memoryview) -> None:
        digest.update(view)
        _write_all(fd, view)

    stream_object(
        client,
        object_key,
        write,
        size=size,
        etag=etag,
        range_bytes=RANGE_BYTES,
        cancel=cancel,
        sleep=sleep,
    )
    os.fsync(fd)
    return digest.hexdigest()


def download_object_to_file(
    client: ObjectStoreClient,
    object_key: str,
    dest: Path,
    *,
    expected_size: int,
    expected_sha256: str,
    max_bytes: int,
    ack: Callable[[DownloadResult], None],
    free_bytes: Callable[[Path], int] = free_disk_bytes,
    cancel: Callable[[], bool] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> DownloadResult:
    head = client.head_object(object_key)
    if head is None:
        raise DownloadObjectRejected("The staged copy is no longer in the bucket.")
    if head.size > max_bytes:
        raise DownloadObjectRejected("The staged copy is larger than this upload may be.")
    if head.size != expected_size:
        raise DownloadObjectRejected("The staged copy is not the size the upload declared.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    need = head.size + DISK_RESERVE_BYTES
    free = free_bytes(dest.parent)
    if free < need:
        raise DownloadPaused(
            "There is not enough free disk space for this download. Free some space, then resume.",
            need_bytes=need,
            free_bytes=free,
        )
    partial = dest.with_name(dest.name + PARTIAL_SUFFIX)

    def filled_up() -> DownloadPaused:
        return DownloadPaused(
            "The disk filled up during this download. Free some space, then resume.",
            need_bytes=need,
            free_bytes=free_bytes(dest.parent),
        )

    lock_path = partial.with_name(partial.name + ".lock")

    try:
        lock_fd = _acquire_download_lock(lock_path)
    except OSError as exc:
        if is_disk_full(exc):
            raise filled_up() from exc
        raise
    try:
        try:
            fd = _open_partial(partial)
        except OSError as exc:
            if is_disk_full(exc):
                raise filled_up() from exc
            raise
        try:
            try:
                sha256 = _stream_to_partial(
                    client, object_key, fd, head.size, head.etag, cancel, sleep
                )
            finally:
                os.close(fd)
        except BaseException as exc:
            with contextlib.suppress(OSError):
                partial.unlink(missing_ok=True)
            if isinstance(exc, ObjectChangedError):
                raise DownloadObjectChanged(
                    "The staged copy changed while it was being read."
                ) from exc
            if is_disk_full(exc):
                raise filled_up() from exc
            raise
        if sha256 != expected_sha256.lower():
            partial.unlink(missing_ok=True)
            _delete_staged(client, object_key)
            raise DownloadHashMismatch("The downloaded file does not match the recorded checksum.")
        os.replace(partial, dest)
        _fsync_dir(dest.parent)
        result = DownloadResult(dest, head.size, sha256)
        ack(result)
        _delete_staged(client, object_key)
        return result
    finally:
        _release_download_lock(lock_fd, lock_path)


def _delete_staged(client: ObjectStoreClient, object_key: str) -> None:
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
    "RangeStore",
    "download_object_to_file",
    "free_disk_bytes",
    "stream_object",
]
