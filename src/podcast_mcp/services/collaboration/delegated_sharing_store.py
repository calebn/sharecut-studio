"""SQLite store for scoped delegated-sharing approvals and Activity inside ``sync.db``."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from typing_extensions import TypedDict

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.session_sync import (
    cached_store,
    connect_session_db,
    open_store_operation,
    register_workspace_store,
    store_access,
    sync_db_path,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.sqlite_open import close_sqlite_connection, sqlite_connection_finalizer
from podcast_mcp.util.sqlite_tx import immediate_transaction
from podcast_mcp.util.workspace_admission import WorkspaceRef, project_ref

PriorGrantState = Literal["expired", "revoked"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS delegated_sharing_approvals (
  grant_id TEXT PRIMARY KEY,
  action TEXT NOT NULL,
  scope_key TEXT NOT NULL,
  actor_slug TEXT,
  granted_by TEXT NOT NULL,
  granted_at TEXT NOT NULL,
  expires_at TEXT,
  revoked_at TEXT,
  revoked_by TEXT,
  causation_id TEXT
);

CREATE INDEX IF NOT EXISTS delegated_sharing_approvals_lookup
  ON delegated_sharing_approvals (action, scope_key, granted_at DESC);

CREATE TABLE IF NOT EXISTS delegated_sharing_activity (
  activity_id INTEGER PRIMARY KEY AUTOINCREMENT,
  occurred_at TEXT NOT NULL,
  action TEXT NOT NULL,
  surface TEXT NOT NULL,
  actor_kind TEXT NOT NULL,
  actor_author TEXT,
  outcome TEXT NOT NULL,
  scope_key TEXT NOT NULL,
  grant_id TEXT,
  details_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS delegated_sharing_activity_time
  ON delegated_sharing_activity (activity_id DESC);
"""

_SQL_GET_GRANT = (
    "SELECT grant_id, action, scope_key, actor_slug, granted_by, granted_at, "
    "expires_at, revoked_at, revoked_by, causation_id "
    "FROM delegated_sharing_approvals WHERE grant_id = ?"
)
_SQL_LIST_GRANTS = (
    "SELECT grant_id, action, scope_key, actor_slug, granted_by, granted_at, "
    "expires_at, revoked_at, revoked_by, causation_id "
    "FROM delegated_sharing_approvals ORDER BY granted_at DESC, grant_id ASC"
)
_SQL_LIST_GRANTS_BY_ACTION = (
    "SELECT grant_id, action, scope_key, actor_slug, granted_by, granted_at, "
    "expires_at, revoked_at, revoked_by, causation_id "
    "FROM delegated_sharing_approvals WHERE action = ? "
    "ORDER BY granted_at DESC, grant_id ASC"
)
_SQL_LIST_ACTIVITY = (
    "SELECT activity_id, occurred_at, action, surface, actor_kind, actor_author, "
    "outcome, scope_key, grant_id, details_json "
    "FROM delegated_sharing_activity ORDER BY activity_id DESC LIMIT ?"
)


def _utc_now(now: datetime | None = None) -> datetime:
    current = datetime.now(UTC) if now is None else now
    return current if current.tzinfo is not None else current.replace(tzinfo=UTC)


def _iso_utc(moment: datetime) -> str:
    return _utc_now(moment).isoformat().replace("+00:00", "Z")


def parse_utc_timestamp(raw: str) -> datetime:
    text = raw.strip()
    if not text:
        raise CodedValueError("timestamp must not be empty", code="sharing_timestamp_invalid")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise CodedValueError(
            f"invalid ISO 8601 timestamp: {raw!r}", code="sharing_timestamp_invalid"
        ) from exc
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


class DelegatedSharingGrantWire(TypedDict):
    grant_id: str
    action: str
    scope_key: str
    actor_slug: str | None
    granted_by: str
    granted_at: str
    expires_at: str | None
    revoked_at: str | None
    revoked_by: str | None
    causation_id: str | None
    active: bool


