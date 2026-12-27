from __future__ import annotations

import hashlib
import json
import zlib
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Any, Protocol, cast

from podcast_mcp.services.document_sync.projection_types import (
    ViewProjection,
    parse_view_projection,
)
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


@dataclass
class _CacheEntry:
    encoded: bytes
    wire: bytes | None = None
    encoded_compressed: bool = False

    @property
    def byte_size(self) -> int:
        return len(self.encoded) + (0 if self.wire is None else len(self.wire))

    def decode_snapshot(self) -> Mapping[str, Any]:
        return _decode_snapshot(self.encoded, self.encoded_compressed)


def _decode_snapshot(raw: bytes, compressed: bool) -> Mapping[str, Any]:
    payload = zlib.decompress(raw) if compressed else raw
    return cast(Mapping[str, Any], json.loads(payload))


class SnapshotCache:
    """Bounded LRU cache of immutable document snapshots and pre-encoded HTTP wire bytes."""

    def __init__(
        self,
        *,
        entries: int = 4,
        bytes_limit: int = 16 * 1024 * 1024,
        full_entries: int = 1,
    ) -> None:
        self._entries = entries
        self._bytes_limit = bytes_limit
        self._full_entries = min(full_entries, entries)
        self._data: OrderedDict[SnapshotKey, _CacheEntry] = OrderedDict()
        self._by_target: dict[tuple[str, str], SnapshotKey] = {}
        self._bytes = 0
        self._lock = RLock()

    def _pop_key(self, key: SnapshotKey) -> _CacheEntry | None:
        entry = self._data.pop(key, None)
        if entry is None:
            return None
        self._bytes -= entry.byte_size
        if self._by_target.get((key.path, key.projection)) == key:
            del self._by_target[(key.path, key.projection)]
        return entry

    def _same_path_non_full_bytes(self, path: str) -> int:
        return sum(
            entry.byte_size
            for existing, entry in self._data.items()
            if existing.path == path and existing.projection != ViewProjection.FULL
        )

    def _evict_one(self, *, keep: SnapshotKey | None = None) -> bool:
        full_victim = next(
            (k for k in self._data if k != keep and k.projection == ViewProjection.FULL),
            None,
        )
        if full_victim is not None:
            self._pop_key(full_victim)
            return True
        victim = next((k for k in self._data if k != keep), None)
        if victim is None:
            return False
        self._pop_key(victim)
        return True

    def _trim(self, *, keep: SnapshotKey | None = None) -> None:
        while len(self._data) > self._entries or self._bytes > self._bytes_limit:
            if not self._evict_one(keep=keep):
                break

    def get(self, key: SnapshotKey) -> Mapping[str, Any] | None:
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return None
            self._data.move_to_end(key)
            encoded, compressed = entry.encoded, entry.encoded_compressed
        return _decode_snapshot(encoded, compressed)

    def put(self, key: SnapshotKey, snapshot: dict[str, Any]) -> bool:
        encoded = json.dumps(snapshot, separators=(",", ":")).encode()
        if key.revision is None or len(encoded) > self._bytes_limit:
            return False
        with self._lock:
            is_full = key.projection == ViewProjection.FULL
            if is_full and (
                self._full_entries <= 0
                or len(encoded) + self._same_path_non_full_bytes(key.path) > self._bytes_limit
            ):
                return False
            existing = self._by_target.get((key.path, key.projection))
            if existing is not None:
                self._pop_key(existing)
            if is_full:
                full_keys = [k for k in self._data if k.projection == ViewProjection.FULL]
                while len(full_keys) >= self._full_entries:
                    self._pop_key(full_keys.pop(0))
            entry = _CacheEntry(encoded=encoded)
            self._data[key] = entry
            self._by_target[(key.path, key.projection)] = key
            self._bytes += entry.byte_size
            self._trim(keep=key)
        return True

    def attach_wire(
        self,
        resolved_path: str,
        projection: str,
        expected_token: str | None,
        wire: bytes,
    ) -> None:
        """Attach validated HTTP wire bytes when the active entry matches *expected_token*."""
        if expected_token is None:
            return
        with self._lock:
            key = self._by_target.get((resolved_path, projection))
            if key is None or state_token(key) != expected_token:
                return
            self._set_entry_wire(key, wire)

    def _set_entry_wire(self, key: SnapshotKey, wire: bytes) -> bool:
        entry = self._data.get(key)
        if entry is None:
            return False
        encoded = entry.encoded
        compressed = entry.encoded_compressed
        non_full_bytes = (
            self._same_path_non_full_bytes(key.path) if key.projection == ViewProjection.FULL else 0
        )
        if not compressed and len(encoded) + len(wire) + non_full_bytes > self._bytes_limit:
            candidate = zlib.compress(encoded, 1)
            if len(candidate) < len(encoded):
                encoded = candidate
                compressed = True
        new_size = len(encoded) + len(wire)
        if new_size + non_full_bytes > self._bytes_limit:
            return False
        old_size = entry.byte_size
        entry.encoded = encoded
        entry.encoded_compressed = compressed
        entry.wire = wire
        self._bytes += new_size - old_size
        self._data.move_to_end(key)
        self._trim(keep=key)
        return True

    def lookup_wire(
        self,
        resolved_path: str,
        projection: str,
        *,
        validate_key: Callable[[SnapshotKey], bool],
        encode_wire: Callable[[Mapping[str, Any]], bytes],
    ) -> bytes | None:
        """Return certified HTTP wire JSON bytes without opening the project when valid."""
        with self._lock:
            candidate = self._by_target.get((resolved_path, projection))
            entry = None if candidate is None else self._data.get(candidate)
            if candidate is None or entry is None:
                return None
            cached_wire = entry.wire
            encoded, compressed = entry.encoded, entry.encoded_compressed
        if not validate_key(candidate):
            return None
        if cached_wire is not None:
            with self._lock:
                if self._data.get(candidate) is entry and entry.wire is not None:
                    self._data.move_to_end(candidate)
                    return entry.wire
            return None
        raw = _decode_snapshot(encoded, compressed)
        built = encode_wire(raw)
        if not validate_key(candidate):
            return None
        with self._lock:
            if self._data.get(candidate) is entry:
                self._set_entry_wire(candidate, built)
        return built


