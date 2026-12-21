from __future__ import annotations

import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import NamedTuple

from podcast_mcp.services.record.upload import (
    RecordUploadError,
    parse_participant_id,
    parse_session_id,
)
from podcast_mcp.services.record.upload_direct import verify_video_segment_key
from podcast_mcp.services.record.video_upload_caps import (
    VIDEO_MAX_ATTEMPTS,
    VIDEO_OPEN_EXPIRY_S,
    VIDEO_PARTICIPANT_PENDING_BYTES,
    VIDEO_PARTICIPANT_SESSION_BYTES,
    VIDEO_RUNG_ID_MAX_CHARS,
    VIDEO_SESSION_BYTES,
    VideoAttemptsExceededError,
    VideoQuotaExceededError,
    VideoSegmentConflictError,
    check_video_declared,
    check_video_timing,
    parse_video_index,
)
from podcast_mcp.services.session_sync import (
    cached_store,
    connect_session_db,
    open_store_operation,
    register_workspace_store,
    store_access,
)
from podcast_mcp.util.sqlite_open import close_sqlite_connection, sqlite_connection_finalizer
from podcast_mcp.util.sqlite_tx import immediate_transaction
from podcast_mcp.util.workspace_admission import WorkspaceRef

_SCHEMA = """
CREATE TABLE IF NOT EXISTS record_video_segments (
  session_id TEXT NOT NULL,
  take_index INTEGER NOT NULL,
  participant_id TEXT NOT NULL,
  segment_index INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  declared_bytes INTEGER NOT NULL,
  object_key TEXT NOT NULL,
  upload_id TEXT,
  start_session_sec REAL NOT NULL,
  duration_sec REAL NOT NULL,
  rung_id TEXT NOT NULL,
  state TEXT NOT NULL,
  reason TEXT,
  attempts INTEGER NOT NULL DEFAULT 0,
  retry_after_ns INTEGER NOT NULL DEFAULT 0,
  probe_json TEXT,
  relpath TEXT,
  media_id TEXT,
  created_ns INTEGER NOT NULL,
  updated_ns INTEGER NOT NULL,
  acked_ns INTEGER,
  landed_ns INTEGER,
  PRIMARY KEY (session_id, take_index, participant_id, segment_index)
);
"""

_SHA256 = re.compile(r"[0-9a-f]{64}")
_RUNG = re.compile(r"[A-Za-z0-9_-]+")
_SELECT_SLOT = (
    "SELECT * FROM record_video_segments WHERE session_id = ? AND take_index = ? "
    "AND participant_id = ? AND segment_index = ?"
)
_TOUCH_OPEN = (
    "UPDATE record_video_segments SET updated_ns = ? WHERE session_id = ? AND take_index = ? "
    "AND participant_id = ? AND segment_index = ?"
)
_SUM_PENDING = (
    "SELECT COALESCE(SUM(declared_bytes), 0) AS total FROM record_video_segments "
    "WHERE session_id = ? AND participant_id = ? "
    "AND state IN ('open', 'completing', 'uploaded') "
    "AND NOT (session_id = ? AND take_index = ? AND participant_id = ? AND segment_index = ?)"
)
_SUM_PARTICIPANT_LIVE = (
    "SELECT COALESCE(SUM(declared_bytes), 0) AS total FROM record_video_segments "
    "WHERE session_id = ? AND participant_id = ? "
    "AND state IN ('open', 'completing', 'uploaded', 'staged', 'land_failed', 'landed') "
    "AND NOT (session_id = ? AND take_index = ? AND participant_id = ? AND segment_index = ?)"
)
_SUM_SESSION_LIVE = (
    "SELECT COALESCE(SUM(declared_bytes), 0) AS total FROM record_video_segments "
    "WHERE session_id = ? "
    "AND state IN ('open', 'completing', 'uploaded', 'staged', 'land_failed', 'landed') "
    "AND NOT (session_id = ? AND take_index = ? AND participant_id = ? AND segment_index = ?)"
)
_SELECT_WORK = (
    "SELECT * FROM record_video_segments "
    "WHERE state IN ('open', 'completing', 'uploaded', 'staged', 'land_failed') "
    "ORDER BY session_id, take_index, participant_id, segment_index"
)
_SELECT_WORK_IN_SESSION = (
    "SELECT * FROM record_video_segments "
    "WHERE state IN ('open', 'completing', 'uploaded', 'staged', 'land_failed') "
    "AND session_id = ? ORDER BY session_id, take_index, participant_id, segment_index"
)


