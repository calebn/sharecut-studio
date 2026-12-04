"""Sqlite append-only command log + materialized snapshot."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from typing import Any, TypeVar, cast
from weakref import WeakKeyDictionary, WeakValueDictionary

from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME
from podcast_mcp.services.app import assert_workspace_admitted, normalize_workspace_path
from podcast_mcp.services.session_sync.commands import presence_color_index
from podcast_mcp.services.session_sync.sqlite import connect_session_db
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.sqlite_open import close_sqlite_connection, sqlite_connection_finalizer
from podcast_mcp.util.sqlite_tx import immediate_transaction
from podcast_mcp.util.workspace_admission import WorkspaceRef, operation

_TABLE_PREFIX_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_StoreT = TypeVar("_StoreT")
_DRAIN_CANCEL_STEP_SEC = 0.05


def _workspace_root(workspace: WorkspaceRef | Path | None) -> Path | None:
    if workspace is None:
        return None
    raw = workspace.path if isinstance(workspace, WorkspaceRef) else workspace
    return normalize_workspace_path(raw)


def _thread_op_depths() -> dict[Path, int]:
    depths = getattr(_THREAD_STORE_OPS, "depths", None)
    if depths is None:
        depths = {}
        _THREAD_STORE_OPS.depths = depths
    return cast("dict[Path, int]", depths)


@contextmanager
def _track_store_op(workspace: WorkspaceRef | Path | None) -> Iterator[None]:
    root = _workspace_root(workspace)
    if root is None:
        yield
        return
    depths = _thread_op_depths()
    prev_depth = depths.get(root, 0)
    with _STORE_CACHE_LOCK:
        if prev_depth == 0:
            assert_workspace_admitted(root)
        _ACTIVE_STORE_OPS[root] = _ACTIVE_STORE_OPS.get(root, 0) + 1
    depths[root] = prev_depth + 1
    try:
        yield
    finally:
        if prev_depth == 0:
            depths.pop(root, None)
        else:
            depths[root] = prev_depth
        with _STORE_CACHE_LOCK:
            remaining = _ACTIVE_STORE_OPS.get(root, 1) - 1
            if remaining <= 0:
                _ACTIVE_STORE_OPS.pop(root, None)
                _STORE_ACTIVITY_COND.notify_all()
            else:
                _ACTIVE_STORE_OPS[root] = remaining


def register_workspace_store(store: object, workspace: WorkspaceRef | Path | None) -> None:
    """Remember a live SQLite store under ``workspace`` so drain closes uncached owners too."""
    root = _workspace_root(workspace)
    if root is None:
        return
    with _STORE_CACHE_LOCK:
        _LIVE_STORES[store] = root


class StoreCachePin:
    def __init__(self, paths: tuple[Path, ...]) -> None:
        self._paths = paths
        self._released = False

    def release(self) -> None:
        with _STORE_CACHE_LOCK:
            if self._released:
                return
            self._released = True
            for path in self._paths:
                current = _PINNED_STORES.get(path)
                if current is None:
                    continue
                count, stores = current
                if count == 1:
                    del _PINNED_STORES[path]
                else:
                    _PINNED_STORES[path] = (count - 1, stores)
            _STORE_ACTIVITY_COND.notify_all()


def pin_cached_stores(paths: Iterable[Path]) -> StoreCachePin:
    resolved = tuple(dict.fromkeys(path.resolve() for path in paths))
    with _STORE_CACHE_LOCK:
        for path in resolved:
            ws = _workspace_root(store_workspace(path, None))
            if ws is not None:
                assert_workspace_admitted(ws)
        for path in resolved:
            current = _PINNED_STORES.get(path)
            if current is not None:
                _PINNED_STORES[path] = (current[0] + 1, current[1])
                continue
            stores = {
                id(store): store for key, store in list(_STORE_CACHE.items()) if key[0] == path
            }
            _PINNED_STORES[path] = (1, stores)
    return StoreCachePin(resolved)


def store_workspace(
    db_path: Path, workspace_ref: WorkspaceRef | Path | None
) -> WorkspaceRef | Path | None:
    """Identify explicitly bound stores and path-only workspace SQLite callers."""
    if workspace_ref is not None:
        return workspace_ref
    session = db_path.parent
    if session.name == "session" and session.parent.name == "artifacts":
        return session.parent.parent
    return None


def store_operation(
    workspace: WorkspaceRef | Path | None,
) -> AbstractContextManager[WorkspaceRef | None]:
    return operation(workspace) if workspace is not None else nullcontext()


@contextmanager
def open_store_operation(
    db_path: Path, workspace_ref: WorkspaceRef | Path | None
) -> Iterator[WorkspaceRef | None]:
    workspace = store_workspace(db_path, workspace_ref)
    with _track_store_op(workspace), store_operation(workspace) as admitted:
        if isinstance(workspace_ref, WorkspaceRef):
            yield workspace_ref
        elif admitted is not None and (admitted.path / EPISODE_PROJECT_FILENAME).is_file():
            yield WorkspaceRef(admitted.path, admitted.generation, EPISODE_PROJECT_FILENAME)
        else:
            yield admitted


@contextmanager
def store_access(workspace_ref: WorkspaceRef | None, lock: threading.RLock) -> Iterator[None]:
    with _track_store_op(workspace_ref), store_operation(workspace_ref), lock:
        yield


def cached_store(
    path: Path,
    *,
    kind: str,
    variant: str = "",
    factory: Callable[[], _StoreT],
    create: bool = True,
    workspace_ref: WorkspaceRef | Path | None = None,
) -> _StoreT | None:
    workspace = store_workspace(path, workspace_ref)
    if not create and isinstance(workspace, Path) and not workspace.is_dir():
        return None
    with _track_store_op(workspace), store_operation(workspace) as admitted:
        resolved = path.resolve()
        key = (resolved, kind, variant, admitted)
        with _STORE_CACHE_LOCK:
            store = _STORE_CACHE.get(key)
            if store is None:
                if not create and not resolved.is_file():
                    return None
                store = factory()
                _STORE_CACHE[key] = store
                root = _workspace_root(admitted or workspace)
                if root is not None:
                    _LIVE_STORES[store] = root
                pinned = _PINNED_STORES.get(resolved)
                if pinned is not None:
                    pinned[1][id(store)] = store
            return cast(_StoreT, store)


def drop_cached_stores_for_tests(*, kind: str, variant: str | None = None) -> list[object]:
    with _STORE_CACHE_LOCK:
        keys = [
            key
            for key in list(_STORE_CACHE)
            if key[1] == kind and (variant is None or key[2] == variant)
        ]
        if any(_PINNED_STORES.get(key[0]) for key in keys):
            raise RuntimeError("cannot drop cached stores while a workspace is pinned")
        stores = [_STORE_CACHE.pop(key) for key in keys]
    for store in stores:
        close = getattr(store, "close", None)
        if close is not None:
            close()
    return stores


def drop_cached_stores_under(workspace: Path) -> None:
    """Close and forget the cached stores of one workspace's files, so none holds them open.

    Pinned stores go too: after a move their path is stale, so no owner can keep using them.
    """
    root = normalize_workspace_path(workspace)
    with _STORE_CACHE_LOCK:
        keys = [
            key
            for key in list(_STORE_CACHE)
            if normalize_workspace_path(key[0]).is_relative_to(root)
        ]
        stores = [_STORE_CACHE.pop(key, None) for key in keys]
    for store in stores:
        close = getattr(store, "close", None)
        if close is not None:
            close()


def _has_active_pins_under(root: Path) -> bool:
    return any(
        normalize_workspace_path(pin_path).is_relative_to(root) for pin_path in _PINNED_STORES
    )


def wait_store_operations_idle(
    workspace: Path,
    *,
    deadline: float,
    cancel_check: Callable[[], bool] | None = None,
) -> bool:
    """Wait until every in-flight SQLite store operation under ``workspace`` finishes."""
    root = normalize_workspace_path(workspace)
    with _STORE_CACHE_LOCK:
        while _ACTIVE_STORE_OPS.get(root, 0) > 0:
            if cancel_check is not None and cancel_check():
                raise CancelledProgress("cancelled while waiting for SQLite store operations")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            step = remaining if cancel_check is None else min(remaining, _DRAIN_CANCEL_STEP_SEC)
            _STORE_ACTIVITY_COND.wait(timeout=step)
        return True


def drain_cached_stores_under(
    workspace: Path,
    *,
    deadline: float,
    cancel_check: Callable[[], bool] | None = None,
) -> bool:
    """Wait for all pins and active SQLite ops under ``workspace`` to finish, then close cleanly.

    Returns ``False`` if any pin or active store operation remains when ``deadline`` expires,
    leaving connections untouched instead of force-closing an in-flight transaction.
    """
    root = normalize_workspace_path(workspace)
    with _STORE_CACHE_LOCK:
        while _ACTIVE_STORE_OPS.get(root, 0) > 0 or _has_active_pins_under(root):
            if cancel_check is not None and cancel_check():
                raise CancelledProgress("cancelled while draining workspace SQLite stores")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            step = remaining if cancel_check is None else min(remaining, _DRAIN_CANCEL_STEP_SEC)
            _STORE_ACTIVITY_COND.wait(timeout=step)

        keys = [
            key
            for key in list(_STORE_CACHE)
            if normalize_workspace_path(key[0]).is_relative_to(root)
        ]
        by_id: dict[int, object] = {}
        for key in keys:
            store = _STORE_CACHE.pop(key, None)
            if store is not None:
                by_id[id(store)] = store
        for store, owner_root in list(_LIVE_STORES.items()):
            if owner_root == root or owner_root.is_relative_to(root):
                by_id[id(store)] = store
                _LIVE_STORES.pop(store, None)
        stores = list(by_id.values())

    for store in stores:
        close = getattr(store, "close", None)
        if close is not None:
            close()
    return True


_STORE_CACHE: WeakValueDictionary[tuple[Path, str, str, WorkspaceRef | None], object] = (
    WeakValueDictionary()
)
_STORE_CACHE_LOCK = threading.RLock()
_STORE_ACTIVITY_COND = threading.Condition(_STORE_CACHE_LOCK)
_PINNED_STORES: dict[Path, tuple[int, dict[int, object]]] = {}
_ACTIVE_STORE_OPS: dict[Path, int] = {}
_LIVE_STORES: WeakKeyDictionary[object, Path] = WeakKeyDictionary()
_THREAD_STORE_OPS = threading.local()


class ClientSequenceConflictError(ValueError):
    """An explicit sequence names a different persisted command."""


def _validate_table_prefix(prefix: str) -> str:
    if prefix == "":
        return prefix
    if not _TABLE_PREFIX_RE.fullmatch(prefix):
        raise CodedValueError(f"invalid table_prefix: {prefix!r}", code="sync_table_prefix_invalid")
    return prefix


def _schema(prefix: str) -> str:
    p = prefix
    return f"""
