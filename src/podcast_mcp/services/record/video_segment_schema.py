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
    """A refusal whose reason is gone cannot be told; the guest's page notes it anew if refused."""
    reasons = tuple(reason.value for reason in VideoRefusal)
    unknown = f"FROM record_video_refusals WHERE reason NOT IN ({', '.join('?' * len(reasons))})"
    # Looked for first: a delete takes the write lock even when it finds nothing.
    if conn.execute(f"SELECT 1 {unknown} LIMIT 1", reasons).fetchone() is not None:
        conn.execute(f"DELETE {unknown}", reasons)


__all__ = ["SCHEMA", "migrate"]