class VideoSegmentState(StrEnum):
    OPEN = "open"
    COMPLETING = "completing"
    UPLOADED = "uploaded"
    STAGED = "staged"
    LANDED = "landed"
    FAILED = "failed"
    LAND_FAILED = "land_failed"
    REFUSED = "refused"
    DISCARDED = "discarded"
    EXPIRED = "expired"


class VideoSegmentReason(StrEnum):
    TAKE_OPEN = "take_open"
    WAITING_AUDIO = "waiting_audio"
    DISK_FULL = "disk_full"
    PROBE_TOOL_MISSING = "probe_tool_missing"
    STORE_UNREACHABLE = "store_unreachable"
    PROJECT_BUSY = "project_busy"
    SHA256_MISMATCH = "sha256_mismatch"
    OBJECT_REJECTED = "object_rejected"
    NOT_VIDEO = "not_video"
    SEGMENT_OVERLAP = "segment_overlap"
    SEGMENT_CONFLICT = "segment_conflict"
    PROJECT_REFUSED = "project_refused"
    CONSENT_WITHDRAWN = "consent_withdrawn"
    PERSON_REMOVED = "person_removed"
    NOT_RECORDED_ROLE = "not_recorded_role"


_S = VideoSegmentState

_TRANSITIONS: dict[VideoSegmentState, frozenset[VideoSegmentState]] = {
    _S.OPEN: frozenset({_S.COMPLETING, _S.EXPIRED, _S.REFUSED, _S.DISCARDED}),
    _S.COMPLETING: frozenset({_S.UPLOADED, _S.OPEN, _S.REFUSED, _S.DISCARDED}),
    _S.UPLOADED: frozenset({_S.STAGED, _S.FAILED, _S.REFUSED, _S.DISCARDED}),
    _S.STAGED: frozenset({_S.LANDED, _S.LAND_FAILED, _S.REFUSED, _S.DISCARDED}),
    _S.LAND_FAILED: frozenset({_S.STAGED, _S.REFUSED, _S.DISCARDED}),
    _S.FAILED: frozenset({_S.OPEN, _S.REFUSED, _S.DISCARDED}),
    _S.EXPIRED: frozenset({_S.OPEN, _S.REFUSED, _S.DISCARDED}),
    _S.LANDED: frozenset(),
    _S.REFUSED: frozenset(),
    _S.DISCARDED: frozenset(),
}

_WORK_STATES = (_S.OPEN, _S.COMPLETING, _S.UPLOADED, _S.STAGED, _S.LAND_FAILED)
_REPLACEABLE = frozenset({_S.OPEN, _S.FAILED, _S.EXPIRED})
_FILE_ACK_STATES = frozenset({_S.STAGED, _S.LAND_FAILED, _S.LANDED})


class VideoSegmentKey(NamedTuple):
    session_id: str
    take_index: int
    participant_id: str
    segment_index: int


_NO_SLOT = VideoSegmentKey("", -1, "", -1)


@dataclass(frozen=True)
class VideoSegmentRow:
    session_id: str
    take_index: int
    participant_id: str
    segment_index: int
    sha256: str
    declared_bytes: int
    object_key: str
    upload_id: str | None
    start_session_sec: float
    duration_sec: float
    rung_id: str
    state: VideoSegmentState
    reason: str | None
    attempts: int
    retry_after_ns: int
    probe_json: str | None
    relpath: str | None
    media_id: str | None
    created_ns: int
    updated_ns: int
    acked_ns: int | None
    landed_ns: int | None

    @property
    def key(self) -> VideoSegmentKey:
        return VideoSegmentKey(
            self.session_id, self.take_index, self.participant_id, self.segment_index
        )

    @property
    def file_ack(self) -> bool:
        return self.state in _FILE_ACK_STATES

    @property
    def landed(self) -> bool:
        return self.state is VideoSegmentState.LANDED

    @property
    def land_failed(self) -> bool:
        return self.state is VideoSegmentState.LAND_FAILED


@dataclass(frozen=True)
class ReserveResult:
    row: VideoSegmentRow
    created: bool
    replaced: VideoSegmentRow | None = None


@dataclass(frozen=True)
class TransitionResult:
    row: VideoSegmentRow | None
    applied: bool


@dataclass(frozen=True)
class VideoUsage:
    participant_pending_bytes: int
    participant_live_bytes: int
    session_live_bytes: int


