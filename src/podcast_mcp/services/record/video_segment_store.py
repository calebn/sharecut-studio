from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path

from podcast_mcp.services.record.upload import (
    RecordUploadError,
    parse_participant_id,
    parse_session_id,
)
from podcast_mcp.services.record.upload_direct import (
    PEER_VIDEO_ROOT,
    verify_video_segment_key,
)
from podcast_mcp.services.record.video_segment_rows import (
    ReserveResult,
    TransitionResult,
    VideoRefusalTotal,
    VideoSegmentKey,
    VideoSegmentRow,
    VideoSegmentTotal,
    VideoTotals,
    VideoUsage,
    checked_key,
    checked_media_id,
    checked_reason,
    checked_relpath,
    checked_rung,
    checked_sha,
    checked_state,
    checked_upload_id,
    row_of,
)
from podcast_mcp.services.record.video_segment_states import (
    CLEARING_MOVES,
    PURGE_STATES,
    REPLACEABLE,
    TRANSITIONS,
    WORK_STATES,
    VideoRefusal,
    VideoSegmentReason,
    VideoSegmentState,
)
from podcast_mcp.services.record.video_upload_caps import (
    VIDEO_MAX_ATTEMPTS,
    VIDEO_OPEN_EXPIRY_S,
    VIDEO_PARTICIPANT_MAX_ROWS,
    VIDEO_PARTICIPANT_PENDING_BYTES,
    VIDEO_PARTICIPANT_SESSION_BYTES,
    VIDEO_PRESIGN_TTL_S,
    VIDEO_REFUSAL_BLIP_S,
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
from podcast_mcp.util.sqlite_tx import add_missing_columns, immediate_transaction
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
CREATE TABLE IF NOT EXISTS record_video_refusals (
  session_id TEXT NOT NULL,
  take_index INTEGER NOT NULL,
  participant_id TEXT NOT NULL,
  segment_index INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  reason TEXT NOT NULL,
  duration_sec REAL NOT NULL,
  refused_ns INTEGER NOT NULL,
  PRIMARY KEY (session_id, take_index, participant_id, segment_index)
);
"""

_INDEXES = (
    "CREATE INDEX IF NOT EXISTS record_video_segments_state ON record_video_segments (state)",
    "CREATE INDEX IF NOT EXISTS record_video_segments_purge ON record_video_segments (purge_owed)",
)

_ADDED_COLUMNS = {
    "resumed_ns": "INTEGER NOT NULL DEFAULT 0",
    "purge_owed": "INTEGER NOT NULL DEFAULT 0",
    "land_attempts": "INTEGER NOT NULL DEFAULT 0",
}
_BACKFILLS = {"resumed_ns": "UPDATE record_video_segments SET resumed_ns = updated_ns"}


def _migrate(conn: sqlite3.Connection) -> None:
    add_missing_columns(conn, "record_video_segments", _ADDED_COLUMNS, backfills=_BACKFILLS)
    for statement in _INDEXES:
        conn.execute(statement)


_SELECT_SLOT = (
    "SELECT * FROM record_video_segments WHERE session_id = ? AND take_index = ? "
    "AND participant_id = ? AND segment_index = ?"
)
_SELECT_REFUSAL = (
    "SELECT sha256, reason, duration_sec, refused_ns FROM record_video_refusals "
    "WHERE session_id = ? AND take_index = ? AND participant_id = ? AND segment_index = ?"
)
_DELETE_REFUSAL = (
    "DELETE FROM record_video_refusals "
    "WHERE session_id = ? AND take_index = ? AND participant_id = ? AND segment_index = ?"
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
    "AND reason IS NOT 'deleted_by_host' "
    "AND NOT (session_id = ? AND take_index = ? AND participant_id = ? AND segment_index = ?)"
)
_SUM_SESSION_LIVE = (
    "SELECT COALESCE(SUM(declared_bytes), 0) AS total FROM record_video_segments "
    "WHERE session_id = ? "
    "AND state IN ('open', 'completing', 'uploaded', 'staged', 'land_failed', 'landed') "
    "AND reason IS NOT 'deleted_by_host' "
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


_SESSION_TOTALS = """
WITH said AS (
  SELECT * FROM record_video_refusals AS r
  WHERE r.session_id = :session
    AND NOT (r.reason IN ('host_away', 'store_unreachable') AND r.refused_ns > :blip_after)
    AND NOT EXISTS (
      SELECT 1 FROM record_video_segments AS s
      WHERE s.session_id = r.session_id AND s.take_index = r.take_index
        AND s.participant_id = r.participant_id AND s.segment_index = r.segment_index
        AND s.sha256 = r.sha256 AND s.state NOT IN ('open', 'failed', 'expired')
    )
)
SELECT NULL AS state, participant_id, take_index, reason, 0 AS lapsed, 0 AS to_host,
  SUM(duration_sec) AS total
FROM said GROUP BY participant_id, take_index, reason
UNION ALL
SELECT state, participant_id, take_index, reason,
  state = 'open' AND resumed_ns < :lapsed_before AS lapsed,
  state = 'open' AND substr(object_key, 1, length(:peer_root)) = :peer_root AS to_host,
  SUM(duration_sec) AS total
FROM record_video_segments AS s
WHERE s.session_id = :session
  AND s.reason IS NOT 'deleted_by_host'
  AND NOT (
    s.state IN ('open', 'failed', 'expired')
    AND EXISTS (
      SELECT 1 FROM said
      WHERE said.take_index = s.take_index AND said.participant_id = s.participant_id
        AND said.segment_index = s.segment_index
    )
  )
GROUP BY participant_id, take_index, state, reason, lapsed, to_host
"""


_S = VideoSegmentState

_NO_SLOT = VideoSegmentKey("", -1, "", -1)


class VideoSegmentStore:
    def __init__(self, db_path: Path, *, workspace_ref: WorkspaceRef | Path | None = None) -> None:
        self.db_path = db_path
        with open_store_operation(db_path, workspace_ref) as admitted:
            self._workspace_ref = admitted
            db_path.parent.mkdir(parents=True, exist_ok=True)
            self._lock = threading.RLock()
            self._conn = connect_session_db(db_path, schema=_SCHEMA, migrate=_migrate)
            self._connection_finalizer = sqlite_connection_finalizer(
                self, self._conn, lock=self._lock
            )
        register_workspace_store(self, self._workspace_ref)

    def close(self) -> None:
        with self._lock:
            close_sqlite_connection(self._conn, self._connection_finalizer)

    def _fetch(self, key: VideoSegmentKey) -> VideoSegmentRow | None:
        raw = self._conn.execute(_SELECT_SLOT, tuple(key)).fetchone()
        return None if raw is None else row_of(raw)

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
        slot = checked_key(key)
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
        slot = checked_key(key)
        digest = checked_sha(sha256)
        declared = check_video_declared(declared_bytes)
        start, duration = check_video_timing(start_session_sec, duration_sec)
        rung = checked_rung(rung_id)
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
            # An open segment whose upload goes to another store starts over there (#6041).
            restart = existing is not None and (
                existing.state in {_S.FAILED, _S.EXPIRED}
                or (existing.state is _S.OPEN and existing.object_key != object_key)
            )
            if existing is not None and same and not restart:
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
            if existing is not None and not same and existing.state not in REPLACEABLE:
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
            raise VideoQuotaExceededError("video upload quota exceeded", limit="session")

    def _check_quota(self, slot: VideoSegmentKey, declared: int) -> None:
        usage = self._usage(slot.session_id, slot.participant_id, slot)
        if (
            usage.participant_live_bytes + declared > VIDEO_PARTICIPANT_SESSION_BYTES
            or usage.session_live_bytes + declared > video_session_bytes()
        ):
            raise VideoQuotaExceededError("video upload quota exceeded", limit="session")
        if usage.participant_pending_bytes + declared > VIDEO_PARTICIPANT_PENDING_BYTES:
            raise VideoQuotaExceededError("video upload quota exceeded", limit="pending")

    def _refusal(self, slot: VideoSegmentKey) -> sqlite3.Row | None:
        return self._conn.execute(_SELECT_REFUSAL, tuple(slot)).fetchone()

    def note_refusal(
        self,
        key: VideoSegmentKey,
        *,
        sha256: str,
        reason: VideoRefusal,
        duration_sec: float,
        now_ns: int | None = None,
    ) -> None:
        """Keep the latest refusal of a slot; past the row caps a new slot is not kept."""
        slot = checked_key(key)
        digest = checked_sha(sha256)
        _, duration = check_video_timing(0.0, duration_sec)
        said = (digest, VideoRefusal(reason).value, duration)
        now = time.time_ns() if now_ns is None else now_ns
        with store_access(self._workspace_ref, self._lock):
            held = self._refusal(slot)
            if held is not None and (held["sha256"], held["reason"], held["duration_sec"]) == said:
                return
            with immediate_transaction(self._conn):
                held = self._refusal(slot)
                if held is None and self._refusals_full(slot):
                    return
                first = now
                if held is not None and (held["sha256"], held["reason"]) == said[:2]:
                    first = held["refused_ns"]
                self._conn.execute(
                    "INSERT OR REPLACE INTO record_video_refusals (session_id, take_index, "
                    "participant_id, segment_index, sha256, reason, duration_sec, refused_ns) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (*slot, *said, first),
                )

    def _refusals_full(self, slot: VideoSegmentKey) -> bool:
        own = self._total(
            "SELECT COUNT(*) AS total FROM record_video_refusals "
            "WHERE session_id = ? AND participant_id = ?",
            (slot.session_id, slot.participant_id),
        )
        everyone = self._total(
            "SELECT COUNT(*) AS total FROM record_video_refusals WHERE session_id = ?",
            (slot.session_id,),
        )
        return own >= VIDEO_PARTICIPANT_MAX_ROWS or everyone >= VIDEO_SESSION_MAX_ROWS

    def clear_refusal(self, key: VideoSegmentKey) -> None:
        """The slot got through: drop its refusal."""
        slot = checked_key(key)
        with store_access(self._workspace_ref, self._lock):
            if self._refusal(slot) is None:
                return
            with immediate_transaction(self._conn):
                self._conn.execute(_DELETE_REFUSAL, tuple(slot))

    def set_upload_id(
        self,
        key: VideoSegmentKey,
        sha256: str,
        upload_id: str,
        *,
        expected: str | None = None,
    ) -> TransitionResult:
        slot = checked_key(key)
        digest = checked_sha(sha256)
        clean_id = checked_upload_id(upload_id)
        old_id = None if expected is None else checked_upload_id(expected)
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
        slot = checked_key(key)
        digest = checked_sha(sha256)
        source = checked_state(from_state)
        target = checked_state(to_state)
        reason_text = checked_reason(reason)
        path = checked_relpath(relpath, slot, digest)
        media = checked_media_id(media_id)
        now = time.time_ns() if now_ns is None else now_ns
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            current = self._fetch(slot)
            if (
                current is None
                or current.sha256 != digest
                or current.state != source
                or (upload_id is not None and current.upload_id != upload_id)
                or target not in TRANSITIONS[source]
            ):
                return TransitionResult(current, False)
            if target is _S.STAGED and not (path or current.relpath):
                return TransitionResult(current, False)
            if target is _S.LANDED and not (media or current.media_id):
                return TransitionResult(current, False)
            clearing = (source, target) in CLEARING_MOVES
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
                    target in PURGE_STATES,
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
        slot = checked_key(key)
        digest = checked_sha(sha256)
        wanted = checked_state(state)
        reason_text = checked_reason(reason)
        if reason_text is None:
            raise RecordUploadError("invalid reason")
        now = time.time_ns() if now_ns is None else now_ns
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            current = self._fetch(slot)
            if (
                current is None
                or current.sha256 != digest
                or current.state != wanted
                or wanted not in WORK_STATES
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
        return [row_of(item) for item in raw]

    def rows_for_session(self, session_id: str) -> list[VideoSegmentRow]:
        sid = parse_session_id(session_id)
        with store_access(self._workspace_ref, self._lock):
            raw = self._conn.execute(
                "SELECT * FROM record_video_segments WHERE session_id = ? "
                "ORDER BY participant_id, take_index, segment_index",
                (sid,),
            ).fetchall()
        return [row_of(item) for item in raw]

    def session_totals(
        self, session_id: str, *, ended: bool = False, now_ns: int | None = None
    ) -> VideoTotals:
        """Once ``ended``, nothing can clear a passing failure, so it counts at once."""
        sid = parse_session_id(session_id)
        now = time.time_ns() if now_ns is None else now_ns
        grace_ns = 0 if ended else VIDEO_REFUSAL_BLIP_S * 10**9
        with store_access(self._workspace_ref, self._lock):
            raw = self._conn.execute(
                _SESSION_TOTALS,
                {
                    "session": sid,
                    "blip_after": now - grace_ns,
                    "lapsed_before": now - VIDEO_PRESIGN_TTL_S * 10**9,
                    "peer_root": PEER_VIDEO_ROOT,
                },
            ).fetchall()
        totals = VideoTotals([], [])
        for item in raw:
            who, take = str(item["participant_id"]), int(item["take_index"])
            seconds = float(item["total"])
            if item["state"] is None:
                refusal = VideoRefusal(item["reason"])
                totals.refusals.append(VideoRefusalTotal(who, take, refusal, seconds))
                continue
            totals.segments.append(
                VideoSegmentTotal(
                    who,
                    take,
                    VideoSegmentState(item["state"]),
                    None if item["reason"] is None else str(item["reason"]),
                    bool(item["lapsed"]),
                    seconds,
                    bool(item["to_host"]),
                )
            )
        return totals

    def non_terminal_rows(self, session_id: str | None = None) -> list[VideoSegmentRow]:
        sid = None if session_id is None else parse_session_id(session_id)
        with store_access(self._workspace_ref, self._lock):
            if sid is None:
                raw = self._conn.execute(_SELECT_WORK).fetchall()
            else:
                raw = self._conn.execute(_SELECT_WORK_IN_SESSION, (sid,)).fetchall()
        return [row_of(item) for item in raw]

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
                "purge_owed = CASE WHEN landed_ns IS NOT NULL THEN purge_owed ELSE 1 END WHERE session_id = ? AND take_index = ? "
                "AND state NOT IN ('discarded', 'refused')",
                (now, sid, take),
            )
            self._conn.execute(
                "DELETE FROM record_video_refusals WHERE session_id = ? AND take_index = ?",
                (sid, take),
            )
        return int(cur.rowcount)

    def delete_held(
        self,
        key: VideoSegmentKey,
        sha256: str,
        state: VideoSegmentState,
        *,
        remove: Callable[[], None],
    ) -> TransitionResult:
        """The host deletes the held file: clear the row's path and owe a purge.

        *remove* deletes the file, and runs only when the row changed, before the commit:
        if it raises, the row stays as it was. The state is kept, so the guest reads what
        they read before.
        """
        slot = checked_key(key)
        digest = checked_sha(sha256)
        wanted = checked_state(state)
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            cur = self._conn.execute(
                "UPDATE record_video_segments SET reason = ?, "
                "relpath = NULL, retry_after_ns = 0, purge_owed = 1, updated_ns = ? "
                "WHERE session_id = ? AND take_index = ? AND participant_id = ? "
                "AND segment_index = ? AND sha256 = ? AND state = ? "
                "AND state IN ('landed', 'land_failed', 'discarded') AND relpath IS NOT NULL",
                (
                    VideoSegmentReason.DELETED_BY_HOST.value,
                    time.time_ns(),
                    *slot,
                    digest,
                    wanted.value,
                ),
            )
            applied = cur.rowcount == 1
            if applied:
                remove()
            return TransitionResult(self._fetch(slot), applied)

    def rows_owing_purge(self, session_id: str | None = None) -> list[VideoSegmentRow]:
        sid = None if session_id is None else parse_session_id(session_id)
        with store_access(self._workspace_ref, self._lock):
            raw = self._conn.execute(
                "SELECT * FROM record_video_segments WHERE purge_owed = 1 "
                "AND (? IS NULL OR session_id = ?) "
                "ORDER BY session_id, take_index, participant_id, segment_index",
                (sid, sid),
            ).fetchall()
        return [row_of(item) for item in raw]

    def mark_purged(
        self, key: VideoSegmentKey, sha256: str, state: VideoSegmentState
    ) -> TransitionResult:
        slot = checked_key(key)
        digest = checked_sha(sha256)
        wanted = checked_state(state)
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            cur = self._conn.execute(
                "UPDATE record_video_segments SET purge_owed = 0 "
                "WHERE session_id = ? AND take_index = ? AND participant_id = ? "
                "AND segment_index = ? AND sha256 = ? AND state = ? AND purge_owed = 1",
                (*slot, digest, wanted.value),
            )
            return TransitionResult(self._fetch(slot), cur.rowcount == 1)

    def owe_purge(self, key: VideoSegmentKey, sha256: str) -> bool:
        slot = checked_key(key)
        digest = checked_sha(sha256)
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
        slot = None if key is None else checked_key(key)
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
            expired = [row_of(item) for item in raw]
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
    "VideoRefusalTotal",
    "VideoSegmentKey",
    "VideoSegmentReason",
    "VideoSegmentRow",
    "VideoSegmentState",
    "VideoSegmentStore",
    "VideoSegmentTotal",
    "VideoTotals",
    "VideoUsage",
    "cached_video_segment_store",
]
