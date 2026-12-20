"""SQLite schema, SQL bundle, audit stamp types, and on-open migration for SyncStore."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from typing import Literal

from typing_extensions import TypedDict

from podcast_mcp.util.coded_error import CodedValueError

_TABLE_PREFIX_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

AuditOutcome = Literal["applied", "unchanged", "held"]

AUDIT_COLUMNS: tuple[str, ...] = (
    "actor_kind",
    "actor_author",
    "outcome",
    "file_before",
    "file_after",
)

_PRAGMA_TABLE_INFO_SQL = "PRAGMA table_info(__COMMANDS__)"
_AUDIT_COLUMN_ALTERS: tuple[tuple[str, str], ...] = (
    ("actor_kind", "ALTER TABLE __COMMANDS__ ADD COLUMN actor_kind TEXT"),
    ("actor_author", "ALTER TABLE __COMMANDS__ ADD COLUMN actor_author TEXT"),
    ("outcome", "ALTER TABLE __COMMANDS__ ADD COLUMN outcome TEXT"),
    ("file_before", "ALTER TABLE __COMMANDS__ ADD COLUMN file_before TEXT"),
    ("file_after", "ALTER TABLE __COMMANDS__ ADD COLUMN file_after TEXT"),
)
_CLIENT_COLUMN_ALTERS: tuple[tuple[str, str], ...] = (
    ("access", "ALTER TABLE __CLIENTS__ ADD COLUMN access TEXT"),
    ("seat_base", "ALTER TABLE __CLIENTS__ ADD COLUMN seat_base TEXT"),
    ("seat", "ALTER TABLE __CLIENTS__ ADD COLUMN seat INTEGER"),
)
_RELEASED_SEATS_SQL = (
    "CREATE TABLE IF NOT EXISTS __RELEASED__ (client_id TEXT PRIMARY KEY, "
    "seat_base TEXT NOT NULL, seat INTEGER NOT NULL, released_ns INTEGER NOT NULL)"
)
_COMMAND_SELECT_COLS = (
    "server_seq, command_id, client_id, client_seq, role, type, payload, causation_id, ts_ns, "
    "actor_kind, actor_author, outcome, file_before, file_after"
)
_UPDATE_COMMAND_AUDIT_SQL = (
    "UPDATE __COMMANDS__ SET actor_kind = ?, actor_author = ?, outcome = ?, "
    "file_before = ?, file_after = ? WHERE server_seq = ?"
)


class CommandAuditWire(TypedDict):
    """JSON-serializable representation of a persisted ``CommandAudit`` stamp."""

    actor_kind: str | None
    actor_author: str | None
    outcome: AuditOutcome | None
    file_before: dict[str, int] | None
    file_after: dict[str, int] | None


@dataclass(frozen=True)
class CommandAudit:
    """Audit stamp persisted alongside a document command row."""

    actor_kind: str | None = None
    actor_author: str | None = None
    outcome: AuditOutcome | None = None
    file_before: dict[str, int] | None = None
    file_after: dict[str, int] | None = None

    def to_wire(self) -> CommandAuditWire:
        return {
            "actor_kind": self.actor_kind,
            "actor_author": self.actor_author,
            "outcome": self.outcome,
            "file_before": dict(self.file_before) if self.file_before is not None else None,
            "file_after": dict(self.file_after) if self.file_after is not None else None,
        }


@dataclass(frozen=True)
class SqlBundle:
    """Pre-bound SQL statements for one validated ``SyncStore`` table prefix."""

    get_snapshot: str
    put_snapshot: str
    find_client_seq: str
    find_command_id: str
    insert_command: str
    insert_generated_command: str
    commands_after: str
    command_at: str
    last_of_type: str
    update_command_audit: str
    select_command_audit: str
    prune_clients: str
    select_client: str
    upsert_client: str
    live_client_ids: str
    delete_client: str
    delete_all_commands: str
    delete_all_clients: str
    list_clients: str
    own_seat: str
    live_seats: str
    reserved_seats: str
    select_released: str
    release_client: str
    release_stale: str
    prune_released: str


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
  actor_kind TEXT,
  actor_author TEXT,
  outcome TEXT,
  file_before TEXT,
  file_after TEXT,
  UNIQUE (client_id, client_seq)
);

CREATE INDEX IF NOT EXISTS {p}commands_type ON {p}commands (type, server_seq);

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
  meta TEXT,
  access TEXT,
  seat_base TEXT,
  seat INTEGER
);

CREATE TABLE IF NOT EXISTS {p}released_seats (
  client_id TEXT PRIMARY KEY,
  seat_base TEXT NOT NULL,
  seat INTEGER NOT NULL,
  released_ns INTEGER NOT NULL
);
"""


def _table(prefix: str, name: str) -> str:
    ident = prefix + name
    if ident != name and not _TABLE_PREFIX_RE.fullmatch(ident):
        raise CodedValueError(f"invalid table name: {ident!r}", code="sync_table_name_invalid")
    return ident