def _row(raw: sqlite3.Row) -> VideoSegmentRow:
    return VideoSegmentRow(
        session_id=str(raw["session_id"]),
        take_index=int(raw["take_index"]),
        participant_id=str(raw["participant_id"]),
        segment_index=int(raw["segment_index"]),
        sha256=str(raw["sha256"]),
        declared_bytes=int(raw["declared_bytes"]),
        object_key=str(raw["object_key"]),
        upload_id=None if raw["upload_id"] is None else str(raw["upload_id"]),
        start_session_sec=float(raw["start_session_sec"]),
        duration_sec=float(raw["duration_sec"]),
        rung_id=str(raw["rung_id"]),
        state=VideoSegmentState(raw["state"]),
        reason=None if raw["reason"] is None else str(raw["reason"]),
        attempts=int(raw["attempts"]),
        retry_after_ns=int(raw["retry_after_ns"]),
        probe_json=None if raw["probe_json"] is None else str(raw["probe_json"]),
        relpath=None if raw["relpath"] is None else str(raw["relpath"]),
        media_id=None if raw["media_id"] is None else str(raw["media_id"]),
        created_ns=int(raw["created_ns"]),
        updated_ns=int(raw["updated_ns"]),
        acked_ns=None if raw["acked_ns"] is None else int(raw["acked_ns"]),
        landed_ns=None if raw["landed_ns"] is None else int(raw["landed_ns"]),
    )


def _checked_key(key: VideoSegmentKey) -> VideoSegmentKey:
    return VideoSegmentKey(
        parse_session_id(key.session_id),
        parse_video_index(key.take_index, name="take_index"),
        parse_participant_id(key.participant_id),
        parse_video_index(key.segment_index, name="segment_index"),
    )


def _checked_sha(sha256: str) -> str:
    digest = sha256.strip().lower() if isinstance(sha256, str) else ""
    if not _SHA256.fullmatch(digest):
        raise RecordUploadError("invalid sha256")
    return digest


def _checked_rung(rung_id: str) -> str:
    rung = rung_id.strip() if isinstance(rung_id, str) else ""
    if not rung or len(rung) > VIDEO_RUNG_ID_MAX_CHARS or not _RUNG.fullmatch(rung):
        raise RecordUploadError("invalid rung_id")
    return rung