class DelegatedSharingActivityWire(TypedDict):
    activity_id: int
    occurred_at: str
    action: str
    surface: str
    actor_kind: str
    actor_author: str | None
    outcome: str
    scope_key: str
    grant_id: str | None
    details: dict[str, str | int | bool | None]


@dataclass(frozen=True)
class DelegatedSharingGrant:
    grant_id: str
    action: str
    scope_key: str
    actor_slug: str | None
    granted_by: str
    granted_at: str
    expires_at: str | None = None
    revoked_at: str | None = None
    revoked_by: str | None = None
    causation_id: str | None = None

    def is_revoked(self) -> bool:
        return self.revoked_at is not None

    def is_expired(self, *, now: datetime | None = None) -> bool:
        if self.expires_at is None:
            return False
        return parse_utc_timestamp(self.expires_at) <= _utc_now(now)

    def is_active(self, *, now: datetime | None = None) -> bool:
        return not self.is_revoked() and not self.is_expired(now=now)

    def to_wire(self, *, now: datetime | None = None) -> DelegatedSharingGrantWire:
        return {
            "grant_id": self.grant_id,
            "action": self.action,
            "scope_key": self.scope_key,
            "actor_slug": self.actor_slug,
            "granted_by": self.granted_by,
            "granted_at": self.granted_at,
            "expires_at": self.expires_at,
            "revoked_at": self.revoked_at,
            "revoked_by": self.revoked_by,
            "causation_id": self.causation_id,
            "active": self.is_active(now=now),
        }


@dataclass(frozen=True)
class DelegatedSharingActivityRow:
    activity_id: int
    occurred_at: str
    action: str
    surface: str
    actor_kind: str
    actor_author: str | None
    outcome: str
    scope_key: str
    grant_id: str | None
    details: Mapping[str, str | int | bool | None]

    def to_wire(self) -> DelegatedSharingActivityWire:
        return {
            "activity_id": self.activity_id,
            "occurred_at": self.occurred_at,
            "action": self.action,
            "surface": self.surface,
            "actor_kind": self.actor_kind,
            "actor_author": self.actor_author,
            "outcome": self.outcome,
            "scope_key": self.scope_key,
            "grant_id": self.grant_id,
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class SharingApprovalLookup:
    grant: DelegatedSharingGrant | None = None
    prior_state: PriorGrantState | None = None


def _grant_from_row(row: sqlite3.Row) -> DelegatedSharingGrant:
    return DelegatedSharingGrant(
        grant_id=str(row["grant_id"]),
        action=str(row["action"]),
        scope_key=str(row["scope_key"]),
        actor_slug=None if row["actor_slug"] is None else str(row["actor_slug"]),
        granted_by=str(row["granted_by"]),
        granted_at=str(row["granted_at"]),
        expires_at=None if row["expires_at"] is None else str(row["expires_at"]),
        revoked_at=None if row["revoked_at"] is None else str(row["revoked_at"]),
        revoked_by=None if row["revoked_by"] is None else str(row["revoked_by"]),
        causation_id=None if row["causation_id"] is None else str(row["causation_id"]),
    )


def _activity_from_row(row: sqlite3.Row) -> DelegatedSharingActivityRow:
    raw_details = json.loads(str(row["details_json"]))
    details: dict[str, str | int | bool | None] = {}
    if isinstance(raw_details, Mapping):
        for key, value in raw_details.items():
            if value is None or isinstance(value, str | int | bool):
                details[str(key)] = value
    return DelegatedSharingActivityRow(
        activity_id=int(row["activity_id"]),
        occurred_at=str(row["occurred_at"]),
        action=str(row["action"]),
        surface=str(row["surface"]),
        actor_kind=str(row["actor_kind"]),
        actor_author=None if row["actor_author"] is None else str(row["actor_author"]),
        outcome=str(row["outcome"]),
        scope_key=str(row["scope_key"]),
        grant_id=None if row["grant_id"] is None else str(row["grant_id"]),
        details=details,
    )


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).fetchone()
    return row is not None


