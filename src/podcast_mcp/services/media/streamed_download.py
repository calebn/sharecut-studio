"""Pull a staged object to disk in ranged reads with bounded memory (VID-05)."""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import shutil
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.object_store import (
    ObjectChangedError,
    ObjectStoreClient,
    RangeReadError,
)
from podcast_mcp.util.write_failure import is_disk_full

log = logging.getLogger(__name__)

RANGE_BYTES = 64 * 1024**2
WINDOW = 2
DISK_RESERVE_BYTES = 2 * 1024**3
RANGE_ATTEMPTS = 3
RANGE_BACKOFF_S = 0.5
PARTIAL_SUFFIX = ".partial"


@dataclass(frozen=True)
class DownloadResult:
    path: Path
    size: int
    sha256: str


class DownloadPaused(CodedError):
    """The disk cannot hold the object; nothing was written and the staged copy is kept."""

    code = "download_paused_disk_full"

    def __init__(self, message: str, *, need_bytes: int, free_bytes: int) -> None:
        super().__init__(message)
        self.need_bytes = need_bytes
        self.free_bytes = free_bytes


class DownloadHashMismatch(CodedError):
    """The downloaded bytes do not hash to the expected SHA-256."""

    code = "download_sha256_mismatch"


class DownloadObjectChanged(CodedError):
    """The staged object changed while it was being read."""

    code = "download_object_changed"


class DownloadObjectRejected(CodedError):
    """The staged object is missing, too large, or not the size the caller declared."""

    code = "download_object_rejected"


class DownloadRangeFailed(CodedError):
    """A range could not be read after every retry."""

    code = "download_range_failed"


class DownloadCancelled(CodedError):
    """The caller cancelled the download between ranges."""

    code = "download_cancelled"


def free_disk_bytes(directory: Path) -> int:
    return shutil.disk_usage(directory).free


def _read_range(
    client: ObjectStoreClient,
    object_key: str,
    start: int,
    end: int,
    etag: str,
    buffer: bytearray,
    sleep: Callable[[float], None],
) -> memoryview:
    view = memoryview(buffer)[: end - start + 1]
    for attempt in range(1, RANGE_ATTEMPTS + 1):
        try:
            client.get_range(object_key, start, end, if_match=etag, into=view)
            return view
        except RangeReadError as exc:
            if attempt == RANGE_ATTEMPTS:
                raise DownloadRangeFailed(
                    "The staged copy could not be read. Check the connection and try again."
                ) from exc
            log.warning("range %d-%d retry after %s", start, end, type(exc).__name__)
            sleep(RANGE_BACKOFF_S * attempt)
    raise AssertionError("unreachable")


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


def _stream_to_partial(
    client: ObjectStoreClient,
    object_key: str,
    partial: Path,
    size: int,
    etag: str,
    cancel: Callable[[], bool] | None,
    sleep: Callable[[float], None],
) -> str:
    digest = hashlib.sha256()
    starts = list(range(0, size, RANGE_BYTES))
    buffers = [bytearray(min(RANGE_BYTES, size)) for _ in range(min(WINDOW, len(starts)))]
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    pending: dict[int, Future[memoryview]] = {}
    try:
        with ThreadPoolExecutor(max_workers=WINDOW) as pool:
            try:

                def submit(index: int) -> None:
                    start = starts[index]
                    end = min(start + RANGE_BYTES, size) - 1
                    pending[index] = pool.submit(
                        _read_range,
                        client,
                        object_key,
                        start,
                        end,
                        etag,
                        buffers[index % WINDOW],
                        sleep,
                    )

                for index in range(len(buffers)):
                    submit(index)
                for index in range(len(starts)):
                    if cancel is not None and cancel():
                        raise DownloadCancelled("The download was cancelled.")
                    view = pending.pop(index).result()
                    digest.update(view)
                    _write_all(fd, view)
                    if index + WINDOW < len(starts):
                        submit(index + WINDOW)
            finally:
                for future in pending.values():
                    future.cancel()
        os.fsync(fd)
    finally:
        os.close(fd)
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
    """Land ``object_key`` at ``dest``: ``.partial``, fsync, rename, ``ack``, then delete the object.

    A full disk raises ``DownloadPaused`` before or during the write, removes the ``.partial`` and
    leaves the staged object in place. A hash mismatch removes the ``.partial`` and the object and
    never calls ``ack``. If ``ack`` raises, ``dest`` and the object are kept.
    """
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
    try:
        sha256 = _stream_to_partial(
            client, object_key, partial, head.size, head.etag, cancel, sleep
        )
    except BaseException as exc:
        with contextlib.suppress(OSError):
            partial.unlink(missing_ok=True)
        if isinstance(exc, ObjectChangedError):
            raise DownloadObjectChanged("The staged copy changed while it was being read.") from exc
        if is_disk_full(exc):
            raise DownloadPaused(
                "The disk filled up during this download. Free some space, then resume.",
                need_bytes=need,
                free_bytes=free_bytes(dest.parent),
            ) from exc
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


def _delete_staged(client: ObjectStoreClient, object_key: str) -> None:
    try:
        client.delete_object(object_key)
    except Exception as exc:
        log.warning("staged object not deleted: %s", type(exc).__name__)


__all__ = [
    "DISK_RESERVE_BYTES",
    "RANGE_BYTES",
    "WINDOW",
    "DownloadCancelled",
    "DownloadHashMismatch",
    "DownloadObjectChanged",
    "DownloadObjectRejected",
    "DownloadPaused",
    "DownloadRangeFailed",
    "DownloadResult",
    "download_object_to_file",
    "free_disk_bytes",
]
