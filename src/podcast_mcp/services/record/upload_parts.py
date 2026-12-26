"""The part rows of a record upload, and the bound a removed guest's parts must keep."""

from __future__ import annotations

import sqlite3
import threading
import time
from typing import Any

from podcast_mcp.services.record.state import MAX_REPORTED_SEGMENTS, RemovedCut
from podcast_mcp.services.record.upload_errors import RecordUploadError
from podcast_mcp.services.session_sync import store_access
from podcast_mcp.util.workspace_admission import WorkspaceRef

#: 48 kHz mono 16-bit keeper PCM.
_BYTES_PER_MS = 96


def _past_cut(join_offset_ms: int, segment_bytes: int, take_bytes: int, cut: RemovedCut) -> bool:
    """Whether a segment ends after the cut, or its take holds more audio than was agreed."""
    return (
        join_offset_ms * _BYTES_PER_MS + segment_bytes > (cut.end_ms + 1) * _BYTES_PER_MS
        or take_bytes > cut.total_ms * _BYTES_PER_MS
    )


class PartRows:
    _conn: sqlite3.Connection
    _lock: threading.RLock
    _workspace_ref: WorkspaceRef | None

    def part_sha256(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        part_seq: int,
    ) -> str | None:
        with store_access(self._workspace_ref, self._lock):
            row = self._conn.execute(
                """
                SELECT sha256 FROM record_upload_parts
                WHERE session_id = ? AND take_index = ? AND participant_id = ?
                  AND segment_index = ? AND part_seq = ?
                """,
                (session_id, take_index, participant_id, segment_index, part_seq),
            ).fetchone()
        if row is None:
            return None
        return str(row["sha256"])

    def put_part(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        part_seq: int,
        digest: str,
        byte_length: int,
    ) -> bool:
        now = time.time_ns()
        with store_access(self._workspace_ref, self._lock):
            row = self._conn.execute(
                """
                SELECT sha256 FROM record_upload_parts
                WHERE session_id = ? AND take_index = ? AND participant_id = ?
                  AND segment_index = ? AND part_seq = ?
                """,
                (session_id, take_index, participant_id, segment_index, part_seq),
            ).fetchone()
            if row is not None:
                if str(row["sha256"]) != digest:
                    raise RecordUploadError("part hash mismatch")
                return False
            try:
                self._conn.execute(
                    """
                    INSERT INTO record_upload_parts (
                      session_id, take_index, participant_id, segment_index, part_seq,
                      sha256, byte_length, acked_ns
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        session_id,
                        take_index,
                        participant_id,
                        segment_index,
                        part_seq,
                        digest,
                        byte_length,
                        now,
                    ),
                )
            except sqlite3.IntegrityError:
                existing = self._conn.execute(
                    """
                    SELECT sha256 FROM record_upload_parts
                    WHERE session_id = ? AND take_index = ? AND participant_id = ?
                      AND segment_index = ? AND part_seq = ?
                    """,
                    (session_id, take_index, participant_id, segment_index, part_seq),
                ).fetchone()
                if existing is None or str(existing["sha256"]) != digest:
                    raise RecordUploadError("part hash mismatch") from None
                return False
        return True

    def parts(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
    ) -> list[dict[str, Any]]:
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(
                """
                SELECT part_seq, sha256, byte_length FROM record_upload_parts
                WHERE session_id = ? AND take_index = ? AND participant_id = ?
                  AND segment_index = ?
                ORDER BY part_seq ASC
                """,
                (session_id, take_index, participant_id, segment_index),
            ).fetchall()
        return [
            {
                "part_seq": int(row["part_seq"]),
                "sha256": str(row["sha256"]),
                "byte_length": int(row["byte_length"]),
            }
            for row in rows
        ]

    def file_past_removal(
        self,
        key: tuple[str, int, str, int],
        pcm_bytes: int,
        join_offset_ms: int | None,
        cut: RemovedCut,
    ) -> bool:
        """Whether a whole file for *key* runs past the removal.

        It replaces what is held for its own segment, and the take's other segments count
        beside it. Without an offset of its own it sits where landing would read it: at the
        stored one, else at 0.
        """
        session_id, take_index, participant_id, segment_index = key
        with store_access(self._workspace_ref, self._lock):
            stored = self._conn.execute(
                """
                SELECT join_offset_ms FROM record_upload_files
                WHERE session_id = ? AND take_index = ? AND participant_id = ?
                  AND segment_index = ?
                """,
                key,
            ).fetchone()
            others = self._conn.execute(
                """
                SELECT COALESCE(SUM(byte_length), 0) FROM record_upload_parts
                WHERE session_id = ? AND take_index = ? AND participant_id = ?
                  AND segment_index != ?
                """,
                (session_id, take_index, participant_id, segment_index),
            ).fetchone()[0]
        if join_offset_ms is None:
            join_offset_ms = int((stored and stored["join_offset_ms"]) or 0)
        return _past_cut(join_offset_ms, pcm_bytes, pcm_bytes + int(others), cut)

    def refuse_past_removal(
        self,
        key: tuple[str, int, str, int],
        seq: int,
        size: int,
        join_offset_ms: int | None,
        cut: RemovedCut,
        declared_parts: int | None = None,
    ) -> bool:
        """Bound a removed guest's part by the recording time before the removal.

        Call under the ingest lock, before anything is written. True when this part
        restarts an unfinished segment as a re-cut file with fewer parts, so the
        caller drops what is held for it first.
        """
        session_id, take_index, participant_id, segment_index = key
        if join_offset_ms is None:
            raise RecordUploadError("join_offset_ms required")
        if segment_index >= MAX_REPORTED_SEGMENTS:
            raise RecordUploadError("segment_index too large")
        with store_access(self._workspace_ref, self._lock):
            stored = self._conn.execute(
                """
                SELECT join_offset_ms, expected_parts, acked_ns FROM record_upload_files
                WHERE session_id = ? AND take_index = ? AND participant_id = ?
                  AND segment_index = ?
                """,
                key,
            ).fetchone()
            rows = self._conn.execute(
                """
                SELECT segment_index, part_seq, byte_length FROM record_upload_parts
                WHERE session_id = ? AND take_index = ? AND participant_id = ?
                """,
                (session_id, take_index, participant_id),
            ).fetchall()
        if stored is not None and stored["join_offset_ms"] not in (None, join_offset_ms):
            raise RecordUploadError("join_offset_ms mismatch")
        recut = (
            size > 0
            and seq == 0
            and declared_parts is not None
            and stored is not None
            and stored["acked_ns"] is None
            and stored["expected_parts"] is not None
            and declared_parts < stored["expected_parts"]
        )
        others = [
            (int(row["segment_index"]), int(row["byte_length"]))
            for row in rows
            if not (
                int(row["segment_index"]) == segment_index
                and (recut or (size and int(row["part_seq"]) == seq))
            )
        ]
        segment_bytes = size + sum(length for segment, length in others if segment == segment_index)
        take_bytes = size + sum(length for _segment, length in others)
        if not segment_bytes:
            raise RecordUploadError("missing parts")
        if _past_cut(join_offset_ms, segment_bytes, take_bytes, cut):
            raise RecordUploadError("audio runs past the removal")
        return recut
