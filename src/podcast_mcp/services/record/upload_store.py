"""Rows of the record upload tables in the session sqlite file."""

from __future__ import annotations

import contextlib
import json
import threading
import time
from collections.abc import Callable, Container
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, NamedTuple

from podcast_mcp.services.record.upload_errors import RecordUploadError
from podcast_mcp.services.record.upload_marks import ROOM_TONE_TAKE_INDEX, LandMarks
from podcast_mcp.services.record.upload_params import RECORD_UPLOAD_MAX_PARTS
from podcast_mcp.services.record.upload_parts import PartRows
from podcast_mcp.services.record.upload_results import UploadFileRow
from podcast_mcp.services.record.upload_schema import FILE_COLUMN_MIGRATIONS, UPLOAD_SCHEMA
from podcast_mcp.services.session_sync import (
    cached_store,
    connect_session_db,
    open_store_operation,
    register_workspace_store,
    store_access,
)
from podcast_mcp.util.sqlite_open import close_sqlite_connection, sqlite_connection_finalizer
from podcast_mcp.util.sqlite_tx import add_missing_columns
from podcast_mcp.util.workspace_admission import WorkspaceRef


def _load_clipping(raw: Any) -> list[list[int]] | None:
    if raw is None:
        return None
    try:
        parsed = json.loads(str(raw))
    except ValueError:
        return None
    if not isinstance(parsed, list):
        return None
    return [[int(a), int(b)] for a, b in parsed]


def _load_int(raw: Any) -> int | None:
    return None if raw is None else int(raw)


def _load_flag(raw: Any) -> int:
    """0/1 flag column; NULL (rows from before the column existed) reads as 0, matching status()."""
    return int(raw or 0)


FileColumn = Literal["join_offset_ms", "clipping_regions", "clipping_truncated"]


class _FileColumnSpec(NamedTuple):
    select_sql: str
    upsert_sql: str
    # Decodes a stored or incoming value, so a replay is compared by value, not by serialization.
    decode: Callable[[Any], Any]


# Per-file metadata columns set from upload parts: select + upsert SQL and a value decoder.
_FILE_COLUMNS: dict[FileColumn, _FileColumnSpec] = {
    "join_offset_ms": _FileColumnSpec(
        """
        SELECT landed_ns, join_offset_ms AS current FROM record_upload_files
        WHERE session_id = ? AND take_index = ? AND participant_id = ?
          AND segment_index = ?
        """,
        """
        INSERT INTO record_upload_files (
          session_id, take_index, participant_id, segment_index, join_offset_ms
        ) VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(session_id, take_index, participant_id, segment_index)
        DO UPDATE SET join_offset_ms = excluded.join_offset_ms
        """,
        decode=_load_int,
    ),
    "clipping_regions": _FileColumnSpec(
        """
        SELECT landed_ns, clipping_regions AS current FROM record_upload_files
        WHERE session_id = ? AND take_index = ? AND participant_id = ?
          AND segment_index = ?
        """,
        """
        INSERT INTO record_upload_files (
          session_id, take_index, participant_id, segment_index, clipping_regions
        ) VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(session_id, take_index, participant_id, segment_index)
        DO UPDATE SET clipping_regions = excluded.clipping_regions
        """,
        decode=_load_clipping,
    ),
    "clipping_truncated": _FileColumnSpec(
        """
        SELECT landed_ns, clipping_truncated AS current FROM record_upload_files
        WHERE session_id = ? AND take_index = ? AND participant_id = ?
          AND segment_index = ?
        """,
        """
        INSERT INTO record_upload_files (
          session_id, take_index, participant_id, segment_index, clipping_truncated
        ) VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(session_id, take_index, participant_id, segment_index)
        DO UPDATE SET clipping_truncated = excluded.clipping_truncated
        """,
        decode=_load_flag,
    ),
}


def cached_record_upload_store(
    path: Path, *, workspace_ref: WorkspaceRef | Path | None = None
) -> RecordUploadStore:
    store = cached_store(
        path,
        kind="record_upload",
        factory=lambda: RecordUploadStore(path, workspace_ref=workspace_ref),
        workspace_ref=workspace_ref,
    )
    assert store is not None
    return store


