"""Pause-sharing persistence helpers for active unpinned review links."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from podcast_mcp.util.coded_error import CodedKeyError
from podcast_mcp.util.sqlite_tx import add_missing_columns


def apply_pause_schema(connection: sqlite3.Connection) -> None:
    """Apply additive ``paused`` and ``paused_at`` columns to ``active_shares``."""
    add_missing_columns(
        connection,
        "active_shares",
        {"paused": "INTEGER NOT NULL DEFAULT 0", "paused_at": "TEXT"},
    )


def pause_fields_from_row(row: sqlite3.Row) -> Mapping[str, Any]:
    """Authoritative ``paused`` / ``paused_at`` fields decoded from an ``active_shares`` row."""
    keys = set(row.keys())
    if "paused" not in keys:
        return {}
    paused = bool(row["paused"])
    paused_at = (
        str(row["paused_at"])
        if paused and "paused_at" in keys and row["paused_at"] is not None
        else None
    )
    return {"paused": paused, "paused_at": paused_at}


def set_active_share_paused(
    conn: sqlite3.Connection,
    token: str,
    stored_workspace: str,
    paused: bool,
    paused_at: str | None,
) -> sqlite3.Row:
    """Toggle ``paused`` and ``paused_at`` on one active share inside an open transaction."""
    ts = (paused_at if paused_at is not None else datetime.now(UTC).isoformat()) if paused else None
    cur = conn.execute(
        "UPDATE active_shares SET paused = ?, paused_at = ? WHERE token = ? AND project_workspace = ?",
        (1 if paused else 0, ts, token, stored_workspace),
    )
    if int(cur.rowcount or 0) != 1:
        raise CodedKeyError("invalid or revoked share token", code="share_not_found")
    row = conn.execute(
        "SELECT * FROM active_shares WHERE token = ? AND project_workspace = ?",
        (token, stored_workspace),
    ).fetchone()
    assert row is not None
    return row
