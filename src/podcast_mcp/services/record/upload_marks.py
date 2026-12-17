"""The land-state writes of a record upload row: landed, failed, and held for the host."""

from __future__ import annotations

import sqlite3
import threading
import time

from podcast_mcp.services.session_sync import store_access
from podcast_mcp.util.workspace_admission import WorkspaceRef

ROOM_TONE_TAKE_INDEX = 2_147_483_647
ROOM_TONE_SEGMENT_INDEX = 0
ROOM_TONE_HELD_REASON = "room_tone_replace_needed"
ROOM_TONE_KEPT_REASON = "room_tone_kept"
ROOM_TONE_WAITING_REASONS = (ROOM_TONE_HELD_REASON, ROOM_TONE_KEPT_REASON)


class LandMarks:
    _conn: sqlite3.Connection
    _lock: threading.RLock
    _workspace_ref: WorkspaceRef | None

    def mark_landed(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        expected_sha256: str | None = None,
    ) -> bool:
        now = time.time_ns()
        with store_access(self._workspace_ref, self._lock):
            cursor = self._conn.execute(
                """
                UPDATE record_upload_files
                SET landed_ns = ?, land_failed_ns = NULL, land_conflict_reason = NULL
                WHERE session_id = ? AND take_index = ? AND participant_id = ?
                  AND segment_index = ? AND (? IS NULL OR file_sha256 = ?)
                """,
                (
                    now,
                    session_id,
                    take_index,
                    participant_id,
                    segment_index,
                    expected_sha256,
                    expected_sha256,
                ),
            )
            return cursor.rowcount == 1

    def rearm_room_tone(self, session_id: str, participant_id: str, file_sha256: str) -> bool:
        with store_access(self._workspace_ref, self._lock):
            cursor = self._conn.execute(
                "UPDATE record_upload_files SET land_failed_ns = NULL, land_conflict_reason = NULL "
                "WHERE session_id = ? AND take_index = ? AND participant_id = ? "
                "AND segment_index = ? AND file_sha256 = ? AND acked_ns IS NOT NULL "
                "AND landed_ns IS NULL AND land_failed_ns IS NOT NULL "
                "AND COALESCE(land_conflict_reason, '') NOT IN (?, ?)",
                (
                    session_id,
                    ROOM_TONE_TAKE_INDEX,
                    participant_id,
                    ROOM_TONE_SEGMENT_INDEX,
                    file_sha256,
                    *ROOM_TONE_WAITING_REASONS,
                ),
            )
            return cursor.rowcount == 1

    def mark_land_failed(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        expected_sha256: str | None = None,
        reason: str | None = None,
    ) -> bool:
        now = time.time_ns()
        with store_access(self._workspace_ref, self._lock):
            cursor = self._conn.execute(
                """
                UPDATE record_upload_files
                SET land_failed_ns = ?,
                    landed_ns = NULL,
                    land_conflict_reason = COALESCE(?, land_conflict_reason)
                WHERE session_id = ? AND take_index = ? AND participant_id = ?
                  AND segment_index = ? AND acked_ns IS NOT NULL
                  AND (? IS NULL OR file_sha256 = ?)
                  AND COALESCE(land_conflict_reason, '') NOT IN (?, ?)
                """,
                (
                    now,
                    reason,
                    session_id,
                    take_index,
                    participant_id,
                    segment_index,
                    expected_sha256,
                    expected_sha256,
                    *ROOM_TONE_WAITING_REASONS,
                ),
            )
            return cursor.rowcount == 1

    def mark_land_held(
        self,
        *,
        session_id: str,
        participant_id: str,
        file_sha256: str,
        reason: str,
    ) -> bool:
        with store_access(self._workspace_ref, self._lock):
            cursor = self._conn.execute(
                """
                UPDATE record_upload_files
                SET landed_ns = NULL, land_failed_ns = NULL, land_conflict_reason = ?
                WHERE session_id = ? AND take_index = ? AND participant_id = ?
                  AND segment_index = ? AND file_sha256 = ? AND acked_ns IS NOT NULL
                """,
                (
                    reason,
                    session_id,
                    ROOM_TONE_TAKE_INDEX,
                    participant_id,
                    ROOM_TONE_SEGMENT_INDEX,
                    file_sha256,
                ),
            )
            return cursor.rowcount == 1