CREATE TABLE IF NOT EXISTS {p}commands (
  server_seq INTEGER PRIMARY KEY AUTOINCREMENT,
  command_id TEXT NOT NULL UNIQUE,
  client_id TEXT NOT NULL,
  client_seq INTEGER NOT NULL,
  role TEXT NOT NULL,
  type TEXT NOT NULL,
  payload TEXT NOT NULL,
  causation_id TEXT,
  ts_ns INTEGER NOT NULL,
  UNIQUE (client_id, client_seq)
);

CREATE TABLE IF NOT EXISTS {p}snapshot (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  server_seq INTEGER NOT NULL DEFAULT 0,
  data TEXT NOT NULL,
  updated_at_ns INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS {p}clients (
  client_id TEXT PRIMARY KEY,
  role TEXT NOT NULL,
  label TEXT,
  acked_server_seq INTEGER NOT NULL DEFAULT 0,
  last_seen_ns INTEGER NOT NULL,
  playhead_sec REAL,
  meta TEXT
);
"""


def _table(prefix: str, name: str) -> str:
    ident = prefix + name
    if ident != name and not _TABLE_PREFIX_RE.fullmatch(ident):
        raise CodedValueError(f"invalid table name: {ident!r}", code="sync_table_name_invalid")
    return ident


def _sql_bundle(prefix: str) -> dict[str, str]:
    """Bind validated table names once so execute() never interpolates identifiers."""
    commands = _table(prefix, "commands")
    snapshot = _table(prefix, "snapshot")
    clients = _table(prefix, "clients")

    def bind(sql: str) -> str:
        return (
            sql.replace("__COMMANDS__", commands)
            .replace("__SNAPSHOT__", snapshot)
            .replace("__CLIENTS__", clients)
        )

    return {
        "get_snapshot": bind(
            "SELECT server_seq, data, updated_at_ns FROM __SNAPSHOT__ WHERE id = 1"
        ),
        "put_snapshot": bind(
            "INSERT INTO __SNAPSHOT__ (id, server_seq, data, updated_at_ns) "
            "VALUES (1, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
            "server_seq = excluded.server_seq, data = excluded.data, "
            "updated_at_ns = excluded.updated_at_ns"
        ),
        "find_client_seq": bind(
            "SELECT server_seq, command_id, client_id, client_seq, role, "
            "type, payload, causation_id, ts_ns FROM __COMMANDS__ "
            "WHERE client_id = ? AND client_seq = ?"
        ),
        "find_command_id": bind(
            "SELECT server_seq, command_id, client_id, client_seq, role, "
            "type, payload, causation_id, ts_ns FROM __COMMANDS__ WHERE command_id = ?"
        ),
        "insert_command": bind(
            "INSERT INTO __COMMANDS__ (command_id, client_id, client_seq, role, type, "
            "payload, causation_id, ts_ns) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
        ),
        "insert_generated_command": bind(
            "INSERT INTO __COMMANDS__ (command_id, client_id, client_seq, role, type, "
            "payload, causation_id, ts_ns) VALUES (?, ?, "
            "(SELECT COALESCE(MIN(client_seq), 0) - 1 FROM __COMMANDS__ "
            "WHERE client_id = ? AND client_seq < 0), "
            "?, ?, ?, ?, ?)"
        ),
        "commands_after": bind(
            "SELECT server_seq, command_id, client_id, client_seq, role, "
            "type, payload, causation_id, ts_ns FROM __COMMANDS__ "
            "WHERE server_seq > ? ORDER BY server_seq ASC"
        ),
        "command_at": bind(
            "SELECT server_seq, command_id, client_id, client_seq, role, "
            "type, payload, causation_id, ts_ns FROM __COMMANDS__ WHERE server_seq = ?"
        ),
        "prune_clients": bind("DELETE FROM __CLIENTS__ WHERE last_seen_ns < ?"),
        "select_client": bind("SELECT acked_server_seq, meta FROM __CLIENTS__ WHERE client_id = ?"),
        "upsert_client": bind(
            "INSERT INTO __CLIENTS__ (client_id, role, label, acked_server_seq, "
            "last_seen_ns, playhead_sec, meta) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(client_id) DO UPDATE SET role = excluded.role, "
            "label = COALESCE(excluded.label, __CLIENTS__.label), "
            "acked_server_seq = CASE WHEN excluded.acked_server_seq > "
            "__CLIENTS__.acked_server_seq THEN excluded.acked_server_seq ELSE "
            "__CLIENTS__.acked_server_seq END, last_seen_ns = excluded.last_seen_ns, "
            "playhead_sec = COALESCE(excluded.playhead_sec, __CLIENTS__.playhead_sec), "
            "meta = excluded.meta"
        ),
        "live_client_ids": bind("SELECT client_id FROM __CLIENTS__ WHERE last_seen_ns >= ?"),
        "delete_client": bind("DELETE FROM __CLIENTS__ WHERE client_id = ?"),
        "delete_all_commands": bind("DELETE FROM __COMMANDS__"),
        "delete_all_clients": bind("DELETE FROM __CLIENTS__"),
        "list_clients": bind(
            "SELECT client_id, role, label, acked_server_seq, last_seen_ns, "
            "playhead_sec, meta FROM __CLIENTS__ WHERE last_seen_ns >= ? ORDER BY client_id"
        ),
    }


def sync_store_cache_key(path: Path, table_prefix: str = "") -> str:
    return f"{path.resolve()}|{table_prefix}"


def _cached_sync_store(
    path: Path,
    *,
    table_prefix: str,
    enforce_command_ids: bool,
    create: bool,
    workspace_ref: WorkspaceRef | Path | None,
) -> SyncStore | None:
    store = cached_store(
        path,
        kind="sync",
        variant=table_prefix,
        factory=lambda: SyncStore(
            path,
            table_prefix=table_prefix,
            enforce_command_ids=enforce_command_ids,
            create=create,
            workspace_ref=workspace_ref,
        ),
        create=create,
        workspace_ref=workspace_ref,
    )
    if store is not None and store.enforce_command_ids != enforce_command_ids:
        raise CodedValueError(
            "conflicting command ID policy for cached sync store",
            code="sync_command_id_policy_conflict",
        )
    return store


def cached_sync_store(
    path: Path,
    *,
    table_prefix: str = "",
    enforce_command_ids: bool = False,
    workspace_ref: WorkspaceRef | Path | None = None,
) -> SyncStore:
    store = _cached_sync_store(
        path,
        table_prefix=table_prefix,
        enforce_command_ids=enforce_command_ids,
        create=True,
        workspace_ref=workspace_ref,
    )
    assert store is not None
    return store


def cached_sync_store_if_exists(
    path: Path,
    *,
    table_prefix: str = "",
    enforce_command_ids: bool = False,
    workspace_ref: WorkspaceRef | Path | None = None,
) -> SyncStore | None:
    """Cached store for ``path``; else open it only if the file exists. Never creates it.

    A cached store wins even when the file has since been removed, so read-only
    callers (the meta polls) see the same store writers use. The existence check
    and the open share ``_STORE_LOCK``. The open uses sqlite ``mode=rw``, so a
    file that another process deletes between the two raises
    ``sqlite3.OperationalError`` (a meta read error) instead of being recreated.
    """
    return _cached_sync_store(
        path,
        table_prefix=table_prefix,
        enforce_command_ids=enforce_command_ids,
        create=False,
        workspace_ref=workspace_ref,
    )


class SyncStore:
    """Per-project sqlite authority store."""

    def __init__(
        self,
        db_path: Path,
        *,
        table_prefix: str = "",
        enforce_command_ids: bool = False,
        create: bool = True,
        workspace_ref: WorkspaceRef | Path | None = None,
    ) -> None:
        self.db_path = db_path
        self.enforce_command_ids = enforce_command_ids
        self._p = _validate_table_prefix(table_prefix)
        self._sql = _sql_bundle(self._p)
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._client_generation: dict[str, int] = {}
        with open_store_operation(db_path, workspace_ref) as admitted:
            self._workspace_ref = admitted
            if create:
                db_path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = connect_session_db(db_path, create=create, schema=_schema(self._p))
        self._connection_finalizer = sqlite_connection_finalizer(self, self._conn, lock=self._lock)
        register_workspace_store(self, self._workspace_ref)

    def claim_client(self, client_id: str) -> int:
        with store_access(self._workspace_ref, self._lock):
            gen = self._client_generation.get(client_id, 0) + 1
            self._client_generation[client_id] = gen
            return gen

    def close(self) -> None:
        with self._lock:
            close_sqlite_connection(self._conn, self._connection_finalizer)

    def _get_snapshot_unlocked(self) -> dict[str, Any] | None:
        row = self._conn.execute(self._sql["get_snapshot"]).fetchone()
        if row is None:
            return None
        data = json.loads(row["data"])
        data["server_seq"] = int(row["server_seq"])
        data["updated_at_ns"] = int(row["updated_at_ns"])
        return data

    def get_snapshot(self) -> dict[str, Any] | None:
        with store_access(self._workspace_ref, self._lock):
            return self._get_snapshot_unlocked()

    def _put_snapshot_unlocked(self, server_seq: int, data: dict[str, Any]) -> None:
        payload = json.dumps(data, separators=(",", ":"))
        now = time.time_ns()
        self._conn.execute(self._sql["put_snapshot"], (server_seq, payload, now))

    def put_snapshot(self, server_seq: int, data: dict[str, Any]) -> None:
        with store_access(self._workspace_ref, self._lock):
            self._put_snapshot_unlocked(server_seq, data)

    @contextmanager
    def write_transaction(self) -> Iterator[None]:
        """Hold this store's lock and one ``BEGIN IMMEDIATE``: one writer across every connection.

        Re-entrant through a depth count this store owns (not ``in_transaction``): store
        writes inside (``append_and_apply``, ``mutate_snapshot``, ``reset``) and nested calls
        join the outer transaction. A failed body or ``COMMIT`` rolls back
        (``immediate_transaction``), so the cached connection never stays inside an open
        transaction.

        Lock order: take a project lock (``ProjectWorkspace.transaction()`` /
        ``project_commit_lock``) before this, never inside it.
        """
        with store_access(self._workspace_ref, self._lock):
            if self._tx_depth:
                self._tx_depth += 1
                try:
                    yield
                finally:
                    self._tx_depth -= 1
                return
            with immediate_transaction(self._conn):
                self._tx_depth = 1
                try:
                    yield
                finally:
                    self._tx_depth = 0

    def reset(
        self,
        empty_snap: dict[str, Any],
        *,
        guard: Callable[[dict[str, Any] | None], None] | None = None,
    ) -> None:
        """Drop the command log and clients, then write *empty_snap*."""
        with self.write_transaction():
            if guard is not None:
                guard(self._get_snapshot_unlocked())
            self._conn.execute(self._sql["delete_all_commands"])
            self._conn.execute(self._sql["delete_all_clients"])
            self._client_generation.clear()
            self._put_snapshot_unlocked(0, empty_snap)

    def mutate_snapshot(
        self,
        mutator: Callable[[dict[str, Any]], dict[str, Any] | None],
    ) -> dict[str, Any] | None:
        """Apply *mutator* to the snapshot under the store lock.

        Return ``None`` from *mutator* to skip the write.
        """
        with self.write_transaction():
            snap = self._get_snapshot_unlocked()
            if snap is None:
                return None
            seq = int(snap.get("server_seq") or 0)
            body = {
                key: value
                for key, value in snap.items()
                if key not in ("server_seq", "updated_at_ns")
            }
            updated = mutator(body)
            if updated is None:
                return snap
            updated.pop("server_seq", None)
            updated.pop("updated_at_ns", None)
            self._put_snapshot_unlocked(seq, updated)
            out = dict(updated)
            out["server_seq"] = seq
            return out

    def _find_by_client_seq_unlocked(
        self, client_id: str, client_seq: int
    ) -> dict[str, Any] | None:
        row = self._conn.execute(
            self._sql["find_client_seq"],
            (client_id, client_seq),
        ).fetchone()
        return self._row_to_cmd(row) if row else None

    def find_by_client_seq(self, client_id: str, client_seq: int) -> dict[str, Any] | None:
        with store_access(self._workspace_ref, self._lock):
            return self._find_by_client_seq_unlocked(client_id, client_seq)

    def find_by_command_id(self, command_id: str) -> dict[str, Any] | None:
        with store_access(self._workspace_ref, self._lock):
            return self._find_by_command_id_unlocked(command_id)

    def _find_by_command_id_unlocked(self, command_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(self._sql["find_command_id"], (command_id,)).fetchone()
        return self._row_to_cmd(row) if row else None

    @staticmethod
    def require_same_command_id(existing: dict[str, Any], command_id: str) -> None:
        if existing["command_id"] != command_id:
            raise ClientSequenceConflictError(
                "client_id and client_seq already belong to a different command_id"
            )

    def append_command(
        self,
        *,
        command_id: str,
        client_id: str,
        client_seq: int | None,
        role: str,
        type: str,
        payload: dict[str, Any],
        causation_id: str | None,
    ) -> dict[str, Any]:
        """Insert command; returns full row including server_seq.

        Idempotent on (client_id, client_seq). When enforce_command_ids is set,
        a retry must also have the same command_id.
        """
        with store_access(self._workspace_ref, self._lock):
            return self._append_command_unlocked(
                command_id=command_id,
                client_id=client_id,
                client_seq=client_seq,
                role=role,
                type=type,
                payload=payload,
                causation_id=causation_id,
            )

    def _append_command_unlocked(
        self,
        *,
        command_id: str,
        client_id: str,
        client_seq: int | None,
        role: str,
        type: str,
        payload: dict[str, Any],
        causation_id: str | None,
    ) -> dict[str, Any]:
        existing = (
            self._find_by_client_seq_unlocked(client_id, client_seq)
            if client_seq is not None
            else self._find_by_command_id_unlocked(command_id)
        )
        if existing is not None:
            if self.enforce_command_ids:
                self.require_same_command_id(existing, command_id)
            return existing
        now = time.time_ns()
        try:
            encoded = json.dumps(payload, separators=(",", ":"))
            if client_seq is None:
                cur = self._conn.execute(
                    self._sql["insert_generated_command"],
                    (command_id, client_id, client_id, role, type, encoded, causation_id, now),
                )
            else:
                cur = self._conn.execute(
                    self._sql["insert_command"],
                    (command_id, client_id, client_seq, role, type, encoded, causation_id, now),
                )
            if cur.lastrowid is None:
                raise RuntimeError("sqlite insert returned no lastrowid")
            server_seq = int(cur.lastrowid)
        except sqlite3.IntegrityError:  # pragma: no cover - rare multi-writer race
            again = (
                self._find_by_client_seq_unlocked(client_id, client_seq)
                if client_seq is not None
                else self._find_by_command_id_unlocked(command_id)
            )
            if again is None:
                raise RuntimeError("failed to append or load command") from None
            if self.enforce_command_ids:
                self.require_same_command_id(again, command_id)
            return again
        if client_seq is None:
            generated = self._find_by_command_id_unlocked(command_id)
            if generated is None:
                raise RuntimeError("generated command missing after append")
            client_seq = int(generated["client_seq"])
        return {
            "server_seq": server_seq,
            "command_id": command_id,
            "client_id": client_id,
            "client_seq": client_seq,
            "role": role,
            "type": type,
            "payload": payload,
            "causation_id": causation_id,
            "ts_ns": now,
        }

    def append_and_apply(
        self,
        *,
        command_id: str,
        client_id: str,
        client_seq: int | None,
        role: str,
        type: str,
        payload: dict[str, Any],
        causation_id: str | None,
        apply_fn,
        empty_snap_fn,
        side_effect_fn: Callable[[sqlite3.Connection, dict[str, Any]], None] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any], bool]:
        """Append (or load the idempotent row), materialize the snapshot and run ``side_effect_fn``
        in one write transaction.

        Serializes every connection to the database file (other processes included); an
        exception rolls back the command row too, so a retry applies it.
        ``apply_fn``, ``side_effect_fn`` (and ``reset``'s ``guard`` / ``mutate_snapshot``'s
        mutator) run inside this write transaction: they must not take a project lock.
        ``apply_fn`` and ``side_effect_fn`` must write only through the connection
        ``side_effect_fn`` receives, never through another connection to this file. That
        write would wait on this writer until the busy timeout and fail with
        ``database is locked``.
        Returns ``(row, snapshot, idempotent)``.
        """
        with self.write_transaction():
            existing = (
                self._find_by_client_seq_unlocked(client_id, client_seq)
                if client_seq is not None
                else self._find_by_command_id_unlocked(command_id)
            )
            if existing is not None:
                if self.enforce_command_ids:
                    self.require_same_command_id(existing, command_id)
                snap = self._get_snapshot_unlocked() or empty_snap_fn()
                return existing, snap, True
            row = self._append_command_unlocked(
                command_id=command_id,
                client_id=client_id,
                client_seq=client_seq,
                role=role,
                type=type,
                payload=payload,
                causation_id=causation_id,
            )
            snap = self._get_snapshot_unlocked() or empty_snap_fn()
            snap = apply_fn(snap, row)
            if side_effect_fn is not None:
                # Same connection and transaction, so the side effect commits or rolls back
                # with the command.
                side_effect_fn(self._conn, row)
            self._put_snapshot_unlocked(int(row["server_seq"]), snap)
            return row, snap, False

    def commands_after(self, server_seq: int) -> list[dict[str, Any]]:
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(self._sql["commands_after"], (server_seq,)).fetchall()
        return [self._row_to_cmd(r) for r in rows]

    def command_at(self, server_seq: int) -> dict[str, Any] | None:
        """The journal row at ``server_seq`` (the PK), or ``None``."""
        with store_access(self._workspace_ref, self._lock):
            row = self._conn.execute(self._sql["command_at"], (server_seq,)).fetchone()
        return self._row_to_cmd(row) if row is not None else None

    def touch_client(
        self,
        client_id: str,
        *,
        role: str,
        label: str | None = None,
        acked_server_seq: int | None = None,
        playhead_sec: float | None = None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        now = time.time_ns()
        prune_cutoff = now - 600_000_000_000
        with store_access(self._workspace_ref, self._lock):
            self._conn.execute(self._sql["prune_clients"], (prune_cutoff,))
            row = self._conn.execute(self._sql["select_client"], (client_id,)).fetchone()
            prev_ack = int(row["acked_server_seq"]) if row else 0
            ack = prev_ack if acked_server_seq is None else int(acked_server_seq)
            existing_meta: dict[str, Any] = {}
            if row and row["meta"]:
                try:
                    parsed = json.loads(row["meta"])
                except (TypeError, json.JSONDecodeError):
                    parsed = None
                if isinstance(parsed, dict):
                    existing_meta = parsed
            merged = self._merge_client_meta(client_id, existing_meta, meta, now=now)
            self._conn.execute(
                self._sql["upsert_client"],
                (
                    client_id,
                    role,
                    label,
                    ack,
                    now,
                    playhead_sec,
                    json.dumps(merged, separators=(",", ":")),
                ),
            )

    def _merge_client_meta(
        self,
        client_id: str,
        existing: dict[str, Any],
        incoming: dict[str, Any] | None,
        *,
        now: int,
    ) -> dict[str, Any]:
        merged = dict(existing)
        if incoming is not None:
            patch = dict(incoming)
            patch.pop("color_index", None)
            for key, value in patch.items():
                if value is None:
                    merged.pop(key, None)
                else:
                    merged[key] = value
        if "color_index" not in existing:
            merged["color_index"] = presence_color_index(client_id)
        else:
            merged["color_index"] = existing["color_index"]
        if incoming is not None and incoming.get("transport") is not None:
            transport = merged.get("transport")
            if isinstance(transport, dict):
                merged["transport"] = {**transport, "stamped_ns": now}
        following = merged.get("following")
        if following and (following == client_id or following not in self._live_ids_unlocked(now)):
            merged.pop("following", None)
        return merged

    def _live_ids_unlocked(self, now: int, *, max_age_ns: int = 30_000_000_000) -> set[str]:
        cutoff = now - max_age_ns
        rows = self._conn.execute(self._sql["live_client_ids"], (cutoff,)).fetchall()
        return {str(r["client_id"]) for r in rows}

    def remove_client(self, client_id: str, *, generation: int | None = None) -> bool:
        """Return whether cleanup ran on the live store for this client."""
        with store_access(self._workspace_ref, self._lock):
            # A move can close the old store before its host socket disconnects.
            if not self._connection_finalizer.alive:
                return False
            if generation is not None and self._client_generation.get(client_id) != generation:
                return False
            self._conn.execute(self._sql["delete_client"], (client_id,))
            self._client_generation.pop(client_id, None)
            return True

    def list_clients(self, *, max_age_ns: int = 30_000_000_000) -> list[dict[str, Any]]:
        cutoff = time.time_ns() - max_age_ns
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(self._sql["list_clients"], (cutoff,)).fetchall()
        parsed: list[dict[str, Any]] = []
        for r in rows:
            meta = json.loads(r["meta"]) if r["meta"] else None
            if meta is not None and not isinstance(meta, dict):
                meta = None
            parsed.append(
                {
                    "client_id": r["client_id"],
                    "role": r["role"],
                    "label": r["label"],
                    "acked_server_seq": int(r["acked_server_seq"]),
                    "last_seen_ns": int(r["last_seen_ns"]),
                    "playhead_sec": r["playhead_sec"],
                    "meta": meta,
                }
            )
        follower_counts: dict[str, int] = {}
        for row in parsed:
            target = (row["meta"] or {}).get("following") if row["meta"] else None
            if target:
                follower_counts[str(target)] = follower_counts.get(str(target), 0) + 1
        for row in parsed:
            row["followers"] = follower_counts.get(row["client_id"], 0)
        return parsed

    @staticmethod
    def _row_to_cmd(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "server_seq": int(row["server_seq"]),
            "command_id": row["command_id"],
            "client_id": row["client_id"],
            "client_seq": int(row["client_seq"]),
            "role": row["role"],
            "type": row["type"],
            "payload": json.loads(row["payload"]),
            "causation_id": row["causation_id"],
            "ts_ns": int(row["ts_ns"]),
        }


def cross_process_command(store: SyncStore, seqs: Iterable[int]) -> dict[str, Any] | None:
    """The journal row a collapsed cross-process ``Applied`` reports for ``seqs`` (#695).

    Returns the newest agent-authored row, else the newest row (``seqs`` ascending), or
    ``None`` when no row exists. An agent row wins so the client's authority check
    (``session/dedupe.ts``) does not skip it as viewer transport.
    """
    rows = [row for seq in seqs if (row := store.command_at(seq)) is not None]
    if not rows:
        return None
    agent_rows = [row for row in rows if row.get("role") == "agent"]
    return (agent_rows or rows)[-1]