def _sql_bundle(prefix: str) -> SqlBundle:
    """Bind validated table names once so execute() never interpolates identifiers."""
    commands = _table(prefix, "commands")
    snapshot = _table(prefix, "snapshot")
    clients = _table(prefix, "clients")
    released = _table(prefix, "released_seats")

    def bind(sql: str) -> str:
        return (
            sql.replace("__COLS__", _COMMAND_SELECT_COLS)
            .replace("__COMMANDS__", commands)
            .replace("__SNAPSHOT__", snapshot)
            .replace("__CLIENTS__", clients)
            .replace("__RELEASED__", released)
        )

    return SqlBundle(
        get_snapshot=bind("SELECT server_seq, data, updated_at_ns FROM __SNAPSHOT__ WHERE id = 1"),
        put_snapshot=bind(
            "INSERT INTO __SNAPSHOT__ (id, server_seq, data, updated_at_ns) "
            "VALUES (1, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
            "server_seq = excluded.server_seq, data = excluded.data, "
            "updated_at_ns = excluded.updated_at_ns"
        ),
        find_client_seq=bind(
            "SELECT __COLS__ FROM __COMMANDS__ WHERE client_id = ? AND client_seq = ?"
        ),
        find_command_id=bind("SELECT __COLS__ FROM __COMMANDS__ WHERE command_id = ?"),
        insert_command=bind(
            "INSERT INTO __COMMANDS__ (command_id, client_id, client_seq, role, type, "
            "payload, causation_id, ts_ns) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
        ),
        insert_generated_command=bind(
            "INSERT INTO __COMMANDS__ (command_id, client_id, client_seq, role, type, "
            "payload, causation_id, ts_ns) VALUES (?, ?, "
            "(SELECT COALESCE(MIN(client_seq), 0) - 1 FROM __COMMANDS__ "
            "WHERE client_id = ? AND client_seq < 0), "
            "?, ?, ?, ?, ?)"
        ),
        commands_after=bind(
            "SELECT __COLS__ FROM __COMMANDS__ WHERE server_seq > ? ORDER BY server_seq ASC"
        ),
        command_at=bind("SELECT __COLS__ FROM __COMMANDS__ WHERE server_seq = ?"),
        last_of_type=bind(
            "SELECT __COLS__ FROM __COMMANDS__ WHERE type = ? AND COALESCE(outcome, '') != 'unchanged' "
            "ORDER BY server_seq DESC LIMIT 1"
        ),
        update_command_audit=bind(_UPDATE_COMMAND_AUDIT_SQL),
        select_command_audit=bind(
            "SELECT actor_kind, actor_author, outcome, file_before, file_after "
            "FROM __COMMANDS__ WHERE server_seq = ?"
        ),
        prune_clients=bind("DELETE FROM __CLIENTS__ WHERE last_seen_ns < ?"),
        select_client=bind(
            "SELECT acked_server_seq, meta, label FROM __CLIENTS__ WHERE client_id = ?"
        ),
        upsert_client=bind(
            "INSERT INTO __CLIENTS__ (client_id, role, label, acked_server_seq, "
            "last_seen_ns, playhead_sec, meta, access, seat_base, seat) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(client_id) DO UPDATE SET role = excluded.role, "
            "label = COALESCE(excluded.label, __CLIENTS__.label), "
            "acked_server_seq = CASE WHEN excluded.acked_server_seq > "
            "__CLIENTS__.acked_server_seq THEN excluded.acked_server_seq ELSE "
            "__CLIENTS__.acked_server_seq END, last_seen_ns = excluded.last_seen_ns, "
            "playhead_sec = COALESCE(excluded.playhead_sec, __CLIENTS__.playhead_sec), "
            "meta = excluded.meta, "
            "access = CASE WHEN ? AND excluded.access IS NOT NULL THEN excluded.access "
            "ELSE COALESCE(__CLIENTS__.access, excluded.access) END, "
            "seat_base = excluded.seat_base, seat = excluded.seat"
        ),
        live_client_ids=bind("SELECT client_id FROM __CLIENTS__ WHERE last_seen_ns >= ?"),
        delete_client=bind("DELETE FROM __CLIENTS__ WHERE client_id = ?"),
        delete_all_commands=bind("DELETE FROM __COMMANDS__"),
        delete_all_clients=bind("DELETE FROM __CLIENTS__"),
        list_clients=bind(
            "SELECT client_id, role, label, acked_server_seq, last_seen_ns, "
            "playhead_sec, meta, access, seat_base, seat FROM __CLIENTS__ "
            "WHERE last_seen_ns >= ? ORDER BY client_id"
        ),
        own_seat=bind("SELECT seat_base, seat FROM __CLIENTS__ WHERE client_id = ?"),
        live_seats=bind(
            "SELECT seat FROM __CLIENTS__ WHERE seat_base = ? AND seat IS NOT NULL "
            "AND last_seen_ns >= ? AND client_id != ?"
        ),
        reserved_seats=bind(
            "SELECT seat FROM __RELEASED__ WHERE seat_base = ? AND released_ns >= ? "
            "AND client_id != ?"
        ),
        select_released=bind(
            "SELECT seat_base, seat, released_ns FROM __RELEASED__ WHERE client_id = ?"
        ),
        release_client=bind(
            "INSERT OR REPLACE INTO __RELEASED__ (client_id, seat_base, seat, released_ns) "
            "SELECT client_id, seat_base, seat, ? FROM __CLIENTS__ "
            "WHERE client_id = ? AND seat_base IS NOT NULL AND seat IS NOT NULL"
        ),
        release_stale=bind(
            "INSERT OR REPLACE INTO __RELEASED__ (client_id, seat_base, seat, released_ns) "
            "SELECT client_id, seat_base, seat, last_seen_ns FROM __CLIENTS__ "
            "WHERE last_seen_ns < ? AND seat_base IS NOT NULL AND seat IS NOT NULL"
        ),
        prune_released=bind("DELETE FROM __RELEASED__ WHERE released_ns < ?"),
    )


