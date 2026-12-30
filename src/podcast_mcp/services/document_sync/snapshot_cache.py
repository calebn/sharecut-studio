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
from uuid import uuid4

from podcast_mcp.services.document_sync.projection_types import (
    ViewProjection,
    parse_view_projection,
)
from podcast_mcp.util.bounded_cache import BoundedCache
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

    @property
    def loaded_file_stamp(self) -> FileCertificate | None: ...


class OwnershipGuard:
    """Tracks the certified on-disk file stamp across nested project transactions."""

    def __init__(self, ws: _WorkspaceFile | None = None) -> None:
        rev = None if ws is None else ws.loaded_file_revision
        stamp = None if ws is None else getattr(ws, "loaded_file_stamp", None)
        self.certificate: FileCertificate | None = (
            stamp if rev is not None and stamp is not None and stamp[:4] == rev else None
        )
        self._known_ws_stamp: FileCertificate | None = stamp
        self._committed: FileCertificate | None = None

    def needs_reload(self, path: Path, *, ws: _WorkspaceFile | None = None) -> bool:
        cert = file_certificate(path)
        if cert == self.certificate:
            return False
        if ws is not None and cert is not None:
            stamp = getattr(ws, "loaded_file_stamp", None)
            rev = ws.loaded_file_revision
            if (
                rev is not None
                and stamp is not None
                and stamp != self._known_ws_stamp
                and cert == stamp
                and stamp[:4] == rev
            ):
                self.certificate = cert
                self._known_ws_stamp = stamp
                return False
        return True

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
            self._known_ws_stamp = getattr(ws, "loaded_file_stamp", None)


@dataclass(frozen=True)
class SnapshotKey:
    path: str
    revision: FileCertificate | None
    head: int
    projection: str
    dependencies: tuple[tuple[str, FileCertificate | str | None], ...]


_PROCESS = uuid4().hex


def state_token(key: SnapshotKey) -> str:
    """Names one state of one server process, which alone knows what its pages hold of it."""
    data = (_PROCESS, key.revision, key.head, key.dependencies)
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

    def _same_path_shell_bytes(self, path: str) -> int:
        shell_key = self._by_target.get((path, ViewProjection.SHELL))
        if shell_key is None:
            return 0
        entry = self._data.get(shell_key)
        return 0 if entry is None else entry.byte_size

    def _evict_one(self, *, keep: SnapshotKey | None = None) -> bool:
        protected_shell = (
            self._by_target.get((keep.path, ViewProjection.SHELL))
            if keep is not None and keep.projection == ViewProjection.FULL
            else None
        )
        full_victim = next(
            (k for k in self._data if k != keep and k.projection == ViewProjection.FULL),
            None,
        )
        if full_victim is not None:
            self._pop_key(full_victim)
            return True
        victim = next(
            (k for k in self._data if k != keep and k != protected_shell),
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
                or (
                    self._entries <= 1
                    and self._by_target.get((key.path, ViewProjection.SHELL)) is not None
                )
                or len(encoded) + self._same_path_shell_bytes(key.path) > self._bytes_limit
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
        shell_bytes = (
            self._same_path_shell_bytes(key.path) if key.projection == ViewProjection.FULL else 0
        )
        if not compressed and len(encoded) + len(wire) + shell_bytes > self._bytes_limit:
            candidate = zlib.compress(encoded, 1)
            if len(candidate) < len(encoded):
                encoded = candidate
                compressed = True
        new_size = len(encoded) + len(wire)
        if new_size + shell_bytes > self._bytes_limit:
            return False
        old_size = entry.byte_size
        protected_shell = (
            self._by_target.get((key.path, ViewProjection.SHELL))
            if key.projection == ViewProjection.FULL
            else None
        )
        unprotected_bytes = sum(
            other.byte_size
            for existing, other in self._data.items()
            if existing != key and existing != protected_shell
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


_DEFAULTS_DIGEST_CACHE: BoundedCache[tuple[Any, ...], tuple[bytes | None, bytes | None, str]] = (
    BoundedCache(8)
)
_ORIGINALS: tuple[Any, Any] | None = None


def _read_optional_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes() if path.is_file() else None
    except OSError:
        return None


def _original_defaults_loaders() -> tuple[Any, Any]:
    global _ORIGINALS
    if _ORIGINALS is None:
        import podcast_mcp.services.pipeline as pipeline_mod
        from podcast_mcp.config import defaults as defaults_mod

        _ORIGINALS = (defaults_mod.load_defaults, pipeline_mod.run_defaults_for)
    return _ORIGINALS


def effective_defaults_digest(
    project_path: Path,
    *,
    defaults_fn: Callable[[Path], Mapping[str, Any]] | None = None,
) -> str:
    """SHA-256 digest of ``run_defaults_for(project_path)``, cached by defaults and prefs bytes."""
    import podcast_mcp.services.pipeline as pipeline_mod
    from podcast_mcp import settings
    from podcast_mcp.config import defaults as defaults_mod

    orig_load, orig_run = _original_defaults_loaders()
    if (
        (defaults_fn is None or defaults_fn is orig_run)
        and pipeline_mod.run_defaults_for is orig_run
        and defaults_mod.load_defaults is orig_load
    ):
        staged = pipeline_mod.config_store().peek(project_path)
        if staged is not None and staged.edited:
            return defaults_digest(staged.config)
        override = settings.raw("PODCAST_MCP_PIPELINE_DEFAULTS")
        path = Path(override).expanduser() if override else defaults_mod._DEFAULTS_PATH
        if not override or path.is_file():
            raw = path.read_bytes() if path.is_file() else None
            prefs_path = defaults_mod._cache_root() / "prefs.yaml"
            prefs_raw = _read_optional_bytes(prefs_path)
            key = (
                override,
                str(path),
                str(prefs_path),
                settings.raw("PODCAST_WHISPER_MODEL"),
                settings.raw("PODCAST_MCP_CACHE"),
            )
            hit = _DEFAULTS_DIGEST_CACHE.get(key)
            if hit is not None and hit[0] == raw and hit[1] == prefs_raw:
                return hit[2]
            digest = defaults_digest(defaults_mod.load_defaults())
            _DEFAULTS_DIGEST_CACHE.put(key, (raw, prefs_raw, digest))
            return digest
    resolved_fn = pipeline_mod.run_defaults_for if defaults_fn is None else defaults_fn
    return defaults_digest(resolved_fn(project_path))


def live_listen_stamp(workspace: Path) -> str:
    """Digest of tracked Deliver Listen registry/pending state without loading the project."""
    from podcast_mcp.services.collaboration import ShareService

    return ShareService.live_listen_stamp(workspace)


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
            if effective_defaults_digest(project_path, defaults_fn=defaults_fn) != expected:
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
