"""A content-addressed store of immutable blobs beside a project (#6495).

``<workspace>/objects/<sha256>`` holds one blob. The name is the sha256 of the
uncompressed bytes, so a zlib version can never change a name; the file holds the
zlib-compressed bytes (disk size is the cost this store exists to cut).

* ``put`` is idempotent. An object that already exists and reads back clean only has
  its modified time refreshed; a missing or damaged one is written again, so an
  ordinary save repairs damage to the words it holds.
* A write goes to a temp file that is fsynced, renamed into place and followed by a
  directory fsync (``util.atomic_file.atomic_write``), so a crash leaves the old state
  or the complete new object, never a partial one.
* ``get`` inflates at most ``MAX_OBJECT_BYTES`` and checks the sha256, so a damaged or
  hostile file is a coded refusal (``project_unreadable``), never an empty transcript.
* A symlinked ``objects/`` folder (or object file) is refused: the store never follows
  a link out of the workspace.

The store does not decide what is still referenced; sweeping unreferenced objects is a
separate step.
"""

from __future__ import annotations

import hashlib
import os
import re
import zlib
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from podcast_mcp.models.project_errors import ProjectUnreadableError
from podcast_mcp.project.workspace_folders import owned_folder
from podcast_mcp.util.atomic_file import atomic_write, read_bytes_shared

OBJECTS_DIRNAME = "objects"
MAX_OBJECT_BYTES = 64 * 1024 * 1024
COMPRESS_LEVEL = 1
SHA256_NAME = re.compile(r"[0-9a-f]{64}\Z")


class ObjectUnavailableError(ProjectUnreadableError):
    """An object is missing, damaged or unsafe to read; the project cannot be opened as is."""

    code = "project_unreadable"


def unavailable_error(reason: str) -> ObjectUnavailableError:
    return ObjectUnavailableError(
        f"The project's stored data is damaged or incomplete ({reason}). "
        "Restore the project folder from a backup, or open a copy of it."
    )


def object_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def inflate(blob: bytes, limit: int) -> bytes:
    """The bytes of one complete zlib stream of at most ``limit`` bytes; else ``ValueError``."""
    inflater = zlib.decompressobj()
    try:
        # No ``flush()``: it would inflate everything past the limit before the length check.
        data = inflater.decompress(blob, limit + 1)
    except zlib.error as exc:
        raise ValueError("is not valid compressed data") from exc
    if len(data) > limit or not inflater.eof:
        raise ValueError("is too large or cut short")
    if inflater.unused_data:
        raise ValueError("has data after its end")
    return data


class ObjectReader(Protocol):
    def get(self, sha256: str) -> bytes: ...


class MemoryObjects:
    """Blobs held in memory only: what a migration step packed, or a snapshot not yet written.

    Nothing here is on disk until a writer calls ``ObjectStore.put_all`` with ``blobs``.
    """

    def __init__(self, blobs: Mapping[str, bytes] | None = None) -> None:
        self.blobs: dict[str, bytes] = dict(blobs or {})

    def add(self, data: bytes) -> str:
        sha256 = object_sha256(data)
        self.blobs[sha256] = data
        return sha256

    def get(self, sha256: str) -> bytes:
        data = self.blobs.get(sha256)
        if data is None:
            raise unavailable_error("an object is missing")
        return data


class LayeredObjects:
    """Reads ``memory`` first, then ``store``: one reader for a document that may be both."""

    def __init__(self, memory: MemoryObjects, store: ObjectReader) -> None:
        self.memory = memory
        self.store = store

    def get(self, sha256: str) -> bytes:
        data = self.memory.blobs.get(sha256)
        return data if data is not None else self.store.get(sha256)


class ObjectStore:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.directory = workspace / OBJECTS_DIRNAME

    def path(self, sha256: str) -> Path:
        if not SHA256_NAME.fullmatch(sha256):
            raise unavailable_error("an object name is not a sha256")
        return self.directory / sha256

    def _check_directory(self) -> None:
        if owned_folder(self.workspace, OBJECTS_DIRNAME) is None:
            raise unavailable_error("the objects folder is a symbolic link")

    def _read_clean(self, sha256: str) -> bytes | None:
        """The verified bytes of ``sha256``, ``None`` when absent; a damaged object raises."""
        path = self.path(sha256)
        if path.is_symlink():
            raise unavailable_error("an object is a symbolic link")
        try:
            blob = read_bytes_shared(path)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise unavailable_error("an object could not be read") from exc
        try:
            data = inflate(blob, MAX_OBJECT_BYTES)
        except ValueError as exc:
            raise unavailable_error(f"an object {exc}") from exc
        if object_sha256(data) != sha256:
            raise unavailable_error("an object does not match its name")
        return data

    def exists(self, sha256: str) -> bool:
        """True when the object is present and reads back clean."""
        self._check_directory()
        try:
            return self._read_clean(sha256) is not None
        except ObjectUnavailableError:
            return False

    def get(self, sha256: str) -> bytes:
        self._check_directory()
        data = self._read_clean(sha256)
        if data is None:
            raise unavailable_error("an object is missing")
        return data

    def put(self, data: bytes) -> str:
        """Store ``data`` and return its sha256; the same bytes are never written twice."""
        if len(data) > MAX_OBJECT_BYTES:
            raise unavailable_error("an object is too large to store")
        self._check_directory()
        sha256 = object_sha256(data)
        path = self.path(sha256)
        try:
            present = self._read_clean(sha256) is not None
        except ObjectUnavailableError:
            present = False
        if present:
            os.utime(path)
            return sha256
        compressed = zlib.compress(data, COMPRESS_LEVEL)
        atomic_write(path, lambda handle: handle.write(compressed), creation_mode=0o666)
        return sha256

    def put_all(self, blobs: Mapping[str, bytes]) -> None:
        """``put`` every blob; each key must be the sha256 of its bytes (a name is never trusted)."""
        for sha256, data in blobs.items():
            if self.put(data) != sha256:
                raise unavailable_error("an object does not match its name")