@dataclass(frozen=True)
class LandRollbackKey:
    """Primary key of one ``record_land_rollbacks`` row."""

    session_id: str
    take_index: int
    participant_id: str
    segment_index: int
    file_sha256: str

    def params(self) -> tuple[str, int, str, int, str]:
        return (
            self.session_id,
            self.take_index,
            self.participant_id,
            self.segment_index,
            self.file_sha256,
        )


# Complete literal statements (no interpolation) so Bandit B608 stays clean; the
# placeholders take ``LandRollbackKey.params()`` in order.
_DELETE_LAND_ROLLBACK_SQL = (
    "DELETE FROM record_land_rollbacks WHERE session_id = ? AND take_index = ? "
    "AND participant_id = ? AND segment_index = ? AND file_sha256 = ?"
)
_NOTE_LAND_ROLLBACK_FAILURE_SQL = (
    "UPDATE record_land_rollbacks SET attempts = attempts + 1, retry_after_ns = ? "
    "WHERE session_id = ? AND take_index = ? AND participant_id = ? "
    "AND segment_index = ? AND file_sha256 = ?"
)


class RecordUploadStore(LandMarks, PartRows):
    def __init__(self, db_path: Path, *, workspace_ref: WorkspaceRef | Path | None = None) -> None:
        self.db_path = db_path
        with open_store_operation(db_path, workspace_ref) as admitted:
            self._workspace_ref = admitted
            db_path.parent.mkdir(parents=True, exist_ok=True)
            self._lock = threading.RLock()
            self._conn = connect_session_db(db_path, schema=UPLOAD_SCHEMA)
            self._connection_finalizer = sqlite_connection_finalizer(
                self, self._conn, lock=self._lock
            )
            try:
                with self._lock:
                    add_missing_columns(self._conn, "record_upload_files", FILE_COLUMN_MIGRATIONS)
            except BaseException:
                with contextlib.suppress(BaseException):
                    self.close()
                raise
        register_workspace_store(self, self._workspace_ref)

    def close(self) -> None:
        with self._lock:
            close_sqlite_connection(self._conn, self._connection_finalizer)

    def _set_file_column(
        self,
        column: FileColumn,
        value: int | str,
        *,
        label: str,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
    ) -> None:
        """Upsert one per-file column. After land only an identical replay passes."""
        spec = _FILE_COLUMNS[column]
        key = (session_id, take_index, participant_id, segment_index)
        with store_access(self._workspace_ref, self._lock):
            row = self._conn.execute(spec.select_sql, key).fetchone()
            if row is not None and row["landed_ns"] is not None:
                # A lost response makes the client re-send the final part:
                # the same value is a no-op, a different one is refused.
                if spec.decode(row["current"]) == spec.decode(value):
                    return
                raise RecordUploadError(f"{label} refused after land")
            self._conn.execute(spec.upsert_sql, (*key, value))

    def set_join_offset(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        join_offset_ms: int,
    ) -> None:
        self._set_file_column(
            "join_offset_ms",
            join_offset_ms,
            label="join_offset",
            session_id=session_id,
            take_index=take_index,
            participant_id=participant_id,
            segment_index=segment_index,
        )

    def set_clipping_regions(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        regions: list[list[int]],
    ) -> None:
        self._set_file_column(
            "clipping_regions",
            json.dumps(regions),
            label="clipping",
            session_id=session_id,
            take_index=take_index,
            participant_id=participant_id,
            segment_index=segment_index,
        )

    def set_clipping_truncated(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        truncated: bool,
    ) -> None:
        self._set_file_column(
            "clipping_truncated",
            int(truncated),
            label="clipping_truncated",
            session_id=session_id,
            take_index=take_index,
            participant_id=participant_id,
            segment_index=segment_index,
        )

    def set_expected_parts(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        expected_parts: int,
    ) -> None:
        if expected_parts < 1 or expected_parts > RECORD_UPLOAD_MAX_PARTS:
            raise RecordUploadError("invalid expected_parts")
        with store_access(self._workspace_ref, self._lock):
            existing = self._conn.execute(
                """
                SELECT expected_parts FROM record_upload_files
                WHERE session_id = ? AND take_index = ? AND participant_id = ?
                  AND segment_index = ?
                """,
                (session_id, take_index, participant_id, segment_index),
            ).fetchone()
            if (
                existing is not None
                and existing["expected_parts"] is not None
                and int(existing["expected_parts"]) != expected_parts
            ):
                raise RecordUploadError("expected_parts mismatch")
            self._conn.execute(
                """
                INSERT INTO record_upload_files (
                  session_id, take_index, participant_id, segment_index,
                  expected_parts
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(session_id, take_index, participant_id, segment_index)
                DO UPDATE SET expected_parts = excluded.expected_parts
                WHERE record_upload_files.expected_parts IS NULL
                   OR record_upload_files.expected_parts = excluded.expected_parts
                """,
                (
                    session_id,
                    take_index,
                    participant_id,
                    segment_index,
                    expected_parts,
                ),
            )

    def mark_file(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        file_sha256: str,
        byte_length: int,
        input_device: str | None = None,
        inbox_hold: str | None = None,
    ) -> None:
        now = time.time_ns()
        with store_access(self._workspace_ref, self._lock):
            self._conn.execute(
                """
                INSERT INTO record_upload_files (
                  session_id, take_index, participant_id, segment_index,
                  file_sha256, byte_length, acked_ns, input_device, inbox_hold
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id, take_index, participant_id, segment_index)
                DO UPDATE SET
                  file_sha256 = excluded.file_sha256,
                  byte_length = excluded.byte_length,
                  acked_ns = excluded.acked_ns,
                  input_device = COALESCE(
                    excluded.input_device,
                    CASE
                      WHEN record_upload_files.file_sha256 = excluded.file_sha256
                      THEN record_upload_files.input_device
                    END
                  ),
                  landed_ns = CASE
                    WHEN excluded.take_index = ?
                      OR record_upload_files.file_sha256 IS NOT excluded.file_sha256
                    THEN NULL
                    ELSE record_upload_files.landed_ns
                  END,
                  land_failed_ns = NULL,
                  land_conflict_reason = NULL,
                  inbox_hold = CASE
                    WHEN record_upload_files.file_sha256 = excluded.file_sha256
                      AND record_upload_files.inbox_hold IS NULL
                    THEN NULL
                    ELSE excluded.inbox_hold
                  END
                """,
                (
                    session_id,
                    take_index,
                    participant_id,
                    segment_index,
                    file_sha256,
                    byte_length,
                    now,
                    input_device,
                    inbox_hold,
                    ROOM_TONE_TAKE_INDEX,
                ),
            )

    def file_row(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
    ) -> UploadFileRow | None:
        with store_access(self._workspace_ref, self._lock):
            row = self._conn.execute(
                """
                SELECT file_sha256, byte_length, expected_parts, acked_ns,
                       join_offset_ms, clipping_regions, clipping_truncated,
                       landed_ns, land_failed_ns, inbox_hold
                FROM record_upload_files
                WHERE session_id = ? AND take_index = ? AND participant_id = ?
                  AND segment_index = ? AND acked_ns IS NOT NULL
                """,
                (session_id, take_index, participant_id, segment_index),
            ).fetchone()
        if row is None or row["acked_ns"] is None:
            return None
        join = row["join_offset_ms"]
        landed = row["landed_ns"]
        return {
            "file_sha256": str(row["file_sha256"]),
            "byte_length": int(row["byte_length"]),
            "expected_parts": (
                int(row["expected_parts"]) if row["expected_parts"] is not None else None
            ),
            "acked_ns": int(row["acked_ns"]),
            "join_offset_ms": int(join) if join is not None else 0,
            "clipping_regions": _load_clipping(row["clipping_regions"]),
            "clipping_truncated": bool(row["clipping_truncated"]),
            "landed": landed is not None,
            "land_failed": row["land_failed_ns"] is not None,
            "held": row["inbox_hold"] is not None and landed is None,
        }

    def tombstoned_takes(self, session_id: str) -> set[int]:
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(
                "SELECT take_index FROM record_take_tombstones WHERE session_id = ?",
                (session_id,),
            ).fetchall()
        return {int(row["take_index"]) for row in rows}

    def take_manifest_terminal(
        self, session_id: str, take_index: int, removed: Container[str]
    ) -> bool:
        """Whether every held part has a finished file. ``removed`` people's parts don't count."""
        with store_access(self._workspace_ref, self._lock):
            part_rows = self._conn.execute(
                """
                SELECT DISTINCT participant_id, segment_index FROM record_upload_parts
                WHERE session_id = ? AND take_index = ?
                """,
                (session_id, take_index),
            ).fetchall()
            file_rows = self._conn.execute(
                """
                SELECT participant_id, segment_index FROM record_upload_files
                WHERE session_id = ? AND take_index = ? AND acked_ns IS NOT NULL
                """,
                (session_id, take_index),
            ).fetchall()
        acked = {(str(row["participant_id"]), int(row["segment_index"])) for row in file_rows}
        pending = {
            (str(row["participant_id"]), int(row["segment_index"]))
            for row in part_rows
            if str(row["participant_id"]) not in removed
        }
        return pending <= acked

    def tombstone_take(self, session_id: str, take_index: int, *, restage: bool = False) -> None:
        now = time.time_ns()
        with store_access(self._workspace_ref, self._lock):
            already = self._conn.execute(
                """
                SELECT 1 FROM record_take_tombstones
                WHERE session_id = ? AND take_index = ?
                """,
                (session_id, take_index),
            ).fetchone()
            self._conn.execute(
                """
                INSERT INTO record_take_tombstones (session_id, take_index, tombstoned_ns)
                VALUES (?, ?, ?)
                ON CONFLICT(session_id, take_index) DO UPDATE SET tombstoned_ns = excluded.tombstoned_ns
                """,
                (session_id, take_index, now),
            )
            self._conn.execute(
                """
                DELETE FROM record_upload_parts
                WHERE session_id = ? AND take_index = ?
                """,
                (session_id, take_index),
            )
            self._conn.execute(
                """
                DELETE FROM record_upload_files
                WHERE session_id = ? AND take_index = ?
                """,
                (session_id, take_index),
            )
            self._forget_take_leftovers(session_id, take_index)
            if restage and already is None:
                self._conn.execute(
                    "UPDATE record_upload_files SET landed_ns = NULL WHERE session_id = ?",
                    (session_id,),
                )

    def delete_segment(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
    ) -> None:
        with store_access(self._workspace_ref, self._lock):
            self._conn.execute(
                """
                DELETE FROM record_upload_parts
                WHERE session_id = ? AND take_index = ? AND participant_id = ?
                  AND segment_index = ?
                """,
                (session_id, take_index, participant_id, segment_index),
            )
            self._conn.execute(
                """
                DELETE FROM record_upload_files
                WHERE session_id = ? AND take_index = ? AND participant_id = ?
                  AND segment_index = ?
                """,
                (session_id, take_index, participant_id, segment_index),
            )

    def defer_land_rollback(
        self,
        key: LandRollbackKey,
        *,
        raw_rel: str,
        raw_revision: list[Any],
        prior_json: str,
    ) -> None:
        """Persist a pending stale-ACK rollback; the first deferral wins."""
        with store_access(self._workspace_ref, self._lock):
            self._conn.execute(
                """
                INSERT INTO record_land_rollbacks
                  (session_id, take_index, participant_id, segment_index, file_sha256,
                   raw_rel, raw_revision, prior_json, deferred_ns)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT DO NOTHING
                """,
                (
                    *key.params(),
                    raw_rel,
                    json.dumps(raw_revision),
                    prior_json,
                    time.time_ns(),
                ),
            )

    def land_rollbacks(self, *, session_id: str) -> list[dict[str, Any]]:
        """Pending rollbacks for a session, oldest first; ``raw_revision`` is stored JSON text."""
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(
                """
                SELECT take_index, participant_id, segment_index, file_sha256, raw_rel,
                       raw_revision, prior_json, deferred_ns, attempts, retry_after_ns
                FROM record_land_rollbacks
                WHERE session_id = ?
                ORDER BY deferred_ns, rowid
                """,
                (session_id,),
            ).fetchall()
        return [dict(zip(row.keys(), row, strict=True)) for row in rows]

    def clear_land_rollback(self, key: LandRollbackKey) -> None:
        with store_access(self._workspace_ref, self._lock):
            self._conn.execute(_DELETE_LAND_ROLLBACK_SQL, key.params())

    def note_land_rollback_failure(self, key: LandRollbackKey, *, retry_after_ns: int) -> None:
        """Count a failed retry and hold the row back until *retry_after_ns*."""
        with store_access(self._workspace_ref, self._lock):
            self._conn.execute(_NOTE_LAND_ROLLBACK_FAILURE_SQL, (retry_after_ns, *key.params()))

    def clear_session_land_rollbacks(self, session_id: str) -> int:
        """Drop every deferred rollback of a room; returns how many rows were removed."""
        with store_access(self._workspace_ref, self._lock):
            cur = self._conn.execute(
                "DELETE FROM record_land_rollbacks WHERE session_id = ?", (session_id,)
            )
        return int(cur.rowcount)

    def status(
        self,
        *,
        session_id: str,
        participant_id: str | None = None,
        release: str | None = None,
    ) -> list[dict[str, Any]]:
        if participant_id is not None:
            part_sql = """
                SELECT take_index, participant_id, segment_index, part_seq
                FROM record_upload_parts
                WHERE session_id = ? AND participant_id = ?
                ORDER BY take_index, participant_id, segment_index, part_seq
                """
            file_sql = """
                SELECT take_index, participant_id, segment_index, file_sha256, byte_length,
                       expected_parts, acked_ns, join_offset_ms, clipping_regions,
                       clipping_truncated, landed_ns, land_failed_ns, land_conflict_reason,
                       input_device, inbox_hold
                FROM record_upload_files
                WHERE session_id = ? AND participant_id = ?
                """
            params: tuple[Any, ...] = (session_id, participant_id)
        else:
            part_sql = """
                SELECT take_index, participant_id, segment_index, part_seq
                FROM record_upload_parts
                WHERE session_id = ?
                ORDER BY take_index, participant_id, segment_index, part_seq
                """
            file_sql = """
                SELECT take_index, participant_id, segment_index, file_sha256, byte_length,
                       expected_parts, acked_ns, join_offset_ms, clipping_regions,
                       clipping_truncated, landed_ns, land_failed_ns, land_conflict_reason,
                       input_device, inbox_hold
                FROM record_upload_files
                WHERE session_id = ?
                """
            params = (session_id,)
        with store_access(self._workspace_ref, self._lock):
            part_rows = self._conn.execute(part_sql, params).fetchall()
            file_rows = self._conn.execute(file_sql, params).fetchall()
        tombstoned = self.tombstoned_takes(session_id)
        segments: dict[tuple[int, str, int], dict[str, Any]] = {}
        for row in part_rows:
            take = int(row["take_index"])
            if take in tombstoned:
                continue
            key = (take, str(row["participant_id"]), int(row["segment_index"]))
            slot = segments.setdefault(
                key,
                {
                    "take_index": key[0],
                    "participant_id": key[1],
                    "segment_index": key[2],
                    "acked_parts": [],
                    "file_ack": False,
                    "join_offset_ms": 0,
                    "landed": False,
                    "land_failed": False,
                    "expected_parts": None,
                },
            )
            slot["acked_parts"].append(int(row["part_seq"]))
        for row in file_rows:
            take = int(row["take_index"])
            if take in tombstoned:
                continue
            key = (take, str(row["participant_id"]), int(row["segment_index"]))
            slot = segments.setdefault(
                key,
                {
                    "take_index": key[0],
                    "participant_id": key[1],
                    "segment_index": key[2],
                    "acked_parts": [],
                    "file_ack": False,
                    "join_offset_ms": 0,
                    "landed": False,
                },
            )
            held = row["inbox_hold"] not in (None, release) and row["landed_ns"] is None
            slot["file_ack"] = row["acked_ns"] is not None and not held
            if row["file_sha256"] is not None:
                slot["file_sha256"] = str(row["file_sha256"])
            if row["byte_length"] is not None:
                slot["byte_length"] = int(row["byte_length"])
            join = row["join_offset_ms"]
            slot["join_offset_ms"] = int(join) if join is not None else 0
            slot["clipping_regions"] = _load_clipping(row["clipping_regions"])
            slot["clipping_truncated"] = bool(row["clipping_truncated"])
            slot["landed"] = row["landed_ns"] is not None
            slot["land_failed"] = row["land_failed_ns"] is not None
            if row["expected_parts"] is not None:
                slot["expected_parts"] = int(row["expected_parts"])
            if row["land_conflict_reason"] is not None:
                slot["land_conflict_reason"] = str(row["land_conflict_reason"])
            if row["input_device"] is not None:
                slot["input_device"] = str(row["input_device"])
        return list(segments.values())
