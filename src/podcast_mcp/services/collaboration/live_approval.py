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
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from typing_extensions import TypedDict

from podcast_mcp.engines.mute_regions import IgnoredWordRegions, mute_regions_payload
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review_shares import (
    SHARE_KIND_REVIEW,
    list_usable_shares,
)
from podcast_mcp.services.collaboration.share import (
    admitted_share_workspace,
    lookup_share,
    workspace_from_share_row,
)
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
    open_store_operation,
    register_workspace_store,
    store_access,
    sync_db_path,
)
from podcast_mcp.util.coded_error import (
    CodedPermissionError,
    CodedValueError,
    UnknownShareError,
)
from podcast_mcp.util.sqlite_open import close_sqlite_connection, sqlite_connection_finalizer
from podcast_mcp.util.sqlite_tx import immediate_transaction
from podcast_mcp.util.workspace_admission import WorkspaceRef, project_ref

ApprovalStatus = Literal["none", "approved", "changed_since_approved"]


class LiveApprovalItem(TypedDict):
    share_id: str
    reviewer_label: str
    reviewer_role: str
    status: Literal["approved", "changed_since_approved"]
    approved_edit_head_id: str
    approved_at: str


class HostLiveApprovalResult(TypedDict):
    status: ApprovalStatus
    current_edit_head_id: str
    approved_count: int
    changed_count: int
    approvals: list[LiveApprovalItem]


class HostLiveApprovalClearResult(HostLiveApprovalResult):
    cleared: int


