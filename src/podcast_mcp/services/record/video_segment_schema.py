"""The tables of the video segment ledger, and what an older ``sync.db`` gains on open."""

from __future__ import annotations

import sqlite3

from podcast_mcp.services.record.video_segment_states import VideoRefusal
from podcast_mcp.util.sqlite_tx import add_missing_columns

SCHEMA = """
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
  file_stamp TEXT,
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
    "file_stamp": "TEXT",
}
_BACKFILLS = {"resumed_ns": "UPDATE record_video_segments SET resumed_ns = updated_ns"}


def migrate(conn: sqlite3.Connection) -> None:
    add_missing_columns(conn, "record_video_segments", _ADDED_COLUMNS, backfills=_BACKFILLS)
    for statement in _INDEXES:
        conn.execute(statement)
    _drop_unknown_refusals(conn)


def _drop_unknown_refusals(conn: sqlite3.Connection) -> None:
    """A refusal whose reason is gone cannot be told; presign notes the slot anew if it refuses."""
    reasons = tuple(reason.value for reason in VideoRefusal)
    unknown = f"FROM record_video_refusals WHERE reason NOT IN ({', '.join('?' * len(reasons))})"
    # Looked for first: a delete takes the write lock even when it finds nothing.
    if conn.execute(f"SELECT 1 {unknown} LIMIT 1", reasons).fetchone() is not None:
        conn.execute(f"DELETE {unknown}", reasons)


SELECT_SLOT = (
    "SELECT * FROM record_video_segments WHERE session_id = ? AND take_index = ? "
    "AND participant_id = ? AND segment_index = ?"
)
SELECT_REFUSAL = (
    "SELECT sha256, reason, duration_sec, refused_ns FROM record_video_refusals "
    "WHERE session_id = ? AND take_index = ? AND participant_id = ? AND segment_index = ?"
)
DELETE_REFUSAL = (
    "DELETE FROM record_video_refusals "
    "WHERE session_id = ? AND take_index = ? AND participant_id = ? AND segment_index = ?"
)
# What the host holds or is getting. A failed or expired slot is sent again in its place, and a
# discarded take gets no more video.
# The host's own video is held to no length and takes none of the room's.
SUM_TAKE_SEC = (
    "SELECT COALESCE(SUM(duration_sec), 0) AS room, "
    "COALESCE(SUM(CASE WHEN participant_id = :participant THEN duration_sec END), 0) AS own "
    "FROM record_video_segments "
    "WHERE session_id = :session AND take_index = :take AND participant_id != :host "
    "AND NOT (participant_id = :participant AND segment_index = :segment) "
    "AND state IN ('open', 'completing', 'uploaded', 'staged', 'land_failed', 'landed') "
    "AND reason IS NOT 'deleted_by_host'"
)
SELECT_WORK = (
    "SELECT * FROM record_video_segments "
    "WHERE state IN ('open', 'completing', 'uploaded', 'staged', 'land_failed') "
    "ORDER BY session_id, take_index, participant_id, segment_index"
)
SELECT_WORK_IN_SESSION = (
    "SELECT * FROM record_video_segments "
    "WHERE state IN ('open', 'completing', 'uploaded', 'staged', 'land_failed') "
    "AND session_id = ? ORDER BY session_id, take_index, participant_id, segment_index"
)
SESSION_TOTALS = """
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


__all__ = [
    "DELETE_REFUSAL",
    "SCHEMA",
    "SELECT_REFUSAL",
    "SELECT_SLOT",
    "SELECT_WORK",
    "SELECT_WORK_IN_SESSION",
    "SESSION_TOTALS",
    "SUM_TAKE_SEC",
    "migrate",
]
