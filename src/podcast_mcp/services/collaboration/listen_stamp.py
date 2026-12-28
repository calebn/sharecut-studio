"""Cached share-registry stamp checks for tracked Deliver Listen activity."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Any

from podcast_mcp.services.collaboration.share_registry import (
    get_share_registry,
    share_is_usable,
)
from podcast_mcp.util.fingerprint import file_stamp

FileCertificate = tuple[int, int, int, int, int]

_LISTEN_STAMP_LOCK = RLock()
_EMPTY_LISTEN_DIGEST = hashlib.sha256(
    json.dumps(([], []), separators=(",", ":")).encode()
).hexdigest()
_LISTEN_STAMP_CACHE: dict[
    tuple[str, str],
    tuple[
        tuple[FileCertificate | None, FileCertificate | None],
        datetime | None,
        str,
    ],
] = {}


def _file_certificate(path: Path) -> FileCertificate | None:
    try:
        return file_stamp(path)
    except FileNotFoundError:
        return None


def _registry_db_stamp(
    reg: object,
) -> tuple[str, tuple[FileCertificate | None, FileCertificate | None]] | None:
    db_path = getattr(reg, "db_path", None)
    if not isinstance(db_path, Path):
        return None
    wal_path = db_path.with_name(f"{db_path.name}-wal")
    return str(db_path), (_file_certificate(db_path), _file_certificate(wal_path))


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


def has_registry_listen_activity(workspace: Path) -> bool:
    """Return whether the share registry has active listen or pending rows for *workspace*."""
    return live_listen_stamp(workspace) != _EMPTY_LISTEN_DIGEST
