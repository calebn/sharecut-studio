"""Tables of the record upload store, in the session sync sqlite file."""

from __future__ import annotations

UPLOAD_SCHEMA = """
CREATE TABLE IF NOT EXISTS record_upload_parts (
  session_id TEXT NOT NULL,
  take_index INTEGER NOT NULL,
  participant_id TEXT NOT NULL,
  segment_index INTEGER NOT NULL,
  part_seq INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  byte_length INTEGER NOT NULL,
  acked_ns INTEGER NOT NULL,
  PRIMARY KEY (session_id, take_index, participant_id, segment_index, part_seq)
);

CREATE TABLE IF NOT EXISTS record_upload_files (
  session_id TEXT NOT NULL,
  take_index INTEGER NOT NULL,
  participant_id TEXT NOT NULL,
  segment_index INTEGER NOT NULL,
  file_sha256 TEXT,
  byte_length INTEGER,
  expected_parts INTEGER,
  acked_ns INTEGER,
  join_offset_ms INTEGER,
  clipping_regions TEXT,
  clipping_truncated INTEGER,
  landed_ns INTEGER,
  land_failed_ns INTEGER,
  land_conflict_reason TEXT,
  input_device TEXT,
  inbox_hold TEXT,
  PRIMARY KEY (session_id, take_index, participant_id, segment_index)
);

CREATE TABLE IF NOT EXISTS record_room_tone_landed (
  session_id TEXT NOT NULL,
  participant_id TEXT NOT NULL,
  file_sha256 TEXT NOT NULL,
  input_device TEXT,
  landed_ns INTEGER NOT NULL,
  PRIMARY KEY (session_id, participant_id, file_sha256)
);

CREATE TABLE IF NOT EXISTS record_room_tone_revoked (
  session_id TEXT NOT NULL,
  participant_id TEXT NOT NULL,
  revoked_ns INTEGER NOT NULL,
  PRIMARY KEY (session_id, participant_id)
);

-- One per envelope whose segment guest inbox pickup could identify. A row outlives its envelope.
CREATE TABLE IF NOT EXISTS record_inbox_segments (
  envelope_id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  take_index INTEGER NOT NULL,
  participant_id TEXT NOT NULL,
  segment_index INTEGER NOT NULL,
  file_sha256 TEXT  -- NULL until the envelope opened and its origin held
);

CREATE TABLE IF NOT EXISTS record_land_rollbacks (
  session_id TEXT NOT NULL,
  take_index INTEGER NOT NULL,
  participant_id TEXT NOT NULL,
  segment_index INTEGER NOT NULL,
  file_sha256 TEXT NOT NULL,
  raw_rel TEXT NOT NULL,
  raw_revision TEXT NOT NULL,
  prior_json TEXT NOT NULL,
  deferred_ns INTEGER NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0,
  retry_after_ns INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (session_id, take_index, participant_id, segment_index, file_sha256)
);

-- An authenticated statement that an index has no on-record audio. Never a file ACK.
CREATE TABLE IF NOT EXISTS record_segment_exclusions (
  session_id TEXT NOT NULL,
  take_index INTEGER NOT NULL,
  participant_id TEXT NOT NULL,
  segment_index INTEGER NOT NULL,
  start_wall_ms INTEGER NOT NULL,
  end_wall_ms INTEGER NOT NULL,
  PRIMARY KEY (session_id, take_index, participant_id, segment_index)
);

CREATE TABLE IF NOT EXISTS record_take_tombstones (
  session_id TEXT NOT NULL,
  take_index INTEGER NOT NULL,
  tombstoned_ns INTEGER NOT NULL,
  PRIMARY KEY (session_id, take_index)
);

-- A removed person the host takes no more audio from. Never cleared.
CREATE TABLE IF NOT EXISTS record_refused_people (
  session_id TEXT NOT NULL,
  participant_id TEXT NOT NULL,
  refused_ns INTEGER NOT NULL,
  PRIMARY KEY (session_id, participant_id)
);
"""

FILE_COLUMN_MIGRATIONS: dict[str, str] = {
    "join_offset_ms": "INTEGER",
    "clipping_regions": "TEXT",
    "clipping_truncated": "INTEGER",
    "landed_ns": "INTEGER",
    "expected_parts": "INTEGER",
    "land_failed_ns": "INTEGER",
    "land_conflict_reason": "TEXT",
    "input_device": "TEXT",
    "inbox_hold": "TEXT",
}
