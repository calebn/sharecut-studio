"""Send one large original to a bucket in parts, so that a stopped copy goes on where it was.

A take of camera video is many gigabytes, and a copy stops whenever the record room opens or a
person frees space. The bucket keeps the parts it has: the next run lists them and sends the rest.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import FIRST_EXCEPTION, Future, ThreadPoolExecutor, wait
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from podcast_mcp.util.fingerprint import FileStamp, file_stamp
from podcast_mcp.util.object_store import (
    MULTIPART_MAX_PARTS,
    MULTIPART_PART_BYTES,
    MultipartPart,
    MultipartUploadGoneError,
    PartChecksumMode,
    is_transient,
)
from podcast_mcp.util.progress import raise_if_cancel_requested

log = logging.getLogger(__name__)

#: A smaller file starts over sooner than its parts can be looked up.
PARTS_FROM_BYTES = 4 * MULTIPART_PART_BYTES
SENDERS = 4


class PartStore(Protocol):
    def create_multipart(
        self,
        object_key: str,
        *,
        content_type: str = ...,
        checksum: PartChecksumMode = ...,
        metadata: Mapping[str, str] | None = ...,
    ) -> str: ...

    def upload_part(
        self, object_key: str, upload_id: str, part_number: int, body: io.BytesIO
    ) -> MultipartPart: ...

    def list_parts(self, object_key: str, upload_id: str) -> list[MultipartPart]: ...

    def complete(
        self,
        object_key: str,
        upload_id: str,
        parts: list[MultipartPart],
        *,
        expected_size: int | None = ...,
    ) -> str: ...

    def abort(self, object_key: str, upload_id: str) -> None: ...


class FileChangedError(RuntimeError):
    """The file was written, or another took its place, while it was sent."""


def _md5(data: bytes) -> bytes:
    return hashlib.md5(data, usedforsecurity=False).digest()


class PartDigests:
    """One digest of a file's parts, taken in the read that takes its sha256.

    Parts are read again to be sent, hours later. Sent parts that add up to this digest are the
    bytes that the sha256 names.
    """

    def __init__(self) -> None:
        self._parts: list[bytes] = []
        self._part = hashlib.md5(usedforsecurity=False)
        self._room = MULTIPART_PART_BYTES

    def update(self, data: bytes) -> None:
        while data:
            head, data = data[: self._room], data[self._room :]
            self._part.update(head)
            self._room -= len(head)
            if not self._room:
                self._end_part()

    def _end_part(self) -> None:
        self._parts.append(self._part.digest())
        self._part = hashlib.md5(usedforsecurity=False)
        self._room = MULTIPART_PART_BYTES

    def digest(self) -> str:
        if self._room < MULTIPART_PART_BYTES:
            self._end_part()
        return parts_digest(self._parts)


def parts_digest(parts: Iterable[bytes]) -> str:
    return _md5(b"".join(parts)).hex()


class _StoppablePart(io.BytesIO):
    """A part whose sending ends when the copy is stopped, not when the part is through."""

    def __init__(self, data: bytes, cancel_check: Callable[[], bool] | None) -> None:
        super().__init__(data)
        self._cancel_check = cancel_check

    def read(self, size: int | None = -1, /) -> bytes:
        raise_if_cancel_requested(self._cancel_check)
        return super().read(size)


def goes_in_parts(size: int) -> bool:
    return PARTS_FROM_BYTES < size <= MULTIPART_MAX_PARTS * MULTIPART_PART_BYTES


def _held_parts(
    store: PartStore, key: str, upload_id: str, size: int
) -> Mapping[int, MultipartPart]:
    return {
        part.part_number: part
        for part in store.list_parts(key, upload_id)
        if part.size == len(_part_range(part.part_number, size))
    }


def _part_range(number: int, size: int) -> range:
    start = (number - 1) * MULTIPART_PART_BYTES
    return range(start, min(start + MULTIPART_PART_BYTES, size))


@dataclass(frozen=True)
class HashedFile:
    """A file as it was when its sha256 was taken; *parts_md5* is from the same read."""

    path: Path
    stamp: FileStamp
    parts_md5: str


def upload_in_parts(
    store: PartStore,
    file: HashedFile,
    key: str,
    *,
    content_type: str,
    metadata: Mapping[str, str],
    upload_id: str | None,
    on_upload_id: Callable[[str], None],
    on_bytes: Callable[[int], None],
    cancel_check: Callable[[], bool] | None = None,
) -> None:
    """Send *file*, going on with *upload_id* where the bucket still has it.

    The upload completes only when its parts add up to the digest of the bytes that *key*
    names: the bucket can't tell, and the file is deleted later on the strength of it. So a
    part that the bucket has is read here again, and sent again unless it is the same.
    *on_upload_id* hears a new upload before its first part, and *on_bytes* each part, from
    several threads.
    """
    path, size = file.path, file.stamp.size
    held: dict[int, MultipartPart] = {}
    if upload_id is not None:
        try:
            held = dict(_held_parts(store, key, upload_id, size))
        except MultipartUploadGoneError:
            upload_id = None
        except Exception as exc:
            if is_transient(exc):
                raise
            log.warning("storage sync starts an upload over: %s", type(exc).__name__)
            with suppress(Exception):  # this key may not list parts
                store.abort(key, upload_id)
            upload_id = None
    if upload_id is None:
        upload_id = store.create_multipart(
            key, content_type=content_type, checksum="md5", metadata=metadata
        )
        on_upload_id(upload_id)
    digests: dict[int, bytes] = {}
    count = -(-size // MULTIPART_PART_BYTES)

    def send(number: int) -> None:
        raise_if_cancel_requested(cancel_check)
        span = _part_range(number, size)
        with path.open("rb") as handle:
            handle.seek(span.start)
            data = handle.read(len(span))
            if file_stamp(os.fstat(handle.fileno())).content != file.stamp.content:
                raise FileChangedError(path.name)
        digests[number] = _md5(data)
        part = held.get(number)
        # A bucket whose ETag is not the MD5 (some encrypted ones) gets every part again.
        if part is None or part.etag.strip('"').lower() != digests[number].hex():
            part = store.upload_part(key, upload_id, number, _StoppablePart(data, cancel_check))
            held[number] = part
        on_bytes(part.size)

    with ThreadPoolExecutor(max_workers=SENDERS, thread_name_prefix="storage-part") as pool:
        sending: list[Future[None]] = [pool.submit(send, number) for number in range(1, count + 1)]
        try:
            wait(sending, return_when=FIRST_EXCEPTION)
        finally:
            for future in sending:
                future.cancel()
        for future in sending:
            if not future.cancelled():
                future.result()
    if parts_digest(digests[number] for number in sorted(digests)) != file.parts_md5:
        raise FileChangedError(path.name)
    store.complete(key, upload_id, list(held.values()), expected_size=size)


__all__ = [
    "PARTS_FROM_BYTES",
    "FileChangedError",
    "HashedFile",
    "PartDigests",
    "PartStore",
    "goes_in_parts",
    "upload_in_parts",
]