class GuestLiveApprovalResult(TypedDict):
    status: ApprovalStatus
    can_approve: bool
    reviewer_role: str
    reviewer_label: str | None
    approved_edit_head_id: str | None
    approved_at: str | None
    current_edit_head_id: str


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
    ignored_lookup = IgnoredWordRegions(project)
    clips = [
        {
            **clip.model_dump(mode="json"),
            "ignored_words": mute_regions_payload(ignored_lookup.for_clip(clip)),
        }
        for clip in project.timeline.clips
    ]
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
        self._connection_finalizer = sqlite_connection_finalizer(self, self._conn, lock=self._lock)
        register_workspace_store(self, self._workspace_ref)

    def close(self) -> None:
        with self._lock:
            close_sqlite_connection(self._conn, self._connection_finalizer)

    def get(self, share_id: str) -> StoredApprovalRow | None:
        with store_access(self._workspace_ref, self._lock):
            row = self._conn.execute(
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
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(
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
    ) -> StoredApprovalRow:
        with store_access(self._workspace_ref, self._lock):
            with immediate_transaction(self._conn):
                self._conn.execute(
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


def _store_for(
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


def _row_status(
    row: StoredApprovalRow, current_digest: str
) -> Literal["approved", "changed_since_approved"]:
    if row.approved_audio_digest == current_digest:
        return "approved"
    return "changed_since_approved"


def _row_payload(row: StoredApprovalRow, current_digest: str) -> LiveApprovalItem:
    return {
        "share_id": row.share_id,
        "reviewer_label": row.reviewer_label,
        "reviewer_role": row.reviewer_role,
        "status": _row_status(row, current_digest),
        "approved_edit_head_id": row.approved_edit_head_id,
        "approved_at": row.approved_at,
    }


@contextmanager
def _open_live_review_share(
    token: str, *, require_write: bool
) -> Iterator[tuple[Mapping[str, object], ProjectWorkspace, ReviewRole, str, WorkspaceRef]]:
    """Validate live-review approval authz and fence the workspace against moves."""
    try:
        with admitted_share_workspace(token, kind=SHARE_KIND_REVIEW) as admitted:
            row = lookup_share(token, kind=SHARE_KIND_REVIEW)
            caps = row.get("capabilities")
            role = review_role_for_capabilities(
                list(caps) if isinstance(caps, (list, tuple)) else None
            )
            if row.get("deliver_listen") or role is None:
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
            ws = workspace_from_share_row(row)
            yield row, ws, role, share_id, admitted
    except KeyError as exc:
        raise UnknownShareError("invalid or revoked share token", code="share_not_found") from exc


def _publish_approval_changed(ws: ProjectWorkspace, *, at: str) -> None:
    session_key = str(ws.project.workspace_path().resolve())
    get_hub().publish(
        session_key,
        {
            "type": REVIEW_APPROVAL_CHANGED_EVENT,
            "at": at,
        },
    )


def _usable_live_review_share_ids(project: EpisodeProject) -> set[str]:
    """Return active, token-backed, unpinned live review share IDs (fail-closed)."""
    rows = list_usable_shares(project)
    return {
        str(r["id"])
        for r in rows
        if r.get("id") and r.get("token") and r.get("follow_latest") and not r.get("deliver_listen")
    }


class LiveApprovalService:
    """Host and live-guest operations for episode live approval state."""

    @staticmethod
    def audio_digest(project: EpisodeProject) -> str:
        return episode_audio_digest(project)

    @staticmethod
    def sync_fingerprint(
        project: EpisodeProject, *, workspace_ref: WorkspaceRef | Path | None = None
    ) -> str | None:
        """Compact read-only digest of stored approvals + usable live share IDs.

        Never creates ``sync.db``. Used by ``CrossProcessWatcher`` so open host and
        live guest tabs receive ``ReviewApprovalChanged`` when a share is revoked
        (including restorable Stop sharing) or restored, or when CLI/stdio MCP clears
        an approval from another process.
        """
        store = _store_for(project, create=False, workspace_ref=workspace_ref)
        if store is None:
            return None
        stamps = store.list_all_stamps()
        if not stamps:
            return None
        usable = sorted(_usable_live_review_share_ids(project))
        payload = json.dumps({"rows": stamps, "usable": usable}, separators=(",", ":")).encode(
            "utf-8"
        )
        return hashlib.sha256(payload).hexdigest()

    @staticmethod
    def host_status(ws: ProjectWorkspace) -> HostLiveApprovalResult:
        project = ws.project
        current_head = project.history.edit_head_id()
        current_digest = episode_audio_digest(project)
        store = _store_for(project, create=False)
        active_rows = store.list_active() if store is not None else []
        if active_rows:
            usable = _usable_live_review_share_ids(project)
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
    def host_clear(
        ws: ProjectWorkspace, *, share_id: str | None = None
    ) -> HostLiveApprovalClearResult:
        target = (share_id or "").strip() or None
        now = datetime.now(UTC).isoformat()
        store = _store_for(ws.project, create=False)
        cleared = store.revoke(share_id=target, revoked_at=now) if store is not None else 0
        if cleared > 0:
            _publish_approval_changed(ws, at=now)
        status = LiveApprovalService.host_status(ws)
        return {
            "status": status["status"],
            "current_edit_head_id": status["current_edit_head_id"],
            "approved_count": status["approved_count"],
            "changed_count": status["changed_count"],
            "approvals": status["approvals"],
            "cleared": cleared,
        }

    @staticmethod
    def guest_status(token: str) -> GuestLiveApprovalResult:
        with _open_live_review_share(token, require_write=False) as (
            _row,
            ws,
            role,
            share_id,
            admitted,
        ):
            project = ws.project
            current_head = project.history.edit_head_id()
            current_digest = episode_audio_digest(project)
            can_approve = role in _APPROVE_ROLES
            store = _store_for(project, create=False, workspace_ref=admitted)
            if not can_approve:
                active_rows = store.list_active() if store is not None else []
                if active_rows:
                    usable = _usable_live_review_share_ids(project)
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
    def guest_approve(token: str, *, reviewer_name: str = "") -> GuestLiveApprovalResult:
        with _open_live_review_share(token, require_write=True) as (
            _row,
            ws,
            role,
            share_id,
            admitted,
        ):
            project = ws.project
            current_head = project.history.edit_head_id()
            current_digest = episode_audio_digest(project)
            label = guest_display_name(reviewer_name)
            now = datetime.now(UTC).isoformat()
            store = _store_for(project, create=True, workspace_ref=admitted)
            assert store is not None
            stored = store.upsert(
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
    def guest_clear(token: str) -> GuestLiveApprovalResult:
        with _open_live_review_share(token, require_write=True) as (
            _row,
            ws,
            role,
            share_id,
            admitted,
        ):
            project = ws.project
            current_head = project.history.edit_head_id()
            now = datetime.now(UTC).isoformat()
            store = _store_for(project, create=False, workspace_ref=admitted)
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
