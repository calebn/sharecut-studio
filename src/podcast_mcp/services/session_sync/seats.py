from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import Any

from podcast_mcp.services.session_sync.schema import SqlBundle

LIVE_NS = 30_000_000_000
RECONNECT_GRACE_NS = 60_000_000_000
RECLAIM_NS = 600_000_000_000


def seat_base(label: str | None, meta: Mapping[str, Any] | None, client_id: str) -> str:
    name = meta.get("display_name") if meta else None
    chosen = name if isinstance(name, str) and name.strip() else label
    return (chosen or "").strip() or client_id


def spoken_name(base: str, n: int) -> str:
    return base if n == 1 else f"{base} {n}"


def assign_seat(
    conn: sqlite3.Connection, sql: SqlBundle, client_id: str, base: str, now: int
) -> int:
    held = {int(r["seat"]) for r in conn.execute(sql.live_seats, (base, now - LIVE_NS, client_id))}
    own = conn.execute(sql.own_seat, (client_id,)).fetchone()
    if (
        own is not None
        and own["seat_base"] == base
        and own["seat"] is not None
        and int(own["seat"]) not in held
    ):
        return int(own["seat"])
    released = conn.execute(sql.select_released, (client_id,)).fetchone()
    if (
        released is not None
        and released["seat_base"] == base
        and now - int(released["released_ns"]) < RECLAIM_NS
        and int(released["seat"]) not in held
    ):
        return int(released["seat"])
    reserved = {
        int(r["seat"])
        for r in conn.execute(sql.reserved_seats, (base, now - RECONNECT_GRACE_NS, client_id))
    }
    n = 1
    while n in held or n in reserved:
        n += 1
    return n
