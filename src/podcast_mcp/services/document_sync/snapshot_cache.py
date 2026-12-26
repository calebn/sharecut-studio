from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Any, Protocol

from podcast_mcp.services.document_sync.projection_types import ViewProjection
from podcast_mcp.util.fingerprint import file_stamp

FileCertificate = tuple[int, int, int, int, int]


def file_certificate(path: Path) -> FileCertificate | None:
    try:
        return file_stamp(path)
    except FileNotFoundError:
        return None


class _WorkspaceFile(Protocol):
    path: Path

    @property
    def loaded_file_revision(self) -> tuple[int, int, int, int] | None: ...


class OwnershipGuard:
    """Tracks the certified on-disk file stamp across nested project transactions."""

    def __init__(self) -> None:
        self.certificate: FileCertificate | None = None
        self._committed: FileCertificate | None = None

    def needs_reload(self, path: Path) -> bool:
        return file_certificate(path) != self.certificate

    def record_commit(
        self,
        path: Path,
        before_loaded: tuple[int, int, int, int] | None,
        after_loaded: tuple[int, int, int, int] | None,
    ) -> None:
        """Record the on-disk certificate only when this workspace committed a new revision."""
        if after_loaded is None or after_loaded == before_loaded:
            return
        cert = file_certificate(path)
        if cert is not None and cert[:4] == after_loaded:
            self._committed = cert

    @contextmanager
    def scope(self, ws: _WorkspaceFile) -> Iterator[None]:
        adopted = file_certificate(ws.path)
        before_loaded = ws.loaded_file_revision
        previous_committed = self._committed
        self._committed = None
        try:
            yield
        finally:
            committed = self._committed
            self._committed = previous_committed
            current = file_certificate(ws.path)
            after_loaded = ws.loaded_file_revision
            if current == adopted:
                self.certificate = adopted
            elif (
                current is not None
                and committed is not None
                and current == committed
                and after_loaded is not None
                and after_loaded != before_loaded
                and after_loaded == current[:4]
            ):
                self.certificate = current
            else:
                self.certificate = None


@dataclass(frozen=True)
class SnapshotKey:
    path: str
    revision: FileCertificate | None
    head: int
    projection: str
    dependencies: tuple[tuple[str, FileCertificate | str | None], ...]


def state_token(key: SnapshotKey) -> str:
    data = (key.revision, key.head, key.dependencies)
    return hashlib.sha256(json.dumps(data, separators=(",", ":")).encode()).hexdigest()


class SnapshotCache:
    def __init__(self, *, entries: int = 4, bytes_limit: int = 16 * 1024 * 1024) -> None:
        self._entries = entries
        self._bytes_limit = bytes_limit
        self._data: OrderedDict[SnapshotKey, bytes] = OrderedDict()
        self._bytes = 0
        self._lock = RLock()

    def get(self, key: SnapshotKey) -> Mapping[str, Any] | None:
        with self._lock:
            encoded = self._data.get(key)
            if encoded is None:
                return None
            self._data.move_to_end(key)
        value: Mapping[str, Any] = json.loads(encoded)
        return value

    def put(self, key: SnapshotKey, snapshot: dict[str, Any]) -> bool:
        if key.projection == ViewProjection.FULL:
            return False
        encoded = json.dumps(snapshot, separators=(",", ":")).encode()
        if key.revision is None or len(encoded) > self._bytes_limit:
            return False
        with self._lock:
            for old in list(self._data):
                if (old.path, old.projection) == (key.path, key.projection):
                    self._bytes -= len(self._data.pop(old))
            self._data[key] = encoded
            self._bytes += len(encoded)
            while len(self._data) > self._entries or self._bytes > self._bytes_limit:
                _, removed = self._data.popitem(last=False)
                self._bytes -= len(removed)
        return True


snapshot_cache = SnapshotCache()
