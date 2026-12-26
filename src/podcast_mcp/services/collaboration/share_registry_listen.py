"""Listen-link tracking (`deliver_listen`) and restorable version repin store (`pending_repins`)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any

from typing_extensions import TypedDict

from podcast_mcp.services.collaboration.share_registry_pause import pause_fields_from_row
from podcast_mcp.services.collaboration.share_results import ShareRegistryRow
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError


class ListenConflictsError(CodedValueError):
    """Another usable Deliver Listen link already exists for this episode (HTTP 409)."""

    code = "listen_conflicts"


class NotListenLinkError(CodedValueError):
    """Target share token is not a tracked Deliver Listen link (HTTP 400)."""

    code = "not_listen_link"


class PendingRepin(TypedDict):
    token: str
    project_workspace: str
    previous_version_id: str
    set_version_id: str
    restorable_until: str
    finalize_lease_until: str | None


class RepinOutcome(TypedDict):
    token: str
    previous_version_id: str
    set_version_id: str
    restorable_until: str | None
    changed: bool


# Separate statements: ``executescript`` would commit the caller's migration transaction.
_REPINS_SCHEMA = (
    """
CREATE TABLE IF NOT EXISTS pending_repins (
  token TEXT PRIMARY KEY,
  project_workspace TEXT NOT NULL,
  previous_version_id TEXT NOT NULL,
  set_version_id TEXT NOT NULL,
  restorable_until TEXT NOT NULL,
  finalize_lease_until TEXT
)
""",
    "CREATE INDEX IF NOT EXISTS pending_repins_workspace ON pending_repins (project_workspace)",
)


def apply_listen_schema(connection: sqlite3.Connection) -> None:
    """Apply additive column migrations (``participant_id``, ``deliver_listen``) and ``pending_repins``."""
    cols = {
        row["name"] for row in connection.execute("PRAGMA table_info(active_shares)").fetchall()
    }
    if "participant_id" not in cols:
        connection.execute("ALTER TABLE active_shares ADD COLUMN participant_id TEXT")
    if "deliver_listen" not in cols:
        connection.execute(
            "ALTER TABLE active_shares ADD COLUMN deliver_listen INTEGER NOT NULL DEFAULT 0"
        )
    for statement in _REPINS_SCHEMA:
        connection.execute(statement)


def require_no_live_listen(
    conn: sqlite3.Connection,
    stored_workspace: str,
    snapshots: list[dict[str, object]],
    *,
    closed_error_factory: Callable[[str], Exception] | None = None,
) -> None:
    """Refuse restoring parked Listen link(s) while another tracked Listen link is live."""
    if not any(bool(snap.get("deliver_listen")) for snap in snapshots):
        return
    live = conn.execute(
        "SELECT 1 FROM active_shares WHERE project_workspace = ? AND deliver_listen != 0 LIMIT 1",
        (stored_workspace,),
    ).fetchone()
    if live is not None:
        make_err = ListenConflictsError if closed_error_factory is None else closed_error_factory
        raise make_err(
            "Another listen link is already live for this episode. Stop sharing it before restoring this one."
        )


def mark_deliver_listen_row(conn: sqlite3.Connection, *, token: str, stored_workspace: str) -> bool:
    """Set ``deliver_listen = 1`` on an active row when repairing from sidecar."""
    cur = conn.execute(
        "UPDATE active_shares SET deliver_listen = 1"
        " WHERE token = ? AND project_workspace = ? AND deliver_listen = 0",
        (token, stored_workspace),
    )
    return int(cur.rowcount or 0) > 0


def repin_active_share(
    conn: sqlite3.Connection,
    *,
    token: str,
    stored_workspace: str,
    new_version_id: str,
    window: timedelta,
    moment: datetime,
    parse_iso_fn: Callable[[str | None], datetime | None],
    iso_fn: Callable[[datetime], str],
    expired_error_factory: Callable[[], Exception],
) -> RepinOutcome:
    """Move a live Listen link to *new_version_id* and park a restorable Undo ticket."""
    row = conn.execute(
        "SELECT token, review_version_id, deliver_listen, expires_at"
        " FROM active_shares WHERE token = ? AND project_workspace = ?",
        (token, stored_workspace),
    ).fetchone()
    if row is None:
        raise CodedKeyError("share not found", code="share_not_found")
    if not row["deliver_listen"]:
        raise NotListenLinkError("Only a Deliver listen link can be updated to a new export.")
    expires = parse_iso_fn(row["expires_at"])
    if expires is not None and expires <= moment:
        raise expired_error_factory()

    old_version_id = str(row["review_version_id"])
    if old_version_id == new_version_id:
        return {
            "token": token,
            "previous_version_id": old_version_id,
            "set_version_id": new_version_id,
            "restorable_until": None,
            "changed": False,
        }

    restorable_until_iso: str | None = None
    if window.total_seconds() > 0:
        until = min([moment + window, *([expires] if expires is not None else [])])
        restorable_until_iso = iso_fn(until)
        conn.execute(
            """
            INSERT INTO pending_repins (
              token, project_workspace, previous_version_id, set_version_id,
              restorable_until, finalize_lease_until
            ) VALUES (?, ?, ?, ?, ?, NULL)
            ON CONFLICT(token) DO UPDATE SET
              project_workspace = excluded.project_workspace,
              previous_version_id = excluded.previous_version_id,
              set_version_id = excluded.set_version_id,
              restorable_until = excluded.restorable_until,
              finalize_lease_until = NULL
            """,
            (token, stored_workspace, old_version_id, new_version_id, restorable_until_iso),
        )
    else:
        conn.execute("DELETE FROM pending_repins WHERE token = ?", (token,))
    conn.execute(
        "UPDATE active_shares SET review_version_id = ? WHERE token = ? AND project_workspace = ?",
        (new_version_id, token, stored_workspace),
    )
    return {
        "token": token,
        "previous_version_id": old_version_id,
        "set_version_id": new_version_id,
        "restorable_until": restorable_until_iso,
        "changed": True,
    }


def undo_repin(
    conn: sqlite3.Connection,
    *,
    token: str,
    stored_workspace: str,
    moment: datetime,
    lease_held_fn: Callable[[sqlite3.Row, datetime], bool],
    window_ended_fn: Callable[[sqlite3.Row, datetime], bool],
    closed_error_factory: Callable[[str], Exception],
    is_reserved_fn: Callable[[str, datetime], bool],
) -> tuple[str, str]:
    """Compare-and-set undo of an open ``pending_repins`` entry; returns ``(restored_vid, set_vid)``."""
    repin = conn.execute(
        "SELECT * FROM pending_repins WHERE token = ? AND project_workspace = ?",
        (token, stored_workspace),
    ).fetchone()
    if repin is None:
        live = conn.execute(
            "SELECT 1 FROM active_shares WHERE token = ? AND project_workspace = ?",
            (token, stored_workspace),
        ).fetchone()
        if live is not None or is_reserved_fn(token, moment):
            raise closed_error_factory("the undo window for updating this link has ended.")
        raise CodedKeyError("share not found", code="share_not_found")
    if lease_held_fn(repin, moment) or window_ended_fn(repin, moment):
        raise closed_error_factory("the undo window for updating this link has ended.")

    prev_vid = str(repin["previous_version_id"])
    set_vid = str(repin["set_version_id"])
    updated = conn.execute(
        "UPDATE active_shares SET review_version_id = ?"
        " WHERE token = ? AND project_workspace = ? AND deliver_listen != 0 AND review_version_id = ?",
        (prev_vid, token, stored_workspace, set_vid),
    )
    if int(updated.rowcount or 0) != 1:
        raise closed_error_factory(
            "this listen link changed after the update, so undo is no longer available."
        )
    deleted = conn.execute(
        "DELETE FROM pending_repins WHERE token = ? AND set_version_id = ? AND finalize_lease_until IS NULL",
        (token, set_vid),
    )
    if int(deleted.rowcount or 0) != 1:
        raise closed_error_factory("the undo window for updating this link has ended.")
    return prev_vid, set_vid


def sweep_due_repins(
    conn: sqlite3.Connection,
    *,
    stored_workspace: str | None,
    moment: datetime,
    lease_held_fn: Callable[[sqlite3.Row, datetime], bool],
    window_ended_fn: Callable[[sqlite3.Row, datetime], bool],
    decode_workspace_fn: Callable[[str], str | None],
) -> int:
    """Drop expired ``pending_repins`` rows for *stored_workspace* (or unresolvable rows globally)."""
    rows = conn.execute(
        "SELECT * FROM pending_repins WHERE (?1 IS NULL OR project_workspace = ?1)",
        (stored_workspace,),
    ).fetchall()
    removed = 0
    for row in rows:
        unresolvable = (
            stored_workspace is None and decode_workspace_fn(row["project_workspace"]) is None
        )
        if not unresolvable and (lease_held_fn(row, moment) or not window_ended_fn(row, moment)):
            continue
        cur = conn.execute("DELETE FROM pending_repins WHERE token = ?", (row["token"],))
        removed += int(cur.rowcount or 0)
    return removed


def insert_active_share_row(
    conn: sqlite3.Connection,
    *,
    token: str,
    stored_workspace: str,
    row: Mapping[str, Any],
    created_at: str,
    last_used_at: str,
    default_kind: str,
) -> None:
    """Shared INSERT into ``active_shares`` used by both ``claim_active`` and ``_reinstate``."""
    role = row.get("role")
    session_id = row.get("session_id")
    participant_id = row.get("participant_id")
    conn.execute(
        "INSERT INTO active_shares (token, id, project_workspace, review_version_id,"
        " created_at, last_used_at, expires_at, capabilities, kind, role,"
        " session_id, participant_id, deliver_listen, paused, paused_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            token,
            None if row.get("id") is None else str(row.get("id")),
            stored_workspace,
            str(row["review_version_id"]),
            created_at,
            last_used_at,
            row.get("expires_at"),
            json.dumps(row.get("capabilities") or []),
            str(row.get("kind") or default_kind),
            None if role is None else str(role),
            None if session_id is None else str(session_id),
            None if participant_id is None else str(participant_id),
            1 if row.get("deliver_listen") else 0,
            1 if row.get("paused") else 0,
            None
            if not row.get("paused") or row.get("paused_at") is None
            else str(row["paused_at"]),
        ),
    )


def row_to_share_dict(row: sqlite3.Row, workspace: str, *, default_kind: str) -> ShareRegistryRow:
    """Convert an ``active_shares`` SQLite row into ``ShareRegistryRow``."""
    caps_raw = row["capabilities"]
    try:
        caps = json.loads(caps_raw)
    except (TypeError, json.JSONDecodeError):
        caps = []
    out: ShareRegistryRow = {
        "token": row["token"],
        "id": row["id"],
        "project_workspace": workspace,
        "review_version_id": row["review_version_id"],
        "created_at": row["created_at"],
        "last_used_at": row["last_used_at"],
        "expires_at": row["expires_at"],
        "capabilities": caps if isinstance(caps, list) else [],
        "kind": row["kind"] or default_kind,
        "role": row["role"],
        "session_id": row["session_id"],
        "revoked": False,
    }
    participant_id = row["participant_id"]
    if participant_id is not None:
        out["participant_id"] = participant_id
    if row["deliver_listen"]:
        out["deliver_listen"] = True
    paused_fields = pause_fields_from_row(row)
    if paused_fields:
        out["paused"] = bool(paused_fields.get("paused"))
        if paused_fields.get("paused_at") is not None:
            out["paused_at"] = str(paused_fields["paused_at"])
    return out


def rebase_workspace_rows(conn: sqlite3.Connection, old_stored: str, new_stored: str) -> int:
    """Update ``project_workspace`` across all share tables inside an open transaction."""
    statements = (
        "UPDATE active_shares SET project_workspace = ? WHERE project_workspace = ?",
        "UPDATE cooldown_shares SET project_workspace = ? WHERE project_workspace = ?",
        "UPDATE pending_revokes SET project_workspace = ? WHERE project_workspace = ?",
        "UPDATE pending_repins SET project_workspace = ? WHERE project_workspace = ?",
    )
    return sum(int(conn.execute(sql, (new_stored, old_stored)).rowcount or 0) for sql in statements)


def upsert_active_share_row(
    conn: sqlite3.Connection,
    *,
    token: str,
    stored_workspace: str,
    row: Mapping[str, Any],
    kind: str,
) -> None:
    """Overwrite an active share's metadata columns from *row* inside an open transaction."""
    caps = row.get("capabilities") or []
    role, session_id, participant_id = (
        row.get("role"),
        row.get("session_id"),
        row.get("participant_id"),
    )
    listen_flag = None if "deliver_listen" not in row else (1 if row.get("deliver_listen") else 0)
    paused_flag = None if "paused" not in row else (1 if row.get("paused") else 0)
    paused_at = (
        None
        if "paused" not in row
        else (
            None if not row.get("paused") or row.get("paused_at") is None else str(row["paused_at"])
        )
    )
    conn.execute(
        "UPDATE active_shares SET project_workspace = ?, review_version_id = ?,"
        " expires_at = ?, capabilities = ?, last_used_at = COALESCE(?, last_used_at),"
        " kind = ?, role = ?, session_id = ?, participant_id = ?,"
        " deliver_listen = COALESCE(?, deliver_listen),"
        " paused = COALESCE(?, paused),"
        " paused_at = CASE WHEN ? IS NULL THEN paused_at ELSE ? END WHERE token = ?",
        (
            stored_workspace,
            str(row["review_version_id"]),
            row.get("expires_at"),
            json.dumps(caps),
            row.get("last_used_at"),
            kind,
            None if role is None else str(role),
            None if session_id is None else str(session_id),
            None if participant_id is None else str(participant_id),
            listen_flag,
            paused_flag,
            paused_flag,
            paused_at,
            token,
        ),
    )