def ensure_commands_audit_columns(conn: sqlite3.Connection, prefix: str) -> None:
    """Add any missing nullable audit columns to ``{prefix}commands`` on existing databases."""
    commands = _table(prefix, "commands")
    rows = conn.execute(_PRAGMA_TABLE_INFO_SQL.replace("__COMMANDS__", commands)).fetchall()
    if not rows:
        return
    existing = {str(r[1]) for r in rows}
    for col, alter_tpl in _AUDIT_COLUMN_ALTERS:
        if col in existing:
            continue
        try:
            conn.execute(alter_tpl.replace("__COMMANDS__", commands))
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise


def ensure_clients_access_columns(conn: sqlite3.Connection, prefix: str) -> None:
    clients = _table(prefix, "clients")
    rows = conn.execute(f"PRAGMA table_info({clients})").fetchall()
    if not rows:
        return
    released = _table(prefix, "released_seats")
    conn.execute(_RELEASED_SEATS_SQL.replace("__RELEASED__", released))
    existing = {str(r[1]) for r in rows}
    for col, alter_tpl in _CLIENT_COLUMN_ALTERS:
        if col in existing:
            continue
        try:
            conn.execute(alter_tpl.replace("__CLIENTS__", clients))
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise


def ensure_session_columns(conn: sqlite3.Connection, prefix: str) -> None:
    ensure_commands_audit_columns(conn, prefix)
    ensure_clients_access_columns(conn, prefix)


def _encode_file_wire(revision: dict[str, int] | None) -> str | None:
    if revision is None:
        return None
    return json.dumps(
        {"mtime_ns": int(revision["mtime_ns"]), "size": int(revision["size"])},
        separators=(",", ":"),
    )


def _decode_file_pair(raw: object) -> tuple[int, int] | None:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(parsed, dict):
        return None
    mtime_ns = parsed.get("mtime_ns")
    size = parsed.get("size")
    if (
        not isinstance(mtime_ns, int)
        or isinstance(mtime_ns, bool)
        or not isinstance(size, int)
        or isinstance(size, bool)
    ):
        return None
    return mtime_ns, size


def write_command_audit(
    conn: sqlite3.Connection,
    prefix: str,
    server_seq: int,
    audit: CommandAudit,
) -> None:
    """Stamp audit fields onto an existing ``{prefix}commands`` row inside *conn*'s transaction."""
    commands = _table(prefix, "commands")
    conn.execute(
        _UPDATE_COMMAND_AUDIT_SQL.replace("__COMMANDS__", commands),
        (
            audit.actor_kind,
            audit.actor_author,
            audit.outcome,
            _encode_file_wire(audit.file_before),
            _encode_file_wire(audit.file_after),
            server_seq,
        ),
    )


def audit_from_row(row: sqlite3.Row) -> CommandAudit | None:
    """Parse a ``CommandAudit`` from a SQLite row, or ``None`` when all audit fields are NULL."""
    actor_kind = row["actor_kind"] if isinstance(row["actor_kind"], str) else None
    actor_author = row["actor_author"] if isinstance(row["actor_author"], str) else None
    raw_outcome = row["outcome"]
    outcome: AuditOutcome | None = (
        raw_outcome if raw_outcome in ("applied", "unchanged", "held") else None
    )
    before_pair = _decode_file_pair(row["file_before"])
    after_pair = _decode_file_pair(row["file_after"])
    file_before = (
        {"mtime_ns": before_pair[0], "size": before_pair[1]} if before_pair is not None else None
    )
    file_after = (
        {"mtime_ns": after_pair[0], "size": after_pair[1]} if after_pair is not None else None
    )
    if (
        actor_kind is None
        and actor_author is None
        and outcome is None
        and file_before is None
        and file_after is None
    ):
        return None
    return CommandAudit(
        actor_kind=actor_kind,
        actor_author=actor_author,
        outcome=outcome,
        file_before=file_before,
        file_after=file_after,
    )
