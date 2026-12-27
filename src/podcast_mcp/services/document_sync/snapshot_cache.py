from __future__ import annotations

import hashlib
import json
import zlib
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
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

    def _same_path_non_full_count(self, path: str) -> int:
        return sum(
            1
            for existing in self._data
            if existing.path == path and existing.projection != ViewProjection.FULL
        )

    def _evict_one(self, *, keep: SnapshotKey | None = None) -> bool:
        protect_same_path = keep is not None and keep.projection == ViewProjection.FULL
        full_victim = next(
            (k for k in self._data if k != keep and k.projection == ViewProjection.FULL),
            None,
        )
        if full_victim is not None:
            self._pop_key(full_victim)
            return True
        victim = next(
            (
                k
                for k in self._data
                if k != keep
                and not (protect_same_path and keep is not None and k.path == keep.path)
            ),
            None,
        )
        if victim is None:
            return False
        self._pop_key(victim)
        return True

    def _trim(self, *, keep: SnapshotKey | None = None) -> None:
        while len(self._data) > self._entries or self._bytes > self._bytes_limit:
            if not self._evict_one(keep=keep):
                if keep is not None and keep in self._data:
                    self._pop_key(keep)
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
                or self._same_path_non_full_count(key.path) >= self._entries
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
            return key in self._data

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
        unprotected_bytes = sum(
            other.byte_size
            for existing, other in self._data.items()
            if existing != key
            and not (key.projection == ViewProjection.FULL and existing.path == key.path)
        )
        if self._bytes + (new_size - old_size) - unprotected_bytes > self._bytes_limit:
            return False
        entry.encoded = encoded
        entry.encoded_compressed = compressed
        entry.wire = wire
        self._bytes += new_size - old_size
        self._data.move_to_end(key)
        self._trim(keep=key)
        return key in self._data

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


_LISTEN_STAMP_LOCK = RLock()
_LISTEN_STAMP_CACHE: dict[
    tuple[str, str],
    tuple[
        tuple[FileCertificate | None, FileCertificate | None],
        datetime | None,
        str,
    ],
] = {}


def _registry_db_stamp(
    reg: object,
) -> tuple[str, tuple[FileCertificate | None, FileCertificate | None]] | None:
    db_path = getattr(reg, "db_path", None)
    if not isinstance(db_path, Path):
        return None
    wal_path = db_path.with_name(f"{db_path.name}-wal")
    return str(db_path), (file_certificate(db_path), file_certificate(wal_path))


def _next_listen_deadline(
    active: list[dict[str, Any]],
    pending: list[dict[str, Any]],
) -> datetime | None:
    deadlines: list[datetime] = []
    for row in active:
        raw = row.get("expires_at")
        if isinstance(raw, str) and raw:
            try:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                deadlines.append(parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC))
            except ValueError:
                pass
    for row in pending:
        raw = row.get("restorable_until")
        if isinstance(raw, str) and raw:
            try:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                deadlines.append(parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC))
            except ValueError:
                pass
    return min(deadlines) if deadlines else None


def live_listen_stamp(workspace: Path) -> str:
    """Digest of tracked Deliver Listen registry/pending state without loading the project."""
    from podcast_mcp.services.collaboration import get_share_registry, share_is_usable

    key = str(workspace.resolve())
    now = datetime.now(UTC)
    reg = get_share_registry()
    db_info = _registry_db_stamp(reg)
    if db_info is not None:
        db_key, stamp_pair = db_info
        with _LISTEN_STAMP_LOCK:
            cached = _LISTEN_STAMP_CACHE.get((key, db_key))
            if cached is not None:
                cached_pair, deadline, digest = cached
                if cached_pair == stamp_pair and (deadline is None or now < deadline):
                    return digest
    active_rows = [dict(r) for r in reg.list_active_for_workspace(key) if r.get("deliver_listen")]
    pending_rows = [dict(r) for r in reg.list_pending(key)]
    active = sorted(
        (
            str(row.get("id") or ""),
            bool(row.get("paused")),
            share_is_usable(row, now=now),
            str(row.get("review_version_id") or ""),
        )
        for row in active_rows
    )
    pending = sorted(
        (
            str(row.get("id") or ""),
            str(row.get("group_id") or ""),
            str(row.get("restorable_until") or ""),
        )
        for row in pending_rows
    )
    digest = hashlib.sha256(
        json.dumps((active, pending), separators=(",", ":")).encode()
    ).hexdigest()
    if db_info is not None:
        db_key, stamp_pair = db_info
        deadline = _next_listen_deadline(active_rows, pending_rows)
        with _LISTEN_STAMP_LOCK:
            _LISTEN_STAMP_CACHE[(key, db_key)] = (stamp_pair, deadline, digest)
    return digest


def dependencies_match(
    project_path: Path,
    dependencies: tuple[tuple[str, FileCertificate | str | None], ...],
    *,
    defaults_fn: Callable[[Path], Mapping[str, Any]],
    mix_rebuild_fn: Callable[[Path], float | None],
    live_listen_fn: Callable[[Path], str] | None = None,
    reconcile_pending_fn: Callable[[Path], bool] | None = None,
) -> bool:
    """Verify every recorded projection dependency without calling ``load_project``."""
    ws_dir = project_path.parent
    for name, expected in dependencies:
        if name == "defaults":
            if defaults_digest(defaults_fn(project_path)) != expected:
                return False
        elif name == "mix_rebuild":
            until = mix_rebuild_fn(project_path)
            stamp = None if until is None else f"{until:.6f}"
            if stamp != expected:
                return False
        elif name == "live_listen":
            fn = live_listen_stamp if live_listen_fn is None else live_listen_fn
            if fn(ws_dir) != expected:
                return False
        elif name == "reconcile_pending":
            if reconcile_pending_fn is None:
                from podcast_mcp.services.pipeline import reconcile_pending

                reconcile_pending_fn = reconcile_pending
            if ("1" if reconcile_pending_fn(project_path) else "0") != expected:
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
    from podcast_mcp.services.pipeline import reconcile_pending, run_defaults_for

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
            live_listen_fn=live_listen_stamp,
            reconcile_pending_fn=reconcile_pending,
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