def defaults_digest(defaults: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(dict(defaults), sort_keys=True).encode()).hexdigest()


def dependencies_match(
    project_path: Path,
    dependencies: tuple[tuple[str, FileCertificate | str | None], ...],
    *,
    defaults_fn: Callable[[Path], Mapping[str, Any]],
    mix_rebuild_fn: Callable[[Path], float | None],
) -> bool:
    """Verify every recorded projection dependency without calling ``load_project``."""
    for name, expected in dependencies:
        if name == "defaults":
            if defaults_digest(defaults_fn(project_path)) != expected:
                return False
        elif name == "mix_rebuild":
            until = mix_rebuild_fn(project_path)
            stamp = None if until is None else f"{until:.6f}"
            if stamp != expected:
                return False
        elif file_certificate(Path(name)) != expected:
            return False
    return True


def resolve_cached_snapshot_wire(
    cache: SnapshotCache,
    project_path: str | Path,
    *,
    projection: str,
    encode_wire: Callable[[Mapping[str, Any]], bytes],
) -> bytes:
    """Return validated HTTP JSON bytes, skipping ``load_project`` on warm certified hits."""
    from podcast_mcp.project.io import adopt_retired_entry_file
    from podcast_mcp.services.document_sync.service import (
        DocumentSyncService,
        document_server_seq,
    )
    from podcast_mcp.services.jobs import shared_job_manager
    from podcast_mcp.services.pipeline import run_defaults_for

    resolved = adopt_retired_entry_file(project_path)
    proj = parse_view_projection(str(projection), default=ViewProjection.SHELL).value
    resolved_str = str(resolved)

    def _mix_rebuild(path: Path) -> float | None:
        return shared_job_manager().mix_rebuild_until(path)

    def _valid(key: SnapshotKey) -> bool:
        rev_before = file_certificate(resolved)
        if rev_before is None or key.revision != rev_before:
            return False
        seq_before = document_server_seq(resolved)
        if seq_before is None or key.head != seq_before:
            return False
        if not dependencies_match(
            resolved,
            key.dependencies,
            defaults_fn=run_defaults_for,
            mix_rebuild_fn=_mix_rebuild,
        ):
            return False
        return (
            file_certificate(resolved) == rev_before and document_server_seq(resolved) == seq_before
        )

    hit = cache.lookup_wire(resolved_str, proj, validate_key=_valid, encode_wire=encode_wire)
    if hit is not None:
        return hit
    raw = DocumentSyncService.open(resolved).document_snapshot(projection=proj)
    wire = encode_wire(raw)
    if not raw.get("resync"):
        token = raw.get("state_token")
        cache.attach_wire(resolved_str, proj, token if isinstance(token, str) else None, wire)
    return wire


snapshot_cache = SnapshotCache()
