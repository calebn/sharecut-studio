"""SQLite store for ``review_approvals`` inside ``artifacts/session/sync.db``."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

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

_SCHEMA = """
CREATE TABLE IF NOT EXISTS review_approvals (
  share_id TEXT PRIMARY KEY,
  reviewer_label TEXT NOT NULL,
  reviewer_role TEXT NOT NULL,
  approved_edit_head_id TEXT NOT NULL,
  approved_audio_digest TEXT NOT NULL,
  approved_at TEXT NOT NULL,
  revoked_at TEXT,
  approved_basis_json TEXT
);
"""

_SQL_GET = (
    "SELECT share_id, reviewer_label, reviewer_role, approved_edit_head_id, "
    "approved_audio_digest, approved_at, revoked_at, approved_basis_json "
    "FROM review_approvals WHERE share_id = ?"
)
_SQL_GET_NO_BASIS = (
    "SELECT share_id, reviewer_label, reviewer_role, approved_edit_head_id, "
    "approved_audio_digest, approved_at, revoked_at "
    "FROM review_approvals WHERE share_id = ?"
)
_SQL_LIST_ACTIVE = (
    "SELECT share_id, reviewer_label, reviewer_role, approved_edit_head_id, "
    "approved_audio_digest, approved_at, revoked_at, approved_basis_json "
    "FROM review_approvals WHERE revoked_at IS NULL ORDER BY approved_at DESC, share_id ASC"
)
_SQL_LIST_ACTIVE_NO_BASIS = (
    "SELECT share_id, reviewer_label, reviewer_role, approved_edit_head_id, "
    "approved_audio_digest, approved_at, revoked_at "
    "FROM review_approvals WHERE revoked_at IS NULL ORDER BY approved_at DESC, share_id ASC"
)


@dataclass(frozen=True)
class StoredApprovalRow:
    share_id: str
    reviewer_label: str
    reviewer_role: str
    approved_edit_head_id: str
    approved_audio_digest: str
    approved_at: str
    revoked_at: str | None
    approved_basis_json: str | None = None


class ReviewApprovalStore:
    """Thread-safe SQLite store for ``review_approvals`` inside ``sync.db``.

    Follows the same workspace admission, WAL setup retry (#1932), and quiescence
    registration contract as ``SyncStore`` so workspace moves and drains stay safe.
    """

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
                schema=_SCHEMA,
            )
            self._has_basis_col = self._ensure_basis_column(create=create)
        self._connection_finalizer = sqlite_connection_finalizer(self, self._conn, lock=self._lock)
        register_workspace_store(self, self._workspace_ref)

    def _ensure_basis_column(self, *, create: bool) -> bool:
        if self._basis_column_present():
            return True
        if not create:
            return False
        with immediate_transaction(self._conn):
            # Checked again under the write lock: another opener may have added it.
            if not self._basis_column_present():
                self._conn.execute(
                    "ALTER TABLE review_approvals ADD COLUMN approved_basis_json TEXT"
                )
        return True

    def _basis_column_present(self) -> bool:
        rows = self._conn.execute("PRAGMA table_info(review_approvals)").fetchall()
        return any(str(r["name"]) == "approved_basis_json" for r in rows)

    def close(self) -> None:
        with self._lock:
            close_sqlite_connection(self._conn, self._connection_finalizer)

    def get(self, share_id: str) -> StoredApprovalRow | None:
        with store_access(self._workspace_ref, self._lock):
            if not self._has_basis_col:
                self._has_basis_col = self._ensure_basis_column(create=False)
            sql = _SQL_GET if self._has_basis_col else _SQL_GET_NO_BASIS
            row = self._conn.execute(sql, (share_id,)).fetchone()
            return _row_from_sqlite(row, has_basis_col=self._has_basis_col)

    def list_active(self) -> list[StoredApprovalRow]:
        with store_access(self._workspace_ref, self._lock):
            if not self._has_basis_col:
                self._has_basis_col = self._ensure_basis_column(create=False)
            sql = _SQL_LIST_ACTIVE if self._has_basis_col else _SQL_LIST_ACTIVE_NO_BASIS
            rows = self._conn.execute(sql).fetchall()
            out: list[StoredApprovalRow] = []
            for row in rows:
                parsed = _row_from_sqlite(row, has_basis_col=self._has_basis_col)
                if parsed is not None:
                    out.append(parsed)
            return out

    def list_all_stamps(self) -> list[tuple[str, str, str | None, str]]:
        """Lightweight metadata tuples for cross-process change detection."""
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(
                """
                SELECT share_id, approved_at, revoked_at, approved_audio_digest
                FROM review_approvals
                ORDER BY share_id ASC
                """
            ).fetchall()
            return [
                (
                    str(r["share_id"]),
                    str(r["approved_at"]),
                    None if r["revoked_at"] is None else str(r["revoked_at"]),
                    str(r["approved_audio_digest"]),
                )
                for r in rows
            ]

    def upsert(
        self,
        *,
        share_id: str,
        reviewer_label: str,
        reviewer_role: str,
        approved_edit_head_id: str,
        approved_audio_digest: str,
        approved_at: str,
        approved_basis_json: str | None = None,
    ) -> StoredApprovalRow:
        with store_access(self._workspace_ref, self._lock):
            if not self._has_basis_col:
                self._has_basis_col = self._ensure_basis_column(create=True)
            with immediate_transaction(self._conn):
                self._conn.execute(
                    """
                    INSERT INTO review_approvals (
                      share_id, reviewer_label, reviewer_role,
                      approved_edit_head_id, approved_audio_digest,
                      approved_at, revoked_at, approved_basis_json
                    ) VALUES (?, ?, ?, ?, ?, ?, NULL, ?)
                    ON CONFLICT(share_id) DO UPDATE SET
                      reviewer_label = excluded.reviewer_label,
                      reviewer_role = excluded.reviewer_role,
                      approved_edit_head_id = excluded.approved_edit_head_id,
                      approved_audio_digest = excluded.approved_audio_digest,
                      approved_at = excluded.approved_at,
                      revoked_at = NULL,
                      approved_basis_json = excluded.approved_basis_json
                    """,
                    (
                        share_id,
                        reviewer_label,
                        reviewer_role,
                        approved_edit_head_id,
                        approved_audio_digest,
                        approved_at,
                        approved_basis_json,
                    ),
                )
            return StoredApprovalRow(
                share_id=share_id,
                reviewer_label=reviewer_label,
                reviewer_role=reviewer_role,
                approved_edit_head_id=approved_edit_head_id,
                approved_audio_digest=approved_audio_digest,
                approved_at=approved_at,
                revoked_at=None,
                approved_basis_json=approved_basis_json,
            )

    def revoke(self, *, share_id: str | None, revoked_at: str) -> int:
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            if share_id is not None:
                cur = self._conn.execute(
                    """
                    UPDATE review_approvals
                    SET revoked_at = ?
                    WHERE share_id = ? AND revoked_at IS NULL
                    """,
                    (revoked_at, share_id),
                )
            else:
                cur = self._conn.execute(
                    """
                    UPDATE review_approvals
                    SET revoked_at = ?
                    WHERE revoked_at IS NULL
                    """,
                    (revoked_at,),
                )
            return int(cur.rowcount or 0)

    def revoke_exact(self, pins: Sequence[Mapping[str, str]], *, revoked_at: str) -> int:
        """Revoke exactly these ``share_id`` + ``approved_at`` rows, or none of them."""
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            cleared = sum(
                self._conn.execute(
                    """
                    UPDATE review_approvals
                    SET revoked_at = ?
                    WHERE share_id = ? AND approved_at = ? AND revoked_at IS NULL
                    """,
                    (revoked_at, pin["share_id"], pin["approved_at"]),
                ).rowcount
                for pin in pins
            )
            if cleared != len(pins):
                raise approval_changed()
            return cleared


def approval_changed() -> CodedValueError:
    return CodedValueError(
        "An approval was cleared or given again after this was asked for.",
        code="review_approval_changed",
    )


def _row_from_sqlite(
    row: sqlite3.Row | None, *, has_basis_col: bool = True
) -> StoredApprovalRow | None:
    if row is None:
        return None
    raw_basis = row["approved_basis_json"] if has_basis_col else None
    return StoredApprovalRow(
        share_id=str(row["share_id"]),
        reviewer_label=str(row["reviewer_label"]),
        reviewer_role=str(row["reviewer_role"]),
        approved_edit_head_id=str(row["approved_edit_head_id"]),
        approved_audio_digest=str(row["approved_audio_digest"]),
        approved_at=str(row["approved_at"]),
        revoked_at=(None if row["revoked_at"] is None else str(row["revoked_at"])),
        approved_basis_json=(None if raw_basis is None else str(raw_basis)),
    )


def open_approval_store(
    project: EpisodeProject,
    *,
    create: bool = True,
    workspace_ref: WorkspaceRef | Path | None = None,
) -> ReviewApprovalStore | None:
    db_path = sync_db_path(project)
    ws_ref = workspace_ref or project_ref(project)
    try:
        return cached_store(
            db_path,
            kind="review_approvals",
            create=create,
            workspace_ref=ws_ref,
            factory=lambda: ReviewApprovalStore(db_path, create=create, workspace_ref=ws_ref),
        )
    except sqlite3.OperationalError:
        if not create and not db_path.is_file():
            return None
        raise
