"""Schema, constants, exceptions, protocol, and pure helpers for the share registry."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from typing_extensions import TypedDict

from podcast_mcp.services.collaboration import share_registry_listen as _srl
from podcast_mcp.services.collaboration import share_registry_pause as _srp
from podcast_mcp.services.collaboration.share_registry_listen import RepinOutcome
from podcast_mcp.services.collaboration.share_results import ShareRegistryRow
from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedValueError

# Invariant for agents / scale: public /r/{token} and /rec/{token} IDs must not
# collide across hosts once a relay-owned registry exists. This flag documents
# the contract.
SHARE_TOKEN_IS_GLOBALLY_UNIQUE = True

SHARE_KIND_REVIEW = "review"
SHARE_KIND_RECORD = "record"
SHARE_KINDS = frozenset({SHARE_KIND_REVIEW, SHARE_KIND_RECORD})
RECORD_REVIEW_VERSION_SENTINEL = ""

# How long a slug stays reserved after its link ends (revoke or expiry).
SHARE_COOLDOWN_DAYS = 365
LAST_USED_TOUCH_MIN_INTERVAL = timedelta(hours=1)
FINALIZE_LEASE = timedelta(seconds=60)
MAX_RESTORABLE_WINDOW = timedelta(seconds=30)


class PendingRevoke(TypedDict):
    token: str
    id: str | None
    kind: str
    group_id: str
    project_workspace: str
    snapshot: dict[str, Any]
    revoked_at: str
    restorable_until: str
    finalize_lease_until: str | None


class RestoreWindowClosedError(CodedValueError):
    """The undo window of a revoked link has ended (HTTP 410)."""

    code = "restore_window_closed"

    def __init__(
        self, message: str = "the undo window for this link has ended. The link stays off."
    ) -> None:
        super().__init__(message)


class ShareExpiredError(CodedValueError):
    """The link passed its own expiry, so it cannot come back (HTTP 410)."""

    code = "share_expired"


class RecordRoomConflictError(CodedValueError):
    """Another record room is live for the project, so this one stays ended (HTTP 409)."""

    code = "record_room_conflict"


_SCHEMA = """
CREATE TABLE IF NOT EXISTS active_shares (
  token TEXT PRIMARY KEY,
  id TEXT,
  project_workspace TEXT NOT NULL,
  review_version_id TEXT NOT NULL,
  created_at TEXT NOT NULL,
  last_used_at TEXT NOT NULL,
  expires_at TEXT,
  capabilities TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'review',
  role TEXT,
  session_id TEXT,
  participant_id TEXT,
  deliver_listen INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS cooldown_shares (
  token TEXT PRIMARY KEY,
  last_used_at TEXT NOT NULL,
  reserved_until TEXT NOT NULL,
  reason TEXT NOT NULL,
  project_workspace TEXT
);

CREATE TABLE IF NOT EXISTS pending_revokes (
  token TEXT PRIMARY KEY,
  group_id TEXT NOT NULL,
  project_workspace TEXT NOT NULL,
  snapshot_json TEXT NOT NULL,
  revoked_at TEXT NOT NULL,
  restorable_until TEXT NOT NULL,
  finalize_lease_until TEXT
);

CREATE INDEX IF NOT EXISTS pending_revokes_group ON pending_revokes (group_id);

CREATE TABLE IF NOT EXISTS recording_key_secret (
  singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
  secret BLOB NOT NULL
);
"""


def utc_now() -> datetime:
    return datetime.now(UTC)


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def lease_held(row: Mapping[str, Any] | sqlite3.Row, moment: datetime) -> bool:
    held = parse_iso(row["finalize_lease_until"])
    return held is not None and held > moment


def window_ended(row: Mapping[str, Any] | sqlite3.Row, moment: datetime) -> bool:
    until = parse_iso(row["restorable_until"])
    return until is None or until <= moment


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


def _recording_secret(row: sqlite3.Row) -> bytes:
    secret = row["secret"]
    if not isinstance(secret, bytes) or len(secret) != 32:
        raise CodedValueError(
            "stored recording key secret is invalid",
            code="recording_key_secret_invalid",
        )
    return secret


@runtime_checkable
class ShareRegistryProtocol(Protocol):
    """Portable UNIQUE(token) + cooldown API (host sqlite today; relay later)."""

    @property
    def db_path(self) -> Path: ...

    def close(self) -> None: ...

    def recording_key_secret(self) -> bytes: ...

    def purge_expired_cooldown(self, *, now: datetime | None = None) -> int: ...

    def is_reserved(self, token: str, *, now: datetime | None = None) -> bool: ...

    def get_active(self, token: str) -> ShareRegistryRow | None: ...

    def list_active_for_workspace(self, project_workspace: str) -> list[ShareRegistryRow]: ...

    def claim_active(self, share: Mapping[str, Any]) -> None: ...

    def rebase_workspace(self, old: str, new: str) -> int: ...

    def release_claim(self, token: str) -> bool: ...

    def upsert_active_metadata(self, row: Mapping[str, Any]) -> None: ...

    def touch_last_used(
        self,
        token: str,
        *,
        now: datetime | None = None,
        min_interval: timedelta = LAST_USED_TOUCH_MIN_INTERVAL,
    ) -> str | None: ...

    def demote_to_cooldown(
        self,
        token: str,
        *,
        reason: str,
        now: datetime | None = None,
        cooldown_days: int = SHARE_COOLDOWN_DAYS,
    ) -> bool: ...

    def begin_pending_revoke(
        self,
        tokens: Sequence[str],
        *,
        project_workspace: str,
        group_id: str,
        window: timedelta,
        now: datetime | None = None,
    ) -> list[PendingRevoke]: ...

    def restore_group(
        self,
        group_id: str,
        *,
        project_workspace: str | None = None,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]: ...

    def claim_due(
        self,
        *,
        now: datetime | None = None,
        lease: timedelta = FINALIZE_LEASE,
        project_workspace: str | None = None,
        group_id: str | None = None,
        force: bool = False,
    ) -> list[PendingRevoke]: ...

    def complete_finalize(self, tokens: Sequence[str]) -> None: ...

    def list_pending(self, project_workspace: str | None = None) -> list[PendingRevoke]: ...

    def finalize_unresolvable_pending(self) -> int: ...

    def demote_expired_unresolvable_active(self, *, now: datetime | None = None) -> int: ...

    def known_tokens(self) -> frozenset[str]: ...
    def backup_to_new(self, dest: Path) -> Path: ...
    def repin_active_share(
        self,
        token: str,
        *,
        project_workspace: str,
        new_version_id: str,
        window: timedelta,
        now: datetime | None = None,
    ) -> RepinOutcome: ...
    def undo_repin(
        self, token: str, *, project_workspace: str, now: datetime | None = None
    ) -> tuple[str, str]: ...
    def sweep_repins(
        self, *, project_workspace: str | None = None, now: datetime | None = None
    ) -> int: ...
    def mark_deliver_listen(self, token: str, *, project_workspace: str) -> bool: ...
    def set_paused(
        self, token: str, *, project_workspace: str, paused: bool, paused_at: str | None = None
    ) -> ShareRegistryRow: ...


def _apply_schema(connection: sqlite3.Connection) -> None:
    connection.execute("PRAGMA synchronous=NORMAL")
    connection.executescript(_SCHEMA)
    _srl.apply_listen_schema(connection)
    _srp.apply_pause_schema(connection)


def _decode_workspace(stored: str) -> str | None:
    """The absolute workspace a stored value names, or None when it names no usable folder.

    A relative value on a host whose paths never move, and an absolute value that is not under
    the current container, are both unusable: neither is resolved against the working directory
    or an older container.
    """
    path = host_platform.from_stored(stored)
    if path is None or not os.path.isabs(path):
        return None
    root = host_platform.container_root()
    if root is not None and not Path(path).is_relative_to(root):
        return None
    return path


def share_hard_expired(row: Mapping[str, Any], *, now: datetime | None = None) -> bool:
    exp = parse_iso(str(row.get("expires_at") or "") if row.get("expires_at") else None)
    if exp is None:
        return False
    return (now or utc_now()) >= exp


def share_is_usable(row: Mapping[str, Any], *, now: datetime | None = None) -> bool:
    """A link works until the host revokes it or its host-chosen ``expires_at`` passes."""
    return not row.get("revoked") and not share_hard_expired(row, now=now)
