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
from podcast_mcp.services.record.upload_direct import (
    verify_video_segment_key,
    video_segment_relpath,
)
from podcast_mcp.services.record.video_upload_caps import (
    VIDEO_MAX_ATTEMPTS,
    VIDEO_OPEN_EXPIRY_S,
    VIDEO_PARTICIPANT_MAX_ROWS,
    VIDEO_PARTICIPANT_PENDING_BYTES,
    VIDEO_PARTICIPANT_SESSION_BYTES,
    VIDEO_RUNG_ID_MAX_CHARS,
    VIDEO_SESSION_MAX_ROWS,
    VideoAttemptsExceededError,
    VideoQuotaExceededError,
    VideoSegmentConflictError,
    VideoStoreUnavailableError,
    VideoUploadNotAbortedError,
    check_video_declared,
    check_video_timing,
    parse_video_index,
    video_session_bytes,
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
  resumed_ns INTEGER NOT NULL DEFAULT 0,
  purge_owed INTEGER NOT NULL DEFAULT 0,
  land_attempts INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (session_id, take_index, participant_id, segment_index)
);
"""

_INDEXES = (
    "CREATE INDEX IF NOT EXISTS record_video_segments_state ON record_video_segments (state)",
    "CREATE INDEX IF NOT EXISTS record_video_segments_purge ON record_video_segments (purge_owed)",
)

_ADDED_COLUMNS = (
    ("resumed_ns", "INTEGER NOT NULL DEFAULT 0"),
    ("purge_owed", "INTEGER NOT NULL DEFAULT 0"),
    ("land_attempts", "INTEGER NOT NULL DEFAULT 0"),
)


def _add_missing_columns(conn: sqlite3.Connection) -> None:
    present = {str(row[1]) for row in conn.execute("PRAGMA table_info(record_video_segments)")}
    for name, definition in _ADDED_COLUMNS:
        if name not in present:
            conn.execute(f"ALTER TABLE record_video_segments ADD COLUMN {name} {definition}")
            if name == "resumed_ns":
                conn.execute("UPDATE record_video_segments SET resumed_ns = updated_ns")
    for statement in _INDEXES:
        conn.execute(statement)
    conn.commit()


_SHA256 = re.compile(r"[0-9a-f]{64}")
_RUNG = re.compile(r"[A-Za-z0-9_-]+")
_SELECT_SLOT = (
    "SELECT * FROM record_video_segments WHERE session_id = ? AND take_index = ? "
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
    FILE_MISSING = "file_missing"
    PROBE_UNREADABLE = "probe_unreadable"


_S = VideoSegmentState

_TRANSITIONS: dict[VideoSegmentState, frozenset[VideoSegmentState]] = {
    _S.OPEN: frozenset({_S.COMPLETING, _S.EXPIRED, _S.REFUSED, _S.DISCARDED}),
    _S.COMPLETING: frozenset({_S.UPLOADED, _S.OPEN, _S.FAILED, _S.REFUSED, _S.DISCARDED}),
    _S.UPLOADED: frozenset({_S.STAGED, _S.FAILED, _S.REFUSED, _S.DISCARDED}),
    _S.STAGED: frozenset({_S.LANDED, _S.LAND_FAILED, _S.FAILED, _S.REFUSED, _S.DISCARDED}),
    _S.LAND_FAILED: frozenset({_S.STAGED, _S.FAILED, _S.REFUSED, _S.DISCARDED}),
    _S.FAILED: frozenset({_S.REFUSED, _S.DISCARDED}),
    _S.EXPIRED: frozenset({_S.REFUSED, _S.DISCARDED}),
    _S.LANDED: frozenset(),
    _S.REFUSED: frozenset(),
    _S.DISCARDED: frozenset(),
}

_CLEARING_MOVES = frozenset({(_S.STAGED, _S.FAILED), (_S.LAND_FAILED, _S.FAILED)})
_WORK_STATES = (_S.OPEN, _S.COMPLETING, _S.UPLOADED, _S.STAGED, _S.LAND_FAILED)
_REPLACEABLE = frozenset({_S.OPEN, _S.FAILED, _S.EXPIRED})
_PURGE_STATES = frozenset({_S.REFUSED, _S.DISCARDED, _S.EXPIRED})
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
    resumed_ns: int
    purge_owed: bool
    land_attempts: int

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
        resumed_ns=int(raw["resumed_ns"]),
        purge_owed=bool(raw["purge_owed"]),
        land_attempts=int(raw["land_attempts"]),
    )


def _checked_key(key: VideoSegmentKey) -> VideoSegmentKey:
    return VideoSegmentKey(
        parse_session_id(key.session_id),
        parse_video_index(key.take_index, name="take_index"),
        parse_participant_id(key.participant_id),
        parse_video_index(key.segment_index, name="segment_index"),
    )


def _checked_sha(sha256: str) -> str:
    if not isinstance(sha256, str):
        raise RecordUploadError("invalid sha256")
    digest = sha256.strip().lower()
    if not _SHA256.fullmatch(digest):
        raise RecordUploadError("invalid sha256")
    return digest


def _checked_rung(rung_id: str) -> str:
    if not isinstance(rung_id, str):
        raise RecordUploadError("invalid rung_id")
    rung = rung_id.strip()
    if not rung or len(rung) > VIDEO_RUNG_ID_MAX_CHARS or not _RUNG.fullmatch(rung):
        raise RecordUploadError("invalid rung_id")
    return rung


def _checked_reason(reason: str | None) -> str | None:
    if reason is None:
        return None
    try:
        return VideoSegmentReason(reason).value
    except ValueError:
        raise RecordUploadError("invalid reason") from None


def _checked_state(state: str) -> VideoSegmentState:
    try:
        return VideoSegmentState(state)
    except ValueError:
        raise RecordUploadError("invalid state") from None


def _checked_upload_id(upload_id: object) -> str:
    if not isinstance(upload_id, str) or not upload_id.strip():
        raise RecordUploadError("invalid upload_id")
    return upload_id.strip()


def _checked_relpath(relpath: object, slot: VideoSegmentKey, digest: str) -> str | None:
    if relpath is None:
        return None
    expected = video_segment_relpath(
        slot.session_id, slot.participant_id, slot.take_index, slot.segment_index, digest
    )
    if relpath != expected:
        raise RecordUploadError("invalid relpath")
    return str(relpath)


def _checked_media_id(media_id: object) -> str | None:
    if media_id is None:
        return None
    if not isinstance(media_id, str):
        raise RecordUploadError("invalid media_id")
    return media_id.strip() or None


class VideoSegmentStore:
    def __init__(self, db_path: Path, *, workspace_ref: WorkspaceRef | Path | None = None) -> None:
        self.db_path = db_path
        with open_store_operation(db_path, workspace_ref) as admitted:
            self._workspace_ref = admitted
            db_path.parent.mkdir(parents=True, exist_ok=True)
            self._lock = threading.RLock()
            self._conn = connect_session_db(db_path, schema=_SCHEMA, migrate=_add_missing_columns)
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
        slot = _checked_key(key)
        with store_access(self._workspace_ref, self._lock):
            return self._fetch(slot)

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
        aborted_upload_id: str | None = None,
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
            same = (
                existing is not None
                and existing.sha256 == digest
                and existing.declared_bytes == declared
            )
            if existing is not None and same and existing.state not in {_S.FAILED, _S.EXPIRED}:
                if existing.state is _S.OPEN:
                    self._conn.execute(
                        "UPDATE record_video_segments SET start_session_sec = ?, "
                        "duration_sec = ?, rung_id = ?, resumed_ns = ?, updated_ns = ? "
                        "WHERE session_id = ? AND take_index = ? AND participant_id = ? "
                        "AND segment_index = ?",
                        (start, duration, rung, now, now, *slot),
                    )
                    existing = self._fetch(slot)
                    assert existing is not None
                return ReserveResult(existing, False)
            if existing is not None and not same and existing.state not in _REPLACEABLE:
                raise VideoSegmentConflictError("video segment already uploaded with other bytes")
            if (
                existing is not None
                and existing.state is _S.FAILED
                and existing.attempts >= VIDEO_MAX_ATTEMPTS
            ):
                raise VideoAttemptsExceededError("video segment failed too many times")
            if existing is not None and existing.purge_owed:
                raise VideoStoreUnavailableError(
                    "video segment purge is still waiting", purge_owed=True
                )
            if existing is None:
                self._check_row_caps(slot)
            self._check_quota(slot, declared)
            if (
                existing is not None
                and existing.state in {_S.OPEN, _S.FAILED}
                and existing.upload_id is not None
                and existing.upload_id != aborted_upload_id
            ):
                raise VideoUploadNotAbortedError(existing)
            if existing is None:
                self._conn.execute(
                    "INSERT INTO record_video_segments (session_id, take_index, participant_id, "
                    "segment_index, sha256, declared_bytes, object_key, start_session_sec, "
                    "duration_sec, rung_id, state, created_ns, updated_ns, resumed_ns) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?)",
                    (*slot, digest, declared, object_key, start, duration, rung, now, now, now),
                )
            else:
                self._conn.execute(
                    "UPDATE record_video_segments SET sha256 = ?, declared_bytes = ?, "
                    "object_key = ?, upload_id = NULL, start_session_sec = ?, duration_sec = ?, "
                    "rung_id = ?, state = 'open', reason = NULL, retry_after_ns = 0, "
                    "probe_json = NULL, relpath = NULL, media_id = NULL, acked_ns = NULL, "
                    "landed_ns = NULL, land_attempts = 0, resumed_ns = ?, "
                    "updated_ns = ? WHERE session_id = ? AND take_index = ? "
                    "AND participant_id = ? AND segment_index = ?",
                    (digest, declared, object_key, start, duration, rung, now, now, *slot),
                )
            created = self._fetch(slot)
            assert created is not None
            return ReserveResult(created, True, existing)

    def _check_row_caps(self, slot: VideoSegmentKey) -> None:
        own = self._total(
            "SELECT COUNT(*) AS total FROM record_video_segments "
            "WHERE session_id = ? AND participant_id = ?",
            (slot.session_id, slot.participant_id),
        )
        everyone = self._total(
            "SELECT COUNT(*) AS total FROM record_video_segments WHERE session_id = ?",
            (slot.session_id,),
        )
        if own >= VIDEO_PARTICIPANT_MAX_ROWS or everyone >= VIDEO_SESSION_MAX_ROWS:
            raise VideoQuotaExceededError("video upload quota exceeded")

    def _check_quota(self, slot: VideoSegmentKey, declared: int) -> None:
        usage = self._usage(slot.session_id, slot.participant_id, slot)
        if usage.participant_pending_bytes + declared > VIDEO_PARTICIPANT_PENDING_BYTES:
            raise VideoQuotaExceededError("video upload quota exceeded")
        if usage.participant_live_bytes + declared > VIDEO_PARTICIPANT_SESSION_BYTES:
            raise VideoQuotaExceededError("video upload quota exceeded")
        if usage.session_live_bytes + declared > video_session_bytes():
            raise VideoQuotaExceededError("video upload quota exceeded")

    def set_upload_id(
        self,
        key: VideoSegmentKey,
        sha256: str,
        upload_id: str,
        *,
        expected: str | None = None,
    ) -> TransitionResult:
        slot = _checked_key(key)
        digest = _checked_sha(sha256)
        clean_id = _checked_upload_id(upload_id)
        old_id = None if expected is None else _checked_upload_id(expected)
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            cur = self._conn.execute(
                "UPDATE record_video_segments SET upload_id = ?, updated_ns = ? "
                "WHERE session_id = ? AND take_index = ? AND participant_id = ? "
                "AND segment_index = ? AND sha256 = ? AND state = 'open' AND upload_id IS ?",
                (clean_id, time.time_ns(), *slot, digest, old_id),
            )
            return TransitionResult(self._fetch(slot), cur.rowcount == 1)

    def transition(
        self,
        key: VideoSegmentKey,
        sha256: str,
        from_state: VideoSegmentState,
        to_state: VideoSegmentState,
        *,
        reason: VideoSegmentReason | str | None = None,
        probe_json: str | None = None,
        relpath: str | None = None,
        media_id: str | None = None,
        now_ns: int | None = None,
        upload_id: str | None = None,
    ) -> TransitionResult:
        slot = _checked_key(key)
        digest = _checked_sha(sha256)
        source = _checked_state(from_state)
        target = _checked_state(to_state)
        reason_text = _checked_reason(reason)
        path = _checked_relpath(relpath, slot, digest)
        media = _checked_media_id(media_id)
        now = time.time_ns() if now_ns is None else now_ns
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            current = self._fetch(slot)
            if (
                current is None
                or current.sha256 != digest
                or current.state != source
                or (upload_id is not None and current.upload_id != upload_id)
                or target not in _TRANSITIONS[source]
            ):
                return TransitionResult(current, False)
            if target is _S.STAGED and not (path or current.relpath):
                return TransitionResult(current, False)
            if target is _S.LANDED and not (media or current.media_id):
                return TransitionResult(current, False)
            clearing = (source, target) in _CLEARING_MOVES
            self._conn.execute(
                "UPDATE record_video_segments SET state = ?, reason = ?, retry_after_ns = 0, "
                "attempts = attempts + ?, land_attempts = land_attempts + ?, "
                "probe_json = CASE WHEN ? THEN NULL ELSE COALESCE(?, probe_json) END, "
                "relpath = CASE WHEN ? THEN NULL ELSE COALESCE(?, relpath) END, "
                "media_id = COALESCE(?, media_id), "
                "purge_owed = CASE WHEN ? THEN 1 ELSE purge_owed END, updated_ns = ?, "
                "acked_ns = CASE WHEN ? THEN NULL WHEN ? THEN COALESCE(acked_ns, ?) "
                "ELSE acked_ns END, "
                "landed_ns = CASE WHEN ? THEN ? ELSE landed_ns END "
                "WHERE session_id = ? AND take_index = ? AND participant_id = ? "
                "AND segment_index = ? AND sha256 = ? AND state = ?",
                (
                    target.value,
                    reason_text,
                    1 if target is _S.FAILED else 0,
                    1 if target is _S.LAND_FAILED else 0,
                    clearing,
                    probe_json,
                    clearing,
                    path,
                    media,
                    target in _PURGE_STATES,
                    now,
                    clearing,
                    target is _S.STAGED,
                    now,
                    target is _S.LANDED,
                    now,
                    *slot,
                    digest,
                    source.value,
                ),
            )
            return TransitionResult(self._fetch(slot), True)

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
        slot = _checked_key(key)
        digest = _checked_sha(sha256)
        wanted = _checked_state(state)
        reason_text = _checked_reason(reason)
        if reason_text is None:
            raise RecordUploadError("invalid reason")
        now = time.time_ns() if now_ns is None else now_ns
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            current = self._fetch(slot)
            if (
                current is None
                or current.sha256 != digest
                or current.state != wanted
                or wanted not in _WORK_STATES
            ):
                return TransitionResult(current, False)
            self._conn.execute(
                "UPDATE record_video_segments SET reason = ?, retry_after_ns = ?, updated_ns = ? "
                "WHERE session_id = ? AND take_index = ? AND participant_id = ? "
                "AND segment_index = ? AND sha256 = ? AND state = ?",
                (reason_text, retry_after_ns, now, *slot, digest, wanted.value),
            )
            return TransitionResult(self._fetch(slot), True)

    def rows_for_participant(self, session_id: str, participant_id: str) -> list[VideoSegmentRow]:
        sid = parse_session_id(session_id)
        pid = parse_participant_id(participant_id)
        with store_access(self._workspace_ref, self._lock):
            raw = self._conn.execute(
                "SELECT * FROM record_video_segments WHERE session_id = ? AND participant_id = ? "
                "ORDER BY take_index, segment_index",
                (sid, pid),
            ).fetchall()
        return [_row(item) for item in raw]

    def non_terminal_rows(self, session_id: str | None = None) -> list[VideoSegmentRow]:
        sid = None if session_id is None else parse_session_id(session_id)
        with store_access(self._workspace_ref, self._lock):
            if sid is None:
                raw = self._conn.execute(_SELECT_WORK).fetchall()
            else:
                raw = self._conn.execute(_SELECT_WORK_IN_SESSION, (sid,)).fetchall()
        return [_row(item) for item in raw]

    def mark_take_discarded(
        self, session_id: str, take_index: int, *, now_ns: int | None = None
    ) -> int:
        sid = parse_session_id(session_id)
        take = parse_video_index(take_index, name="take_index")
        now = time.time_ns() if now_ns is None else now_ns
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            cur = self._conn.execute(
                "UPDATE record_video_segments SET state = 'discarded', reason = NULL, "
                "retry_after_ns = 0, updated_ns = ?, "
                "purge_owed = CASE WHEN state = 'landed' THEN purge_owed ELSE 1 END WHERE session_id = ? AND take_index = ? "
                "AND state NOT IN ('discarded', 'refused')",
                (now, sid, take),
            )
        return int(cur.rowcount)

    def rows_owing_purge(self, session_id: str | None = None) -> list[VideoSegmentRow]:
        sid = None if session_id is None else parse_session_id(session_id)
        with store_access(self._workspace_ref, self._lock):
            raw = self._conn.execute(
                "SELECT * FROM record_video_segments WHERE purge_owed = 1 "
                "AND (? IS NULL OR session_id = ?) "
                "ORDER BY session_id, take_index, participant_id, segment_index",
                (sid, sid),
            ).fetchall()
        return [_row(item) for item in raw]

    def mark_purged(
        self, key: VideoSegmentKey, sha256: str, state: VideoSegmentState
    ) -> TransitionResult:
        slot = _checked_key(key)
        digest = _checked_sha(sha256)
        wanted = _checked_state(state)
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            cur = self._conn.execute(
                "UPDATE record_video_segments SET purge_owed = 0 "
                "WHERE session_id = ? AND take_index = ? AND participant_id = ? "
                "AND segment_index = ? AND sha256 = ? AND state = ? AND purge_owed = 1",
                (*slot, digest, wanted.value),
            )
            return TransitionResult(self._fetch(slot), cur.rowcount == 1)

    def owe_purge(self, key: VideoSegmentKey, sha256: str) -> bool:
        slot = _checked_key(key)
        digest = _checked_sha(sha256)
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            cur = self._conn.execute(
                "UPDATE record_video_segments SET purge_owed = 1 "
                "WHERE session_id = ? AND take_index = ? AND participant_id = ? "
                "AND segment_index = ? AND sha256 = ? "
                "AND state IN ('refused', 'discarded', 'expired')",
                (*slot, digest),
            )
        return cur.rowcount == 1

    def expire_open(
        self,
        *,
        now_ns: int | None = None,
        max_age_s: int = VIDEO_OPEN_EXPIRY_S,
        key: VideoSegmentKey | None = None,
    ) -> list[VideoSegmentRow]:
        now = time.time_ns() if now_ns is None else now_ns
        cutoff = now - max_age_s * 10**9
        slot = None if key is None else _checked_key(key)
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            if slot is None:
                raw = self._conn.execute(
                    "SELECT * FROM record_video_segments WHERE state = 'open' "
                    "AND resumed_ns < ? "
                    "ORDER BY session_id, take_index, participant_id, segment_index",
                    (cutoff,),
                ).fetchall()
            else:
                raw = self._conn.execute(
                    _SELECT_SLOT + " AND state = 'open' AND resumed_ns < ?", (*slot, cutoff)
                ).fetchall()
            expired = [_row(item) for item in raw]
            for row in expired:
                self._conn.execute(
                    "UPDATE record_video_segments SET state = 'expired', reason = NULL, "
                    "purge_owed = 1, updated_ns = ? WHERE session_id = ? AND take_index = ? "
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
