from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast, get_args

from podcast_mcp.services.collaboration import review_role_for_capabilities
from podcast_mcp.services.session_sync.commands import GUEST_CLIENT_ID_PREFIX, SyncCommand
from podcast_mcp.services.session_sync.results import (
    AccessKind,
    LinkRole,
    SessionAccess,
    SessionSeat,
)

_KINDS = frozenset(get_args(AccessKind))
_LINK_ROLES = frozenset(get_args(LinkRole))
EDITOR = "editor"


@dataclass(frozen=True)
class GuestSeat:
    client_id: str
    label: str
    access: SessionAccess


def access_for_review_guest(row: Mapping[str, Any]) -> SessionAccess:
    role = review_role_for_capabilities(row.get("capabilities"))
    if role is None:
        return {"kind": "guest"}
    return {"kind": "guest", "link_role": cast(LinkRole, role.value)}


def guest_seat(row: Mapping[str, Any], client_id: str, label: str) -> GuestSeat:
    return GuestSeat(client_id, label, access_for_review_guest(row))


def access_for_host_role(role: str) -> SessionAccess:
    return {"kind": "agent" if role == "agent" else "host"}


def access_for_command(command: SyncCommand) -> SessionAccess:
    if command.access is not None:
        return command.access
    if command.client_id.startswith(GUEST_CLIENT_ID_PREFIX):
        return {"kind": "guest"}
    return access_for_host_role(command.role)


def encode_access(access: Mapping[str, Any] | None) -> str | None:
    clean = decode_access(access)
    return None if clean is None else json.dumps(clean, separators=(",", ":"))


def decode_access(raw: object) -> SessionAccess | None:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return None
    if not isinstance(raw, Mapping) or raw.get("kind") not in _KINDS:
        return None
    out: SessionAccess = {"kind": raw["kind"]}
    if raw.get("link_role") in _LINK_ROLES:
        out["link_role"] = raw["link_role"]
    return out


def client_row(row: sqlite3.Row) -> Mapping[str, Any]:
    meta = json.loads(row["meta"]) if row["meta"] else None
    return {
        "client_id": row["client_id"],
        "role": row["role"],
        "label": row["label"],
        "acked_server_seq": int(row["acked_server_seq"]),
        "last_seen_ns": int(row["last_seen_ns"]),
        "playhead_sec": row["playhead_sec"],
        "meta": meta if isinstance(meta, dict) else None,
        "access": decode_access(row["access"]),
        "seat": _seat(row),
    }


def _seat(row: sqlite3.Row) -> SessionSeat | None:
    if row["seat_base"] is None or row["seat"] is None:
        return None
    return {"base": str(row["seat_base"]), "n": int(row["seat"])}


_MAX_STRIP_DEPTH = 64


def _strip(value: Any, depth: int = 0) -> Any:
    if depth > _MAX_STRIP_DEPTH:
        return None
    if isinstance(value, Mapping):
        changed: dict[str, Any] = {}
        for key, item in value.items():
            new = _strip(item, depth + 1)
            if key == "access" and isinstance(new, Mapping) and "link_role" in new:
                new = {k: v for k, v in new.items() if k != "link_role"}
            if new is not item:
                changed[key] = new
        return {**value, **changed} if changed else value
    if isinstance(value, list | tuple):
        items = [_strip(item, depth + 1) for item in value]
        return (
            type(value)(items)
            if any(a is not b for a, b in zip(items, value, strict=True))
            else value
        )
    return value


def strip_link_roles(event: Mapping[str, Any], receiver_docs_role: str | None) -> Mapping[str, Any]:
    if receiver_docs_role == EDITOR:
        return event
    stripped: Mapping[str, Any] = _strip(event)
    return stripped
