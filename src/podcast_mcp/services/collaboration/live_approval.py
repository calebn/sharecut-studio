"""Live episode approval state stored in ``artifacts/session/sync.db``.

Each unpinned live review link has at most one active approval row keyed by its
opaque ``share_id`` (never by raw share token). Approvals never mutate
``EpisodeProject`` or the undo history stack; instead they record the server's
current ``edit_head_id`` and canonical audio-content digest so the first edit to
approved audio automatically flips status to ``changed_since_approved`` without
blocking the host, while comments, show notes, chapters, and preview rebuilds
leave approval intact.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import weakref
from collections.abc import Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review_shares import (
    SHARE_KIND_REVIEW,
    list_usable_shares,
)
from podcast_mcp.services.collaboration.share import lookup_share
from podcast_mcp.services.collaboration.share_capabilities import (
    ReviewRole,
    review_role_for_capabilities,
    share_id_of,
)
from podcast_mcp.services.session_sync import (
    cached_store,
    connect_session_db,
    get_hub,
    guest_display_name,
    sync_db_path,
)
from podcast_mcp.util.coded_error import (
    CodedPermissionError,
    CodedValueError,
    UnknownShareError,
)
from podcast_mcp.util.sqlite_open import close_sqlite_connection, sqlite_connection_finalizer
from podcast_mcp.util.sqlite_tx import immediate_transaction

ApprovalStatus = Literal["none", "approved", "changed_since_approved"]

REVIEW_APPROVAL_CHANGED_EVENT = "ReviewApprovalChanged"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS review_approvals (
  share_id TEXT PRIMARY KEY,
  reviewer_label TEXT NOT NULL,
  reviewer_role TEXT NOT NULL,
  approved_edit_head_id TEXT NOT NULL,
  approved_audio_digest TEXT NOT NULL,
  approved_at TEXT NOT NULL,
  revoked_at TEXT
);
"""

_APPROVE_ROLES = frozenset({ReviewRole.COMMENTER, ReviewRole.EDITOR})


@dataclass(frozen=True)
class StoredApprovalRow:
    share_id: str
    reviewer_label: str
    reviewer_role: str
    approved_edit_head_id: str
    approved_audio_digest: str
    approved_at: str
    revoked_at: str | None


