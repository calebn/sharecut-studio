"""The land-state writes of a record upload row: landed, failed, and held for the host."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass

from podcast_mcp.services.record.state import MAX_KEEPER_SEGMENTS
from podcast_mcp.services.session_sync import store_access
from podcast_mcp.util.sqlite_tx import immediate_transaction
from podcast_mcp.util.workspace_admission import WorkspaceRef

ROOM_TONE_TAKE_INDEX = 2_147_483_647
ROOM_TONE_SEGMENT_INDEX = 0
ROOM_TONE_HELD_REASON = "room_tone_replace_needed"
ROOM_TONE_KEPT_REASON = "room_tone_kept"
ROOM_TONE_WAITING_REASONS = (ROOM_TONE_HELD_REASON, ROOM_TONE_KEPT_REASON)


@dataclass(frozen=True)
class InboxSegment:
    """A segment guest inbox pickup has seen an envelope for."""

    envelope_id: str
    take_index: int
    participant_id: str
    segment_index: int
    file_sha256: str | None
    """None until the envelope opened and its origin held."""


class LandMarks:
    _conn: sqlite3.Connection
    _lock: threading.RLock
    _workspace_ref: WorkspaceRef | None

    def exclude_segment(self, key: tuple[str, int, str, int], start_ms: int, end_ms: int) -> bool:
        """Only settle an absent index. A real upload always has priority, in either order."""
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            if self._conn.execute(
                """
                SELECT 1 FROM record_upload_parts
                    WHERE session_id=? AND take_index=? AND participant_id=? AND segment_index=?
                UNION ALL SELECT 1 FROM record_upload_files
                    WHERE session_id=? AND take_index=? AND participant_id=? AND segment_index=?
                UNION ALL SELECT 1 FROM record_inbox_segments
                    WHERE session_id=? AND take_index=? AND participant_id=? AND segment_index=?
                UNION ALL SELECT 1 FROM record_take_tombstones
                    WHERE session_id=? AND take_index=? LIMIT 1
                """,
                (*key, *key, *key, *key[:2]),
            ).fetchone():
                return False
            self._conn.execute(
                """
                INSERT INTO record_segment_exclusions
                    (session_id, take_index, participant_id, segment_index, start_wall_ms, end_wall_ms)
                VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING
                """,
                (*key, start_ms, end_ms),
            )
            return True

    def exclusions(self, session_id: str) -> Mapping[int, dict[str, list[int]]]:
        """Never let a previous exclusion mask a file, partial upload or inbox arrival."""
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(
                """
                SELECT e.take_index, e.participant_id, e.segment_index
                FROM record_segment_exclusions e
                LEFT JOIN record_upload_parts p USING(session_id,take_index,participant_id,segment_index)
                LEFT JOIN record_upload_files f USING(session_id,take_index,participant_id,segment_index)
                LEFT JOIN record_inbox_segments i USING(session_id,take_index,participant_id,segment_index)
                LEFT JOIN record_take_tombstones t USING(session_id,take_index)
                WHERE e.session_id=? AND p.session_id IS NULL AND f.session_id IS NULL
                  AND i.session_id IS NULL AND t.session_id IS NULL
                ORDER BY e.segment_index
                """,
                (session_id,),
            ).fetchall()
        result: dict[int, dict[str, list[int]]] = {}
        for take, pid, index in rows:
            result.setdefault(take, {}).setdefault(pid, []).append(index)
        return result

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
                SET landed_ns = ?, land_failed_ns = NULL, land_conflict_reason = NULL,
                  inbox_hold = NULL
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
            landed = cursor.rowcount == 1
            if landed and take_index == ROOM_TONE_TAKE_INDEX:
                self._note_room_tone_landed(session_id, participant_id, segment_index, now)
            return landed

    def _note_room_tone_landed(
        self, session_id: str, participant_id: str, segment_index: int, landed_ns: int
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO record_room_tone_landed (
              session_id, participant_id, file_sha256, input_device, landed_ns
            )
            SELECT session_id, participant_id, file_sha256, input_device, ?
            FROM record_upload_files
            WHERE session_id = ? AND take_index = ? AND participant_id = ?
              AND segment_index = ? AND file_sha256 IS NOT NULL
            ON CONFLICT(session_id, participant_id, file_sha256)
            DO UPDATE SET
              input_device = COALESCE(excluded.input_device, record_room_tone_landed.input_device),
              landed_ns = excluded.landed_ns
            """,
            (landed_ns, session_id, ROOM_TONE_TAKE_INDEX, participant_id, segment_index),
        )

    def landed_input_device(
        self, session_id: str, participant_id: str, sha_prefix: str
    ) -> str | None:
        """The input device the bed with this sha prefix landed on, None when unknown."""
        with store_access(self._workspace_ref, self._lock):
            row = self._conn.execute(
                """
                SELECT input_device FROM record_room_tone_landed
                WHERE session_id = ? AND participant_id = ?
                  AND substr(file_sha256, 1, ?) = ?
                ORDER BY landed_ns DESC LIMIT 1
                """,
                (
                    session_id,
                    participant_id,
                    len(sha_prefix),
                    sha_prefix,
                ),
            ).fetchone()
        return None if row is None or row["input_device"] is None else str(row["input_device"])

    def clear_session_room_tone_landed(self, session_id: str) -> int:
        with store_access(self._workspace_ref, self._lock):
            cur = self._conn.execute(
                "DELETE FROM record_room_tone_landed WHERE session_id = ?", (session_id,)
            )
        return int(cur.rowcount)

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

    # A held row is one guest inbox pickup stored and has not landed. Listings show it as not
    # acked, so no landing but that envelope's own can take it.

    def claim_hold(self, key: tuple[str, int, str, int], file_sha256: str, envelope: str) -> None:
        """Move a held row to the envelope now landing it. An unheld row stays unheld."""
        with store_access(self._workspace_ref, self._lock):
            self._conn.execute(
                """
                UPDATE record_upload_files SET inbox_hold = ?
                WHERE session_id = ? AND take_index = ? AND participant_id = ?
                  AND segment_index = ? AND file_sha256 = ? AND inbox_hold IS NOT NULL
                """,
                (envelope, *key, file_sha256),
            )

    def release_hold(
        self,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        file_sha256: str,
    ) -> bool:
        """True when this file was held and no longer is, so it is new to every landing."""
        with store_access(self._workspace_ref, self._lock):
            cursor = self._conn.execute(
                """
                UPDATE record_upload_files SET inbox_hold = NULL
                WHERE session_id = ? AND take_index = ? AND participant_id = ?
                  AND segment_index = ? AND file_sha256 = ? AND inbox_hold IS NOT NULL
                """,
                (session_id, take_index, participant_id, segment_index, file_sha256),
            )
            return cursor.rowcount == 1

    def held_by(self, envelope: str) -> list[tuple[str, int, str, int]]:
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(
                """
                SELECT session_id, take_index, participant_id, segment_index
                FROM record_upload_files WHERE inbox_hold = ? AND landed_ns IS NULL
                """,
                (envelope,),
            ).fetchall()
        return [(str(r[0]), int(r[1]), str(r[2]), int(r[3])) for r in rows]

    def held_segments(self, session_id: str) -> set[tuple[int, str, int]]:
        """The session's held files as ``(take_index, participant_id, segment_index)``."""
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(
                "SELECT take_index, participant_id, segment_index FROM record_upload_files "
                "WHERE session_id = ? AND inbox_hold IS NOT NULL AND landed_ns IS NULL",
                (session_id,),
            ).fetchall()
        return {(int(r[0]), str(r[1]), int(r[2])) for r in rows}

    def held_envelopes(self) -> set[str]:
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(
                "SELECT inbox_hold FROM record_upload_files "
                "WHERE inbox_hold IS NOT NULL AND landed_ns IS NULL"
            ).fetchall()
        return {str(row[0]) for row in rows}

    def delete_held(self, key: tuple[str, int, str, int], part_seqs: list[int]) -> None:
        """Delete the named part rows of a held segment, then its file row."""
        with store_access(self._workspace_ref, self._lock), immediate_transaction(self._conn):
            for seq in part_seqs:
                self._conn.execute(
                    """
                    DELETE FROM record_upload_parts
                    WHERE session_id = ? AND take_index = ? AND participant_id = ?
                      AND segment_index = ? AND part_seq = ?
                    """,
                    (*key, seq),
                )
            self._conn.execute(
                """
                DELETE FROM record_upload_files
                WHERE session_id = ? AND take_index = ? AND participant_id = ?
                  AND segment_index = ?
                """,
                key,
            )

    def note_inbox_segment(
        self, envelope: str, key: tuple[str, int, str, int], file_sha256: str | None
    ) -> None:
        """A segment past ``MAX_KEEPER_SEGMENTS`` is not noted: nothing owed can be that one."""
        if key[3] >= MAX_KEEPER_SEGMENTS:
            return
        with store_access(self._workspace_ref, self._lock):
            self._conn.execute(
                """
                INSERT INTO record_inbox_segments (
                  envelope_id, session_id, take_index, participant_id, segment_index, file_sha256
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(envelope_id) DO UPDATE SET
                  file_sha256 = COALESCE(excluded.file_sha256, record_inbox_segments.file_sha256)
                """,
                (envelope, *key, file_sha256),
            )

    def forget_inbox_segment(self, envelope: str) -> None:
        with store_access(self._workspace_ref, self._lock):
            self._conn.execute(
                "DELETE FROM record_inbox_segments WHERE envelope_id = ?", (envelope,)
            )

    def inbox_segments(self, session_id: str) -> list[InboxSegment]:
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(
                "SELECT envelope_id, take_index, participant_id, segment_index, file_sha256 "
                "FROM record_inbox_segments WHERE session_id = ?",
                (session_id,),
            ).fetchall()
        return [
            InboxSegment(
                str(r[0]), int(r[1]), str(r[2]), int(r[3]), None if r[4] is None else str(r[4])
            )
            for r in rows
        ]

    def _forget_take_leftovers(self, session_id: str, take_index: int) -> None:
        """A discarded take's deferred rollbacks, inbox notes and exclusions."""
        key = (session_id, take_index)
        self._conn.execute(
            "DELETE FROM record_segment_exclusions WHERE session_id = ? AND take_index = ?", key
        )
        self._conn.execute(
            "DELETE FROM record_land_rollbacks WHERE session_id = ? AND take_index = ?", key
        )
        self._conn.execute(
            "DELETE FROM record_inbox_segments WHERE session_id = ? AND take_index = ?", key
        )

    def refuse_person(self, session_id: str, participant_id: str) -> None:
        with store_access(self._workspace_ref, self._lock):
            self._conn.execute(
                "INSERT OR IGNORE INTO record_refused_people "
                "(session_id, participant_id, refused_ns) VALUES (?, ?, ?)",
                (session_id, participant_id, time.time_ns()),
            )

    def refused_people(self, session_id: str) -> set[str]:
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(
                "SELECT participant_id FROM record_refused_people WHERE session_id = ?",
                (session_id,),
            ).fetchall()
        return {str(row[0]) for row in rows}

    def held_envelopes_of(self, session_id: str, participant_id: str) -> set[str]:
        """The envelopes holding an unlanded file of this person in this session."""
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(
                "SELECT inbox_hold FROM record_upload_files WHERE session_id = ? "
                "AND participant_id = ? AND inbox_hold IS NOT NULL AND landed_ns IS NULL",
                (session_id, participant_id),
            ).fetchall()
        return {str(row[0]) for row in rows}

    def note_room_tone_revoked(self, session_id: str, participant_id: str) -> None:
        with store_access(self._workspace_ref, self._lock):
            self._conn.execute(
                """
                INSERT INTO record_room_tone_revoked (session_id, participant_id, revoked_ns)
                VALUES (?, ?, ?)
                ON CONFLICT(session_id, participant_id)
                DO UPDATE SET revoked_ns = excluded.revoked_ns
                """,
                (session_id, participant_id, time.time_ns()),
            )

    def room_tone_revoked_ns(self, session_id: str, participant_id: str) -> int | None:
        with store_access(self._workspace_ref, self._lock):
            row = self._conn.execute(
                "SELECT revoked_ns FROM record_room_tone_revoked "
                "WHERE session_id = ? AND participant_id = ?",
                (session_id, participant_id),
            ).fetchone()
        return None if row is None else int(row[0])
