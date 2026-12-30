"""Pending-revoke, restore, finalize, and cooldown-demotion SQL row operations."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from podcast_mcp.services.collaboration import share_registry_listen as _srl
from podcast_mcp.services.collaboration.share_capabilities import RECORD_ROLE_RECOVERY
from podcast_mcp.services.collaboration.share_registry_schema import (
    FINALIZE_LEASE,
    SHARE_COOLDOWN_DAYS,
    SHARE_KIND_RECORD,
    SHARE_KIND_REVIEW,
    SHARE_KINDS,
    PendingRevoke,
    RecordRoomConflictError,
    RestoreWindowClosedError,
    ShareExpiredError,
    _decode_workspace,
    _iso,
    lease_held,
    parse_iso,
    share_hard_expired,
    window_ended,
)
from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedValueError


def active_row(conn: sqlite3.Connection, token: str, stored_workspace: str) -> sqlite3.Row | None:
    """Return an active share row matching *token* and *stored_workspace*."""
    found: sqlite3.Row | None = conn.execute(
        "SELECT * FROM active_shares WHERE token = ? AND project_workspace = ?",
        (token, stored_workspace),
    ).fetchone()
    return found


def pending_rows(
    conn: sqlite3.Connection, workspace: str | None, group_id: str | None
) -> list[sqlite3.Row]:
    """Return ``pending_revokes`` rows filtered optionally by workspace and group."""
    stored = None if workspace is None else host_platform.to_stored(workspace)
    return list(
        conn.execute(
            "SELECT * FROM pending_revokes"
            " WHERE (?1 IS NULL OR project_workspace = ?1)"
            " AND (?2 IS NULL OR group_id = ?2) ORDER BY token",
            (stored, group_id),
        ).fetchall()
    )


def reserve_revoked(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    reason: str,
    moment: datetime,
    cooldown_days: int,
) -> None:
    """Move *row* out of ``active_shares`` (and ``pending_repins``) into ``cooldown_shares``."""
    token = row["token"]
    conn.execute("DELETE FROM pending_repins WHERE token = ?", (token,))
    conn.execute("DELETE FROM active_shares WHERE token = ?", (token,))
    conn.execute(
        """
        INSERT INTO cooldown_shares (
          token, last_used_at, reserved_until, reason, project_workspace
        ) VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(token) DO UPDATE SET
          last_used_at = excluded.last_used_at,
          reserved_until = excluded.reserved_until,
          reason = excluded.reason,
          project_workspace = excluded.project_workspace
        """,
        (
            token,
            _iso(parse_iso(row["last_used_at"]) or moment),
            _iso(moment + timedelta(days=cooldown_days)),
            reason,
            row["project_workspace"],
        ),
    )


def pending_view(row: Mapping[str, Any], workspace: str) -> PendingRevoke:
    """Materialize a ``PendingRevoke`` dict from a ``pending_revokes`` row and workspace."""
    snap = json.loads(row["snapshot_json"])
    return {
        "token": row["token"],
        "id": snap.get("id"),
        "kind": snap.get("kind") or SHARE_KIND_REVIEW,
        "group_id": row["group_id"],
        "project_workspace": workspace,
        "snapshot": {**snap, "project_workspace": workspace},
        "revoked_at": row["revoked_at"],
        "restorable_until": row["restorable_until"],
        "finalize_lease_until": row["finalize_lease_until"],
    }


def park_active_row(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    workspace: str,
    group_id: str,
    moment: datetime,
    until: datetime,
) -> PendingRevoke:
    """Snapshot an active row into ``pending_revokes`` and return its ``PendingRevoke`` view."""
    share_dict = _srl.row_to_share_dict(row, workspace, default_kind=SHARE_KIND_REVIEW)
    snapshot = {k: v for k, v in share_dict.items() if k != "project_workspace"}
    parked = {
        "token": row["token"],
        "group_id": group_id,
        "project_workspace": row["project_workspace"],
        "snapshot_json": json.dumps(snapshot),
        "revoked_at": _iso(moment),
        "restorable_until": _iso(until),
        "finalize_lease_until": None,
    }
    conn.execute(
        """
        INSERT INTO pending_revokes (
          token, group_id, project_workspace, snapshot_json, revoked_at, restorable_until
        ) VALUES (:token, :group_id, :project_workspace, :snapshot_json,
                  :revoked_at, :restorable_until)
        """,
        parked,
    )
    return pending_view(parked, workspace)


def require_restorable(rows: Sequence[sqlite3.Row], moment: datetime) -> None:
    """Raise ``ShareExpiredError`` or ``RestoreWindowClosedError`` if any row cannot restore."""
    for row in rows:
        if lease_held(row, moment):
            raise RestoreWindowClosedError()
        if not window_ended(row, moment):
            continue
        expires = parse_iso(json.loads(row["snapshot_json"]).get("expires_at"))
        if expires is not None and expires <= moment:
            raise ShareExpiredError("this link has expired, so it cannot be restored.")
        raise RestoreWindowClosedError()


def require_no_live_room(
    conn: sqlite3.Connection, rows: Sequence[sqlite3.Row], moment: datetime
) -> None:
    """Refuse restoring a record room when another live record room is active."""
    snaps = [json.loads(row["snapshot_json"]) for row in rows]
    if not any(
        snap.get("kind") == SHARE_KIND_RECORD and snap.get("role") != RECORD_ROLE_RECOVERY
        for snap in snaps
    ):
        return
    others = conn.execute(
        "SELECT expires_at FROM active_shares"
        " WHERE project_workspace = ? AND kind = ? AND (role IS NULL OR role != ?)",
        (rows[0]["project_workspace"], SHARE_KIND_RECORD, RECORD_ROLE_RECOVERY),
    ).fetchall()
    for other in others:
        expires = parse_iso(other["expires_at"])
        if expires is None or expires > moment:
            raise RecordRoomConflictError(
                "another record room is live for this episode, so the ended room stays ended."
            )


def reinstate_pending_row(conn: sqlite3.Connection, row: sqlite3.Row) -> None:
    """Delete *row* from ``pending_revokes``/``cooldown_shares`` and re-insert into active."""
    snap = json.loads(row["snapshot_json"])
    token = row["token"]
    conn.execute("DELETE FROM pending_revokes WHERE token = ?", (token,))
    conn.execute("DELETE FROM cooldown_shares WHERE token = ?", (token,))
    try:
        _srl.insert_active_share_row(
            conn,
            token=token,
            stored_workspace=row["project_workspace"],
            row=snap,
            created_at=snap["created_at"],
            last_used_at=snap["last_used_at"],
            default_kind=SHARE_KIND_REVIEW,
        )
    except sqlite3.IntegrityError as exc:
        raise RestoreWindowClosedError() from exc


def begin_pending_revoke_rows(
    conn: sqlite3.Connection,
    tokens: Sequence[str],
    *,
    project_workspace: str,
    group_id: str,
    window: timedelta,
    moment: datetime,
) -> list[PendingRevoke]:
    """Snapshot active *tokens* into ``pending_revokes`` and reserve them in cooldown."""
    stored = host_platform.to_stored(project_workspace)
    found = [
        row for row in (active_row(conn, token, stored) for token in tokens) if row is not None
    ]
    if not found:
        return []
    until = min(
        [
            moment + window,
            *(e for r in found if (e := parse_iso(r["expires_at"])) is not None),
        ]
    )
    for row in found:
        reserve_revoked(conn, row, "revoked", moment, SHARE_COOLDOWN_DAYS)
    return [park_active_row(conn, row, project_workspace, group_id, moment, until) for row in found]


def restore_group_rows(
    conn: sqlite3.Connection,
    group_id: str,
    *,
    project_workspace: str | None = None,
    moment: datetime,
) -> list[dict[str, Any]]:
    """Restore every pending row of *group_id* inside an open write transaction."""
    rows = [
        (row, workspace)
        for row in pending_rows(conn, project_workspace, group_id)
        if (workspace := _decode_workspace(row["project_workspace"])) is not None
    ]
    if not rows:
        return []
    pending_list = [row for row, _ in rows]
    require_restorable(pending_list, moment)
    require_no_live_room(conn, pending_list, moment)
    _srl.require_no_live_listen(
        conn,
        rows[0][0]["project_workspace"],
        [json.loads(row["snapshot_json"]) for row, _ in rows],
        closed_error_factory=RestoreWindowClosedError,
    )
    for row, _ in rows:
        reinstate_pending_row(conn, row)
    return [
        {**json.loads(row["snapshot_json"]), "project_workspace": workspace}
        for row, workspace in rows
    ]


def claim_due_rows(
    conn: sqlite3.Connection,
    *,
    moment: datetime,
    lease: timedelta = FINALIZE_LEASE,
    project_workspace: str | None = None,
    group_id: str | None = None,
    force: bool = False,
) -> list[PendingRevoke]:
    """Lease due ``pending_revokes`` rows for finalization and return their views."""
    claimed: list[PendingRevoke] = []
    for row in pending_rows(conn, project_workspace, group_id):
        workspace = _decode_workspace(row["project_workspace"])
        if workspace is None:
            continue
        if (not force and not window_ended(row, moment)) or lease_held(row, moment):
            continue
        leased_until = _iso(moment + lease)
        conn.execute(
            "UPDATE pending_revokes SET finalize_lease_until = ? WHERE token = ?",
            (leased_until, row["token"]),
        )
        claimed.append(pending_view({**dict(row), "finalize_lease_until": leased_until}, workspace))
    return claimed


def complete_finalize_tokens(conn: sqlite3.Connection, tokens: Sequence[str]) -> None:
    """Drop leased ``pending_revokes`` rows after their effects ran."""
    conn.executemany(
        "DELETE FROM pending_revokes WHERE token = ? AND finalize_lease_until IS NOT NULL",
        [(token,) for token in tokens],
    )


def list_pending_rows(
    conn: sqlite3.Connection, project_workspace: str | None = None
) -> list[PendingRevoke]:
    """List resolvable ``pending_revokes`` rows, optionally filtered to one workspace."""
    return [
        pending_view(dict(row), workspace)
        for row in pending_rows(conn, project_workspace, None)
        if (workspace := _decode_workspace(row["project_workspace"])) is not None
    ]


def finalize_unresolvable_rows(conn: sqlite3.Connection) -> int:
    """Drop ``pending_revokes`` rows whose workspace cannot be decoded."""
    dead = [
        row["token"]
        for row in pending_rows(conn, None, None)
        if _decode_workspace(row["project_workspace"]) is None
    ]
    conn.executemany("DELETE FROM pending_revokes WHERE token = ?", [(token,) for token in dead])
    return len(dead)


def demote_expired_unresolvable_rows(conn: sqlite3.Connection, moment: datetime) -> int:
    """Demote expired ``active_shares`` rows whose workspace cannot be decoded."""
    dead = [
        row
        for row in conn.execute("SELECT * FROM active_shares").fetchall()
        if _decode_workspace(row["project_workspace"]) is None
        and share_hard_expired(dict(row), now=moment)
    ]
    for row in dead:
        reserve_revoked(conn, row, "expired", moment, SHARE_COOLDOWN_DAYS)
    return len(dead)


def demote_to_cooldown_row(
    conn: sqlite3.Connection,
    token: str,
    *,
    reason: str,
    moment: datetime,
    cooldown_days: int,
) -> bool:
    """Move *token* from ``active_shares`` to ``cooldown_shares``. Returns False if absent."""
    row = conn.execute("SELECT * FROM active_shares WHERE token = ?", (token,)).fetchone()
    if row is None:
        return False
    reserve_revoked(conn, row, reason, moment, cooldown_days)
    return True


def purge_expired_cooldown_rows(conn: sqlite3.Connection, moment: datetime) -> int:
    """Drop cooldown rows whose ``reserved_until`` has passed."""
    cur = conn.execute("DELETE FROM cooldown_shares WHERE reserved_until <= ?", (_iso(moment),))
    return int(cur.rowcount or 0)


def is_token_reserved(conn: sqlite3.Connection, token: str, moment: datetime) -> bool:
    """Return True if *token* is active or still within its cooldown window."""
    if conn.execute("SELECT 1 FROM active_shares WHERE token = ?", (token,)).fetchone():
        return True
    row = conn.execute(
        "SELECT reserved_until FROM cooldown_shares WHERE token = ?",
        (token,),
    ).fetchone()
    if row is None:
        return False
    until = parse_iso(row["reserved_until"])
    return until is not None and until > moment


def claim_active_row(conn: sqlite3.Connection, share: Mapping[str, Any], *, now: datetime) -> None:
    """Validate *share* and insert it into ``active_shares`` if *token* is unreserved."""
    token = str(share["token"])
    created = str(share.get("created_at") or _iso(now))
    last_used = str(share.get("last_used_at") or created)
    kind = str(share.get("kind") or SHARE_KIND_REVIEW)
    if kind not in SHARE_KINDS:
        raise CodedValueError(
            f"unknown share kind {kind!r}. Use a supported share kind.",
            code="share_kind_invalid",
        )
    purge_expired_cooldown_rows(conn, now)
    if is_token_reserved(conn, token, now):
        raise CodedValueError(
            "share token already reserved. Mint a new share token.",
            code="share_token_reserved",
        )
    try:
        _srl.insert_active_share_row(
            conn,
            token=token,
            stored_workspace=host_platform.to_stored(str(share["project_workspace"])),
            row=share,
            created_at=created,
            last_used_at=last_used,
            default_kind=SHARE_KIND_REVIEW,
        )
    except sqlite3.IntegrityError as exc:
        raise CodedValueError(
            "share token already reserved. Mint a new share token.",
            code="share_token_reserved",
        ) from exc


def touch_last_used_row(
    conn: sqlite3.Connection, token: str, *, moment: datetime, min_interval: timedelta
) -> str | None:
    """Update ``last_used_at`` if older than *min_interval*; return new ISO or None."""
    row = conn.execute(
        "SELECT last_used_at FROM active_shares WHERE token = ?",
        (token,),
    ).fetchone()
    if row is None:
        return None
    prev = parse_iso(row["last_used_at"])
    if prev is not None and moment - prev < min_interval:
        return None
    ts = _iso(moment)
    conn.execute("UPDATE active_shares SET last_used_at = ? WHERE token = ?", (ts, token))
    return ts


def known_tokens_set(conn: sqlite3.Connection) -> frozenset[str]:
    """Return every token across active, cooldown, pending revoke, and pending repin."""
    queries = (
        "SELECT token FROM active_shares",
        "SELECT token FROM cooldown_shares",
        "SELECT token FROM pending_revokes",
        "SELECT token FROM pending_repins",
    )
    return frozenset(str(row["token"]) for query in queries for row in conn.execute(query))
