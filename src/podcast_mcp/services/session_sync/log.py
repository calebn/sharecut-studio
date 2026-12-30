"""Sqlite append-only command log + materialized snapshot."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from podcast_mcp.services.session_sync.access import client_row, encode_access
from podcast_mcp.services.session_sync.commands import presence_color_index
from podcast_mcp.services.session_sync.results import JournalCommandRow
from podcast_mcp.services.session_sync.schema import (
    CommandAudit,
    _schema,
    _sql_bundle,
    _validate_table_prefix,
    audit_from_row,
    ensure_session_columns,
)
from podcast_mcp.services.session_sync.seats import RECLAIM_NS, assign_seat, seat_base
from podcast_mcp.services.session_sync.sqlite import connect_session_db
from podcast_mcp.services.session_sync.store_cache import (
    cached_store,
    open_store_operation,
    register_workspace_store,
    store_access,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.sqlite_open import close_sqlite_connection, sqlite_connection_finalizer
from podcast_mcp.util.sqlite_tx import immediate_transaction
from podcast_mcp.util.workspace_admission import WorkspaceRef


class ClientSequenceConflictError(ValueError):
    """An explicit sequence names a different persisted command."""


def sync_store_cache_key(path: Path, table_prefix: str = "") -> str:
    return f"{path.resolve()}|{table_prefix}"


def _cached_sync_store(
    path: Path,
    *,
    table_prefix: str,
    enforce_command_ids: bool,
    create: bool,
    workspace_ref: WorkspaceRef | Path | None,
    verify: bool,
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
            verify=verify,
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
    verify: bool = False,
) -> SyncStore:
    """Cached store for ``path``. ``verify`` reads the whole file on its first open, and raises
    ``sqlite3.DatabaseError`` where it is damaged inside."""
    store = _cached_sync_store(
        path,
        table_prefix=table_prefix,
        enforce_command_ids=enforce_command_ids,
        create=True,
        workspace_ref=workspace_ref,
        verify=verify,
    )
    assert store is not None
    return store


def cached_sync_store_if_exists(
    path: Path,
    *,
    table_prefix: str = "",
    enforce_command_ids: bool = False,
    workspace_ref: WorkspaceRef | Path | None = None,
    verify: bool = False,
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
        verify=verify,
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
        verify: bool = False,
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
            self._conn = connect_session_db(
                db_path,
                create=create,
                schema=_schema(self._p),
                migrate=lambda conn: self._migrate(conn, verify),
            )
        self._connection_finalizer = sqlite_connection_finalizer(self, self._conn, lock=self._lock)
        register_workspace_store(self, self._workspace_ref)

    def _migrate(self, conn: sqlite3.Connection, verify: bool) -> None:
        if verify:
            found = conn.execute("PRAGMA quick_check(1)").fetchone()[0]
            if found != "ok":
                raise sqlite3.DatabaseError(found)
        ensure_session_columns(conn, self._p)

    @property
    def table_prefix(self) -> str:
        """Validated SQLite table prefix for this store (empty string for unprefixed tables)."""
        return self._p

    def claim_client(self, client_id: str) -> int:
        with store_access(self._workspace_ref, self._lock):
            gen = self._client_generation.get(client_id, 0) + 1
            self._client_generation[client_id] = gen
            return gen

    def close(self) -> None:
        with self._lock:
            close_sqlite_connection(self._conn, self._connection_finalizer)

    def _get_snapshot_unlocked(self) -> Mapping[str, Any] | None:
        row = self._conn.execute(self._sql.get_snapshot).fetchone()
        if row is None:
            return None
        data = json.loads(row["data"])
        data["server_seq"] = int(row["server_seq"])
        data["updated_at_ns"] = int(row["updated_at_ns"])
        return data

    def get_snapshot(self) -> Mapping[str, Any] | None:
        with store_access(self._workspace_ref, self._lock):
            return self._get_snapshot_unlocked()

    def _put_snapshot_unlocked(self, server_seq: int, data: Mapping[str, Any]) -> None:
        payload = json.dumps(data, separators=(",", ":"))
        now = time.time_ns()
        self._conn.execute(self._sql.put_snapshot, (server_seq, payload, now))

    def put_snapshot(self, server_seq: int, data: Mapping[str, Any]) -> None:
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

    def start_after(self, server_seq: int, snap: Mapping[str, Any]) -> None:
        """Number the rows of a new log from ``server_seq + 1``, so no client takes one for old."""
        table = f"{self._p}commands"
        with self.write_transaction():
            self._conn.execute("DELETE FROM sqlite_sequence WHERE name = ?", (table,))
            self._conn.execute(
                "INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, server_seq)
            )
            self._put_snapshot_unlocked(server_seq, snap)

    def reset(
        self,
        empty_snap: Mapping[str, Any],
        *,
        guard: Callable[[Any], None] | None = None,
    ) -> None:
        """Drop the command log and clients, then write *empty_snap*."""
        with self.write_transaction():
            if guard is not None:
                guard(self._get_snapshot_unlocked())
            self._conn.execute(self._sql.delete_all_commands)
            self._conn.execute(self._sql.delete_all_clients)
            self._client_generation.clear()
            self._put_snapshot_unlocked(0, empty_snap)

    def mutate_snapshot(
        self,
        mutator: Callable[[dict[str, Any]], Mapping[str, Any] | None],
    ) -> Mapping[str, Any] | None:
        """Apply *mutator* to the snapshot under the store lock; ``None`` skips the write."""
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
            copied = dict(updated)
            copied.pop("server_seq", None)
            copied.pop("updated_at_ns", None)
            self._put_snapshot_unlocked(seq, copied)
            copied["server_seq"] = seq
            return copied

    def _find_by_client_seq_unlocked(
        self, client_id: str, client_seq: int
    ) -> JournalCommandRow | None:
        row = self._conn.execute(
            self._sql.find_client_seq,
            (client_id, client_seq),
        ).fetchone()
        return self._row_to_cmd(row) if row else None

    def find_by_client_seq(self, client_id: str, client_seq: int) -> JournalCommandRow | None:
        with store_access(self._workspace_ref, self._lock):
            return self._find_by_client_seq_unlocked(client_id, client_seq)

    def find_by_command_id(self, command_id: str) -> JournalCommandRow | None:
        with store_access(self._workspace_ref, self._lock):
            return self._find_by_command_id_unlocked(command_id)

    def _find_by_command_id_unlocked(self, command_id: str) -> JournalCommandRow | None:
        row = self._conn.execute(self._sql.find_command_id, (command_id,)).fetchone()
        return self._row_to_cmd(row) if row else None

    @staticmethod
    def require_same_command_id(existing: Mapping[str, Any], command_id: str) -> None:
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
    ) -> JournalCommandRow:
        """Insert a command (idempotent on client_id and client_seq); returns the full row."""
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
    ) -> JournalCommandRow:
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
                    self._sql.insert_generated_command,
                    (command_id, client_id, client_id, role, type, encoded, causation_id, now),
                )
            else:
                cur = self._conn.execute(
                    self._sql.insert_command,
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
        apply_fn: Callable[[Any, Any], Mapping[str, Any]],
        empty_snap_fn: Callable[[], Mapping[str, Any]],
        side_effect_fn: Callable[[sqlite3.Connection, Any], None] | None = None,
    ) -> tuple[JournalCommandRow, Mapping[str, Any], bool]:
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

    def commands_after(self, server_seq: int) -> list[JournalCommandRow]:
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(self._sql.commands_after, (server_seq,)).fetchall()
        return [self._row_to_cmd(r) for r in rows]

    def command_at(self, server_seq: int) -> JournalCommandRow | None:
        """The journal row at ``server_seq`` (the PK), or ``None``."""
        with store_access(self._workspace_ref, self._lock):
            row = self._conn.execute(self._sql.command_at, (server_seq,)).fetchone()
        return self._row_to_cmd(row) if row is not None else None

    def last_command_of_type(self, type: str) -> JournalCommandRow | None:
        """The newest journal row of ``type`` that changed something, or ``None``."""
        with store_access(self._workspace_ref, self._lock):
            row = self._conn.execute(self._sql.last_of_type, (type,)).fetchone()
        return self._row_to_cmd(row) if row is not None else None

    def audit_at(self, server_seq: int) -> CommandAudit | None:
        """The persisted audit stamp at ``server_seq``, or ``None`` when missing or unaudited."""
        with store_access(self._workspace_ref, self._lock):
            row = self._conn.execute(self._sql.select_command_audit, (server_seq,)).fetchone()
        return audit_from_row(row) if row is not None else None

    def touch_client(
        self,
        client_id: str,
        *,
        role: str,
        label: str | None = None,
        acked_server_seq: int | None = None,
        playhead_sec: float | None = None,
        meta: Mapping[str, Any] | None = None,
        access: Mapping[str, Any] | None = None,
        access_explicit: bool = False,
    ) -> None:
        now = time.time_ns()
        prune_cutoff = now - 600_000_000_000
        with self.write_transaction():
            self._conn.execute(self._sql.release_stale, (prune_cutoff,))
            self._conn.execute(self._sql.prune_clients, (prune_cutoff,))
            self._conn.execute(self._sql.prune_released, (now - RECLAIM_NS,))
            row = self._conn.execute(self._sql.select_client, (client_id,)).fetchone()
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
            kept_label = label if label is not None else (row["label"] if row else None)
            base = seat_base(kept_label, merged, client_id)
            seat = assign_seat(self._conn, self._sql, client_id, base, now)
            self._conn.execute(
                self._sql.upsert_client,
                (
                    client_id,
                    role,
                    label,
                    ack,
                    now,
                    playhead_sec,
                    json.dumps(merged, separators=(",", ":")),
                    encode_access(access),
                    base,
                    seat,
                    access_explicit,
                ),
            )

    def _merge_client_meta(
        self,
        client_id: str,
        existing: dict[str, Any],
        incoming: Mapping[str, Any] | None,
        *,
        now: int,
    ) -> Mapping[str, Any]:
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
        rows = self._conn.execute(self._sql.live_client_ids, (cutoff,)).fetchall()
        return {str(r["client_id"]) for r in rows}

    def remove_client(self, client_id: str, *, generation: int | None = None) -> bool:
        """Return whether cleanup ran on the live store for this client."""
        with store_access(self._workspace_ref, self._lock):
            # A move can close the old store before its host socket disconnects.
            if not self._connection_finalizer.alive:
                return False
            if generation is not None and self._client_generation.get(client_id) != generation:
                return False
            with self.write_transaction():
                self._conn.execute(self._sql.release_client, (time.time_ns(), client_id))
                self._conn.execute(self._sql.delete_client, (client_id,))
            self._client_generation.pop(client_id, None)
            return True

    def list_clients(self, *, max_age_ns: int = 30_000_000_000) -> list[dict[str, Any]]:
        cutoff = time.time_ns() - max_age_ns
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(self._sql.list_clients, (cutoff,)).fetchall()
        parsed = [dict(client_row(r)) for r in rows]
        follower_counts: dict[str, int] = {}
        for row in parsed:
            target = (row["meta"] or {}).get("following") if row["meta"] else None
            if target:
                follower_counts[str(target)] = follower_counts.get(str(target), 0) + 1
        for row in parsed:
            row["followers"] = follower_counts.get(row["client_id"], 0)
        return parsed

    @staticmethod
    def _row_to_cmd(row: sqlite3.Row) -> JournalCommandRow:
        cmd: JournalCommandRow = {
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
        audit = audit_from_row(row)
        if audit is not None:
            cmd["audit"] = audit.to_wire()
        return cmd


def cross_process_command(store: SyncStore, seqs: Iterable[int]) -> JournalCommandRow | None:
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