class DelegatedSharingStore:
    """Thread-safe SQLite store for delegated sharing grants and Activity inside ``sync.db``."""

    def __init__(
        self,
        db_path: Path,
        *,
        create: bool = True,
        workspace_ref: WorkspaceRef | Path | None = None,
    ) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        with open_store_operation(db_path, workspace_ref) as admitted:
            self._workspace_ref = admitted
            if create:
                db_path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = connect_session_db(
                db_path,
                create=create,
                schema=_SCHEMA if create else None,
            )
            self._schema_ready = create or (
                _table_exists(self._conn, "delegated_sharing_approvals")
                and _table_exists(self._conn, "delegated_sharing_activity")
            )
        self._connection_finalizer = sqlite_connection_finalizer(self, self._conn, lock=self._lock)
        register_workspace_store(self, self._workspace_ref)

    def _ensure_schema(self) -> None:
        if not self._schema_ready:
            self._conn.executescript(_SCHEMA)
            self._schema_ready = True

    def close(self) -> None:
        with self._lock:
            close_sqlite_connection(self._conn, self._connection_finalizer)

    def grant(
        self,
        *,
        action: str,
        scope_key: str,
        actor_slug: str | None = None,
        granted_by: str = "host",
        expires_at: str | None = None,
        causation_id: str | None = None,
        now: datetime | None = None,
    ) -> DelegatedSharingGrant:
        granted_at = _iso_utc(_utc_now(now))
        normalized_expiry = (
            None if expires_at is None else _iso_utc(parse_utc_timestamp(expires_at))
        )
        grant_id = f"dsa_{uuid.uuid4().hex[:12]}"
        with store_access(self._workspace_ref, self._lock):
            self._ensure_schema()
            with immediate_transaction(self._conn):
                self._conn.execute(
                    """
                    INSERT INTO delegated_sharing_approvals (
                      grant_id, action, scope_key, actor_slug, granted_by,
                      granted_at, expires_at, revoked_at, revoked_by, causation_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?)
                    """,
                    (
                        grant_id,
                        action,
                        scope_key,
                        actor_slug,
                        granted_by,
                        granted_at,
                        normalized_expiry,
                        causation_id,
                    ),
                )
        return DelegatedSharingGrant(
            grant_id=grant_id,
            action=action,
            scope_key=scope_key,
            actor_slug=actor_slug,
            granted_by=granted_by,
            granted_at=granted_at,
            expires_at=normalized_expiry,
            causation_id=causation_id,
        )

    def get_grant(self, grant_id: str) -> DelegatedSharingGrant | None:
        with store_access(self._workspace_ref, self._lock):
            if not self._schema_ready and not _table_exists(
                self._conn, "delegated_sharing_approvals"
            ):
                return None
            row = self._conn.execute(_SQL_GET_GRANT, (grant_id,)).fetchone()
            return None if row is None else _grant_from_row(row)

    def revoke(
        self,
        grant_id: str,
        *,
        revoked_by: str = "host",
        now: datetime | None = None,
    ) -> DelegatedSharingGrant | None:
        revoked_at = _iso_utc(_utc_now(now))
        with store_access(self._workspace_ref, self._lock):
            self._ensure_schema()
            with immediate_transaction(self._conn):
                row = self._conn.execute(_SQL_GET_GRANT, (grant_id,)).fetchone()
                if row is None:
                    return None
                existing = _grant_from_row(row)
                if existing.revoked_at is not None:
                    return existing
                self._conn.execute(
                    """
                    UPDATE delegated_sharing_approvals
                    SET revoked_at = ?, revoked_by = ?
                    WHERE grant_id = ?
                    """,
                    (revoked_at, revoked_by, grant_id),
                )
            updated = self._conn.execute(_SQL_GET_GRANT, (grant_id,)).fetchone()
            return None if updated is None else _grant_from_row(updated)

    def list_grants(
        self,
        *,
        action: str | None = None,
        include_inactive: bool = False,
        now: datetime | None = None,
    ) -> list[DelegatedSharingGrant]:
        with store_access(self._workspace_ref, self._lock):
            if not self._schema_ready and not _table_exists(
                self._conn, "delegated_sharing_approvals"
            ):
                return []
            if action is None:
                rows = self._conn.execute(_SQL_LIST_GRANTS).fetchall()
            else:
                rows = self._conn.execute(_SQL_LIST_GRANTS_BY_ACTION, (action,)).fetchall()
            grants = [_grant_from_row(row) for row in rows]
            if include_inactive:
                return grants
            return [grant for grant in grants if grant.is_active(now=now)]

    def lookup_matching(
        self,
        *,
        action: str,
        scope_keys: Sequence[str],
        actor_slug: str | None,
        now: datetime | None = None,
    ) -> SharingApprovalLookup:
        if not scope_keys:
            return SharingApprovalLookup()
        wanted = set(scope_keys)
        grants = self.list_grants(action=action, include_inactive=True, now=now)
        matching = [
            grant
            for grant in grants
            if grant.scope_key in wanted
            and (grant.actor_slug is None or grant.actor_slug == actor_slug)
        ]
        for grant in matching:
            if grant.is_active(now=now):
                return SharingApprovalLookup(grant=grant)
        if not matching:
            return SharingApprovalLookup()
        newest = matching[0]
        if newest.is_revoked():
            return SharingApprovalLookup(prior_state="revoked")
        if newest.is_expired(now=now):
            return SharingApprovalLookup(prior_state="expired")
        return SharingApprovalLookup()

    def append_activity(
        self,
        *,
        action: str,
        surface: str,
        actor_kind: str,
        actor_author: str | None,
        outcome: str,
        scope_key: str,
        grant_id: str | None = None,
        details: Mapping[str, str | int | bool | None] | None = None,
        now: datetime | None = None,
    ) -> DelegatedSharingActivityRow:
        occurred_at = _iso_utc(_utc_now(now))
        clean_details: dict[str, str | int | bool | None] = {}
        for key, value in (details or {}).items():
            if value is None or isinstance(value, str | int | bool):
                clean_details[str(key)] = value
        encoded = json.dumps(clean_details, sort_keys=True)
        with store_access(self._workspace_ref, self._lock):
            self._ensure_schema()
            with immediate_transaction(self._conn):
                cursor = self._conn.execute(
                    """
                    INSERT INTO delegated_sharing_activity (
                      occurred_at, action, surface, actor_kind, actor_author,
                      outcome, scope_key, grant_id, details_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        occurred_at,
                        action,
                        surface,
                        actor_kind,
                        actor_author,
                        outcome,
                        scope_key,
                        grant_id,
                        encoded,
                    ),
                )
                activity_id = int(cursor.lastrowid or 0)
        return DelegatedSharingActivityRow(
            activity_id=activity_id,
            occurred_at=occurred_at,
            action=action,
            surface=surface,
            actor_kind=actor_kind,
            actor_author=actor_author,
            outcome=outcome,
            scope_key=scope_key,
            grant_id=grant_id,
            details=clean_details,
        )

    def list_activity(self, *, limit: int = 100) -> list[DelegatedSharingActivityRow]:
        capped = max(1, min(int(limit), 500))
        with store_access(self._workspace_ref, self._lock):
            if not self._schema_ready and not _table_exists(
                self._conn, "delegated_sharing_activity"
            ):
                return []
            rows = self._conn.execute(_SQL_LIST_ACTIVITY, (capped,)).fetchall()
            return [_activity_from_row(row) for row in rows]


def open_delegated_sharing_store(
    project: EpisodeProject,
    *,
    create: bool = True,
    workspace_ref: WorkspaceRef | Path | None = None,
) -> DelegatedSharingStore | None:
    db_path = sync_db_path(project)
    ws_ref = workspace_ref or project_ref(project)
    try:
        return cached_store(
            db_path,
            kind="delegated_sharing",
            create=create,
            workspace_ref=ws_ref,
            factory=lambda: DelegatedSharingStore(db_path, create=create, workspace_ref=ws_ref),
        )
    except sqlite3.OperationalError:
        if not create and not db_path.is_file():
            return None
        raise