def episode_audio_digest(project: EpisodeProject) -> str:
    """Deterministic SHA-256 digest of audio-affecting project layers.

    Excludes comments, replies, pending suggestions, transcript text, chapters,
    show notes/feed, social clips, render cache artifacts, and history entries so
    non-audio activity never invalidates a live approval, while any edit to heard
    audio (clips, tracks, gain/fader/mute, FX, envelopes, bleed alignment, sources)
    flips ``approved`` to ``changed_since_approved`` and Undo back to the approved
    audio state restores ``approved``.
    """
    sources = sorted(
        (
            {
                "id": src.id,
                "path": src.path,
                "offset_sec": src.offset_sec,
                "duration_sec": src.duration_sec,
                "sample_rate": src.sample_rate,
                "channels": src.channels,
            }
            for src in project.sources
        ),
        key=lambda item: str(item["id"]),
    )
    tracks = [
        {
            "id": tr.id,
            "role": tr.role.value,
            "media": tr.media.model_dump(mode="json") if tr.media is not None else None,
            "room_tone": tr.room_tone.model_dump(mode="json") if tr.room_tone is not None else None,
            "gate_fill": tr.gate_fill.model_dump(mode="json") if tr.gate_fill is not None else None,
            "gain_db": tr.gain_db,
            "fader_db": tr.fader_db,
            "muted": tr.muted,
            "debleed": tr.debleed.model_dump(mode="json") if tr.debleed is not None else None,
            "debleed_disabled": tr.debleed_disabled,
            "timeline_empty": tr.timeline_empty,
        }
        for tr in project.timeline.tracks
    ]
    clips = [clip.model_dump(mode="json") for clip in project.timeline.clips]
    payload = {
        "sources": sources,
        "timeline": {
            "duration_sec": project.timeline.duration_sec,
            "join_fade_max_ms": project.timeline.join_fade_max_ms,
            "tracks": tracks,
            "clips": clips,
        },
        "mix": project.mix.model_dump(mode="json"),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class ReviewApprovalStore:
    """Thread-safe SQLite store for ``review_approvals`` inside ``sync.db``."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = self._open()
        self._finalizer: (
            weakref.finalize[[sqlite3.Connection, AbstractContextManager[object] | None], object]
            | None
        ) = sqlite_connection_finalizer(self, self._conn, lock=self._lock)

    def _open(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = connect_session_db(self.path)
        try:
            conn.executescript(_SCHEMA)
            conn.commit()
        except Exception:
            conn.close()
            raise
        return conn

    def _ensure_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            conn = self._open()
            self._conn = conn
            self._finalizer = sqlite_connection_finalizer(self, conn, lock=self._lock)
        return self._conn

    def _reset_on_error(self) -> None:
        conn = self._conn
        finalizer = self._finalizer
        self._conn = None
        self._finalizer = None
        if conn is not None:
            if finalizer is not None:
                close_sqlite_connection(conn, finalizer)
            else:
                conn.close()

    def close(self) -> None:
        with self._lock:
            self._reset_on_error()

    def get(self, share_id: str) -> StoredApprovalRow | None:
        with self._lock:
            conn = self._ensure_conn()
            row = conn.execute(
                """
                SELECT share_id, reviewer_label, reviewer_role,
                       approved_edit_head_id, approved_audio_digest,
                       approved_at, revoked_at
                FROM review_approvals
                WHERE share_id = ?
                """,
                (share_id,),
            ).fetchone()
            return _row_from_sqlite(row)

    def list_active(self) -> list[StoredApprovalRow]:
        with self._lock:
            conn = self._ensure_conn()
            rows = conn.execute(
                """
                SELECT share_id, reviewer_label, reviewer_role,
                       approved_edit_head_id, approved_audio_digest,
                       approved_at, revoked_at
                FROM review_approvals
                WHERE revoked_at IS NULL
                ORDER BY approved_at DESC, share_id ASC
                """
            ).fetchall()
            out: list[StoredApprovalRow] = []
            for row in rows:
                parsed = _row_from_sqlite(row)
                if parsed is not None:
                    out.append(parsed)
            return out

    def upsert(
        self,
        *,
        share_id: str,
        reviewer_label: str,
        reviewer_role: str,
        approved_edit_head_id: str,
        approved_audio_digest: str,
        approved_at: str,
    ) -> StoredApprovalRow:
        with self._lock:
            conn = self._ensure_conn()
            try:
                with immediate_transaction(conn):
                    conn.execute(
                        """
                        INSERT INTO review_approvals (
                          share_id, reviewer_label, reviewer_role,
                          approved_edit_head_id, approved_audio_digest,
                          approved_at, revoked_at
                        ) VALUES (?, ?, ?, ?, ?, ?, NULL)
                        ON CONFLICT(share_id) DO UPDATE SET
                          reviewer_label = excluded.reviewer_label,
                          reviewer_role = excluded.reviewer_role,
                          approved_edit_head_id = excluded.approved_edit_head_id,
                          approved_audio_digest = excluded.approved_audio_digest,
                          approved_at = excluded.approved_at,
                          revoked_at = NULL
                        """,
                        (
                            share_id,
                            reviewer_label,
                            reviewer_role,
                            approved_edit_head_id,
                            approved_audio_digest,
                            approved_at,
                        ),
                    )
            except Exception:
                self._reset_on_error()
                raise
            return StoredApprovalRow(
                share_id=share_id,
                reviewer_label=reviewer_label,
                reviewer_role=reviewer_role,
                approved_edit_head_id=approved_edit_head_id,
                approved_audio_digest=approved_audio_digest,
                approved_at=approved_at,
                revoked_at=None,
            )

    def revoke(self, *, share_id: str | None, revoked_at: str) -> int:
        with self._lock:
            conn = self._ensure_conn()
            try:
                with immediate_transaction(conn):
                    if share_id is not None:
                        cur = conn.execute(
                            """
                            UPDATE review_approvals
                            SET revoked_at = ?
                            WHERE share_id = ? AND revoked_at IS NULL
                            """,
                            (revoked_at, share_id),
                        )
                    else:
                        cur = conn.execute(
                            """
                            UPDATE review_approvals
                            SET revoked_at = ?
                            WHERE revoked_at IS NULL
                            """,
                            (revoked_at,),
                        )
                    return int(cur.rowcount or 0)
            except Exception:
                self._reset_on_error()
                raise


def _row_from_sqlite(row: sqlite3.Row | None) -> StoredApprovalRow | None:
    if row is None:
        return None
    return StoredApprovalRow(
        share_id=str(row["share_id"]),
        reviewer_label=str(row["reviewer_label"]),
        reviewer_role=str(row["reviewer_role"]),
        approved_edit_head_id=str(row["approved_edit_head_id"]),
        approved_audio_digest=str(row["approved_audio_digest"]),
        approved_at=str(row["approved_at"]),
        revoked_at=(None if row["revoked_at"] is None else str(row["revoked_at"])),
    )


def _store_for(project: EpisodeProject) -> ReviewApprovalStore:
    store = cached_store(
        sync_db_path(project),
        kind="review_approvals",
        factory=lambda: ReviewApprovalStore(sync_db_path(project)),
    )
    assert store is not None
    return store


def _store_if_exists(project: EpisodeProject) -> ReviewApprovalStore | None:
    if not sync_db_path(project).exists():
        return None
    return _store_for(project)


def _row_status(
    row: StoredApprovalRow, current_digest: str
) -> Literal["approved", "changed_since_approved"]:
    if row.approved_audio_digest == current_digest:
        return "approved"
    return "changed_since_approved"


def _row_payload(row: StoredApprovalRow, current_digest: str) -> dict[str, Any]:
    return {
        "share_id": row.share_id,
        "reviewer_label": row.reviewer_label,
        "reviewer_role": row.reviewer_role,
        "status": _row_status(row, current_digest),
        "approved_edit_head_id": row.approved_edit_head_id,
        "approved_at": row.approved_at,
    }


def _require_live_review_share(
    token: str, *, require_write: bool
) -> tuple[Mapping[str, Any], ProjectWorkspace, ReviewRole, str]:
    try:
        row = lookup_share(token, kind=SHARE_KIND_REVIEW)
    except KeyError as exc:
        raise UnknownShareError("invalid or revoked share token", code="share_not_found") from exc
    caps = row.get("capabilities")
    role = review_role_for_capabilities(list(caps) if isinstance(caps, (list, tuple)) else None)
    if role is None:
        raise CodedPermissionError(
            "Live approval is available only on review links.",
            code="live_approval_unavailable",
        )
    if not row.get("follow_latest"):
        raise CodedValueError(
            "Pinned review links do not support live approval.",
            code="live_approval_pinned_link",
        )
    if require_write and role not in _APPROVE_ROLES:
        raise CodedPermissionError(
            "Only Commenter and Editor review links can approve an episode.",
            code="share_capability_required",
        )
    share_id = share_id_of(row)
    workspace_raw = row.get("project_workspace")
    if not workspace_raw:
        raise UnknownShareError("invalid or revoked share token", code="share_not_found")
    ws = ProjectWorkspace.open(Path(str(workspace_raw)))
    return row, ws, role, share_id


def _publish_approval_changed(ws: ProjectWorkspace, *, at: str) -> None:
    session_key = str(ws.project.workspace_path().resolve())
    get_hub().publish(
        session_key,
        {
            "type": REVIEW_APPROVAL_CHANGED_EVENT,
            "at": at,
        },
    )


def _usable_share_ids(project: EpisodeProject) -> set[str] | None:
    try:
        rows = list_usable_shares(project)
    except Exception:
        return None
    return {str(r["id"]) for r in rows if r.get("id")}


class LiveApprovalService:
    """Host and live-guest operations for episode live approval state."""

    @staticmethod
    def audio_digest(project: EpisodeProject) -> str:
        return episode_audio_digest(project)

    @staticmethod
    def host_status(ws: ProjectWorkspace) -> dict[str, Any]:
        project = ws.project
        current_head = project.history.edit_head_id()
        current_digest = episode_audio_digest(project)
        store = _store_if_exists(project)
        active_rows = store.list_active() if store is not None else []
        if active_rows:
            usable = _usable_share_ids(project)
            if usable is not None:
                active_rows = [r for r in active_rows if r.share_id in usable]
        items = [_row_payload(r, current_digest) for r in active_rows]
        approved_count = sum(1 for item in items if item["status"] == "approved")
        changed_count = sum(1 for item in items if item["status"] == "changed_since_approved")
        status: ApprovalStatus
        if not items:
            status = "none"
        elif changed_count > 0:
            status = "changed_since_approved"
        else:
            status = "approved"
        return {
            "status": status,
            "current_edit_head_id": current_head,
            "approved_count": approved_count,
            "changed_count": changed_count,
            "approvals": items,
        }

    @staticmethod
    def host_clear(ws: ProjectWorkspace, *, share_id: str | None = None) -> dict[str, Any]:
        target = (share_id or "").strip() or None
        now = datetime.now(UTC).isoformat()
        store = _store_if_exists(ws.project)
        cleared = store.revoke(share_id=target, revoked_at=now) if store is not None else 0
        if cleared > 0:
            _publish_approval_changed(ws, at=now)
        return {
            **LiveApprovalService.host_status(ws),
            "cleared": cleared,
        }

    @staticmethod
    def guest_status(token: str) -> dict[str, Any]:
        _row, ws, role, share_id = _require_live_review_share(token, require_write=False)
        project = ws.project
        current_head = project.history.edit_head_id()
        current_digest = episode_audio_digest(project)
        can_approve = role in _APPROVE_ROLES
        store = _store_if_exists(project)
        if not can_approve:
            active_rows = store.list_active() if store is not None else []
            if active_rows:
                usable = _usable_share_ids(project)
                if usable is not None:
                    active_rows = [r for r in active_rows if r.share_id in usable]
            if not active_rows:
                return {
                    "status": "none",
                    "can_approve": False,
                    "reviewer_role": role.value,
                    "reviewer_label": None,
                    "approved_edit_head_id": None,
                    "approved_at": None,
                    "current_edit_head_id": current_head,
                }
            statuses = [_row_status(r, current_digest) for r in active_rows]
            latest = active_rows[0]
            agg: ApprovalStatus = (
                "changed_since_approved" if "changed_since_approved" in statuses else "approved"
            )
            return {
                "status": agg,
                "can_approve": False,
                "reviewer_role": role.value,
                "reviewer_label": None,
                "approved_edit_head_id": latest.approved_edit_head_id,
                "approved_at": latest.approved_at,
                "current_edit_head_id": current_head,
            }
        stored = store.get(share_id) if store is not None else None
        if stored is None or stored.revoked_at is not None:
            return {
                "status": "none",
                "can_approve": True,
                "reviewer_role": role.value,
                "reviewer_label": None,
                "approved_edit_head_id": None,
                "approved_at": None,
                "current_edit_head_id": current_head,
            }
        return {
            "status": _row_status(stored, current_digest),
            "can_approve": True,
            "reviewer_role": role.value,
            "reviewer_label": stored.reviewer_label,
            "approved_edit_head_id": stored.approved_edit_head_id,
            "approved_at": stored.approved_at,
            "current_edit_head_id": current_head,
        }

    @staticmethod
    def guest_approve(token: str, *, reviewer_name: str = "") -> dict[str, Any]:
        _row, ws, role, share_id = _require_live_review_share(token, require_write=True)
        project = ws.project
        current_head = project.history.edit_head_id()
        current_digest = episode_audio_digest(project)
        label = guest_display_name(reviewer_name)
        now = datetime.now(UTC).isoformat()
        stored = _store_for(project).upsert(
            share_id=share_id,
            reviewer_label=label,
            reviewer_role=role.value,
            approved_edit_head_id=current_head,
            approved_audio_digest=current_digest,
            approved_at=now,
        )
        _publish_approval_changed(ws, at=now)
        return {
            "status": "approved",
            "can_approve": True,
            "reviewer_role": role.value,
            "reviewer_label": stored.reviewer_label,
            "approved_edit_head_id": stored.approved_edit_head_id,
            "approved_at": stored.approved_at,
            "current_edit_head_id": current_head,
        }

    @staticmethod
    def guest_clear(token: str) -> dict[str, Any]:
        _row, ws, role, share_id = _require_live_review_share(token, require_write=True)
        project = ws.project
        current_head = project.history.edit_head_id()
        now = datetime.now(UTC).isoformat()
        store = _store_if_exists(project)
        cleared = store.revoke(share_id=share_id, revoked_at=now) if store is not None else 0
        if cleared > 0:
            _publish_approval_changed(ws, at=now)
        return {
            "status": "none",
            "can_approve": True,
            "reviewer_role": role.value,
            "reviewer_label": None,
            "approved_edit_head_id": None,
            "approved_at": None,
            "current_edit_head_id": current_head,
        }