class VideoSegmentStore:
    def __init__(self, db_path: Path, *, workspace_ref: WorkspaceRef | Path | None = None) -> None:
        self.db_path = db_path
        with open_store_operation(db_path, workspace_ref) as admitted:
            self._workspace_ref = admitted
            db_path.parent.mkdir(parents=True, exist_ok=True)
            self._lock = threading.RLock()
            self._conn = connect_session_db(db_path, schema=_SCHEMA)
            self._connection_finalizer = sqlite_connection_finalizer(
                self, self._conn, lock=self._lock
            )
        register_workspace_store(self, self._workspace_ref)

    def close(self) -> None:
        with self._lock:
            close_sqlite_connection(self._conn, self._connection_finalizer)

    def _fetch(self, key: VideoSegmentKey) -> VideoSegmentRow | None:
        raw = self._conn.execute(_SELECT_SLOT, tuple(key)).fetchone()
        return None if raw is None else _row(raw)

    def _total(self, sql: str, params: tuple[object, ...]) -> int:
        return int(self._conn.execute(sql, params).fetchone()["total"])

    def _usage(
        self, session_id: str, participant_id: str, skip: VideoSegmentKey | None
    ) -> VideoUsage:
        own = tuple(skip or _NO_SLOT)
        return VideoUsage(
            self._total(_SUM_PENDING, (session_id, participant_id, *own)),
            self._total(_SUM_PARTICIPANT_LIVE, (session_id, participant_id, *own)),
            self._total(_SUM_SESSION_LIVE, (session_id, *own)),
        )

    def usage(self, session_id: str, participant_id: str) -> VideoUsage:
        with store_access(self._workspace_ref, self._lock):
            return self._usage(
                parse_session_id(session_id), parse_participant_id(participant_id), None
            )

    def get(self, key: VideoSegmentKey) -> VideoSegmentRow | None:
        with store_access(self._workspace_ref, self._lock):
            return self._fetch(key)

    def reserve(
        self,
        key: VideoSegmentKey,
        *,
        sha256: str,
        declared_bytes: int,
        object_key: str,
        start_session_sec: float,
        duration_sec: float,
        rung_id: str,
        now_ns: int | None = None,
    ) -> ReserveResult:
        slot = _checked_key(key)
        digest = _checked_sha(sha256)
        declared = check_video_declared(declared_bytes)
        start, duration = check_video_timing(start_session_sec, duration_sec)
        rung = _checked_rung(rung_id)
        if not verify_video_segment_key(
            object_key,
            session_id=slot.session_id,
            participant_id=slot.participant_id,
            take_index=slot.take_index,
            segment_index=slot.segment_index,
            sha256=digest,
        ):
            raise RecordUploadError("invalid video segment object key")
        now = time.time_ns() if now_ns is None else now_ns
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            existing = self._fetch(slot)
            if existing is not None and existing.sha256 == digest:
                if existing.state not in {_S.FAILED, _S.EXPIRED}:
                    if existing.state is _S.OPEN:
                        self._conn.execute(_TOUCH_OPEN, (now, *slot))
                        existing = self._fetch(slot)
                        assert existing is not None
                    return ReserveResult(existing, False)
            elif existing is not None and existing.state not in _REPLACEABLE:
                raise VideoSegmentConflictError("video segment already uploaded with other bytes")
            if (
                existing is not None
                and existing.state is _S.FAILED
                and existing.attempts >= VIDEO_MAX_ATTEMPTS
            ):
                raise VideoAttemptsExceededError("video segment failed too many times")
            self._check_quota(slot, declared)
            if existing is None:
                self._conn.execute(
                    "INSERT INTO record_video_segments (session_id, take_index, participant_id, "
                    "segment_index, sha256, declared_bytes, object_key, start_session_sec, "
                    "duration_sec, rung_id, state, created_ns, updated_ns) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)",
                    (*slot, digest, declared, object_key, start, duration, rung, now, now),
                )
            else:
                self._conn.execute(
                    "UPDATE record_video_segments SET sha256 = ?, declared_bytes = ?, "
                    "object_key = ?, upload_id = NULL, start_session_sec = ?, duration_sec = ?, "
                    "rung_id = ?, state = 'open', reason = NULL, retry_after_ns = 0, "
                    "probe_json = NULL, relpath = NULL, media_id = NULL, updated_ns = ? "
                    "WHERE session_id = ? AND take_index = ? AND participant_id = ? "
                    "AND segment_index = ?",
                    (digest, declared, object_key, start, duration, rung, now, *slot),
                )
            created = self._fetch(slot)
            assert created is not None
            return ReserveResult(created, True, existing)

    def _check_quota(self, slot: VideoSegmentKey, declared: int) -> None:
        usage = self._usage(slot.session_id, slot.participant_id, slot)
        if usage.participant_pending_bytes + declared > VIDEO_PARTICIPANT_PENDING_BYTES:
            raise VideoQuotaExceededError("video upload quota exceeded")
        if usage.participant_live_bytes + declared > VIDEO_PARTICIPANT_SESSION_BYTES:
            raise VideoQuotaExceededError("video upload quota exceeded")
        if usage.session_live_bytes + declared > VIDEO_SESSION_BYTES:
            raise VideoQuotaExceededError("video upload quota exceeded")

    def set_upload_id(
        self, key: VideoSegmentKey, sha256: str, upload_id: str
    ) -> VideoSegmentRow | None:
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            self._conn.execute(
                "UPDATE record_video_segments SET upload_id = ?, updated_ns = ? "
                "WHERE session_id = ? AND take_index = ? AND participant_id = ? "
                "AND segment_index = ? AND sha256 = ? AND state = 'open' AND upload_id IS NULL",
                (upload_id, time.time_ns(), *key, sha256),
            )
            return self._fetch(key)

    def transition(
        self,
        key: VideoSegmentKey,
        sha256: str,
        from_state: VideoSegmentState,
        to_state: VideoSegmentState,
        *,
        reason: VideoSegmentReason | str | None = None,
        retry_after_ns: int = 0,
        probe_json: str | None = None,
        relpath: str | None = None,
        media_id: str | None = None,
        now_ns: int | None = None,
    ) -> TransitionResult:
        now = time.time_ns() if now_ns is None else now_ns
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            current = self._fetch(key)
            if (
                current is None
                or current.sha256 != sha256
                or current.state != from_state
                or to_state not in _TRANSITIONS[from_state]
            ):
                return TransitionResult(current, False)
            stored_path = relpath or current.relpath
            if to_state is _S.STAGED and not stored_path:
                return TransitionResult(current, False)
            self._conn.execute(
                "UPDATE record_video_segments SET state = ?, reason = ?, retry_after_ns = ?, "
                "attempts = attempts + ?, probe_json = COALESCE(?, probe_json), "
                "relpath = COALESCE(?, relpath), media_id = COALESCE(?, media_id), "
                "updated_ns = ?, acked_ns = CASE WHEN ? THEN COALESCE(acked_ns, ?) ELSE acked_ns END, "
                "landed_ns = CASE WHEN ? THEN ? ELSE landed_ns END "
                "WHERE session_id = ? AND take_index = ? AND participant_id = ? "
                "AND segment_index = ? AND sha256 = ? AND state = ?",
                (
                    to_state.value,
                    None if reason is None else str(reason),
                    retry_after_ns,
                    1 if to_state is _S.FAILED else 0,
                    probe_json,
                    relpath,
                    media_id,
                    now,
                    to_state is _S.STAGED,
                    now,
                    to_state is _S.LANDED,
                    now,
                    *key,
                    sha256,
                    from_state.value,
                ),
            )
            return TransitionResult(self._fetch(key), True)

    def defer(
        self,
        key: VideoSegmentKey,
        sha256: str,
        state: VideoSegmentState,
        *,
        reason: VideoSegmentReason | str,
        retry_after_ns: int,
        now_ns: int | None = None,
    ) -> TransitionResult:
        now = time.time_ns() if now_ns is None else now_ns
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            current = self._fetch(key)
            if (
                current is None
                or current.sha256 != sha256
                or current.state != state
                or state not in _WORK_STATES
            ):
                return TransitionResult(current, False)
            self._conn.execute(
                "UPDATE record_video_segments SET reason = ?, retry_after_ns = ?, updated_ns = ? "
                "WHERE session_id = ? AND take_index = ? AND participant_id = ? "
                "AND segment_index = ? AND sha256 = ? AND state = ?",
                (str(reason), retry_after_ns, now, *key, sha256, state.value),
            )
            return TransitionResult(self._fetch(key), True)

    def rows_for_participant(self, session_id: str, participant_id: str) -> list[VideoSegmentRow]:
        with store_access(self._workspace_ref, self._lock):
            raw = self._conn.execute(
                "SELECT * FROM record_video_segments WHERE session_id = ? AND participant_id = ? "
                "ORDER BY take_index, segment_index",
                (session_id, participant_id),
            ).fetchall()
        return [_row(item) for item in raw]

    def non_terminal_rows(self, session_id: str | None = None) -> list[VideoSegmentRow]:
        with store_access(self._workspace_ref, self._lock):
            if session_id is None:
                raw = self._conn.execute(_SELECT_WORK).fetchall()
            else:
                raw = self._conn.execute(_SELECT_WORK_IN_SESSION, (session_id,)).fetchall()
        return [_row(item) for item in raw]

    def mark_take_discarded(
        self, session_id: str, take_index: int, *, now_ns: int | None = None
    ) -> int:
        now = time.time_ns() if now_ns is None else now_ns
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            cur = self._conn.execute(
                "UPDATE record_video_segments SET state = 'discarded', reason = NULL, "
                "retry_after_ns = 0, updated_ns = ? WHERE session_id = ? AND take_index = ? "
                "AND state NOT IN ('discarded', 'refused')",
                (now, session_id, take_index),
            )
        return int(cur.rowcount)

    def expire_open(
        self, *, now_ns: int | None = None, max_age_s: int = VIDEO_OPEN_EXPIRY_S
    ) -> list[VideoSegmentRow]:
        now = time.time_ns() if now_ns is None else now_ns
        cutoff = now - max_age_s * 10**9
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            raw = self._conn.execute(
                "SELECT * FROM record_video_segments WHERE state = 'open' AND updated_ns < ? "
                "ORDER BY session_id, take_index, participant_id, segment_index",
                (cutoff,),
            ).fetchall()
            expired = [_row(item) for item in raw]
            for row in expired:
                self._conn.execute(
                    "UPDATE record_video_segments SET state = 'expired', reason = NULL, "
                    "updated_ns = ? WHERE session_id = ? AND take_index = ? "
                    "AND participant_id = ? AND segment_index = ? AND sha256 = ? "
                    "AND state = 'open'",
                    (now, *row.key, row.sha256),
                )
        return expired


def cached_video_segment_store(
    path: Path, *, workspace_ref: WorkspaceRef | Path | None = None
) -> VideoSegmentStore:
    store = cached_store(
        path,
        kind="record_video_segments",
        factory=lambda: VideoSegmentStore(path, workspace_ref=workspace_ref),
        workspace_ref=workspace_ref,
    )
    assert store is not None
    return store


__all__ = [
    "ReserveResult",
    "TransitionResult",
    "VideoSegmentKey",
    "VideoSegmentReason",
    "VideoSegmentRow",
    "VideoSegmentState",
    "VideoSegmentStore",
    "VideoUsage",
    "cached_video_segment_store",
]
