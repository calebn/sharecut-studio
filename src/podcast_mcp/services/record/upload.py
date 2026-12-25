"""Chunk ACK store for record keepers — same sqlite file as session sync."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, Literal, NamedTuple, Unpack

from typing_extensions import TypedDict

from podcast_mcp.models import EpisodeProject, record_artifacts_dir
from podcast_mcp.services.record.state import (
    MAX_REPORTED_SEGMENTS,
    REMOVED_SEND_SLACK_MS,
    ROOM_TONE_DURATION_SEC,
)
from podcast_mcp.services.record.upload_errors import RecordUploadError as RecordUploadError
from podcast_mcp.services.record.upload_lock import ingest_lock
from podcast_mcp.services.record.upload_marks import (
    ROOM_TONE_HELD_REASON as ROOM_TONE_HELD_REASON,
)
from podcast_mcp.services.record.upload_marks import (
    ROOM_TONE_KEPT_REASON as ROOM_TONE_KEPT_REASON,
)
from podcast_mcp.services.record.upload_marks import (
    ROOM_TONE_SEGMENT_INDEX as ROOM_TONE_SEGMENT_INDEX,
)
from podcast_mcp.services.record.upload_marks import (
    ROOM_TONE_TAKE_INDEX as ROOM_TONE_TAKE_INDEX,
)
from podcast_mcp.services.record.upload_marks import (
    ROOM_TONE_WAITING_REASONS,
    LandMarks,
)
from podcast_mcp.services.record.upload_results import UploadFileRow, UploadPartAck, UploadStatus
from podcast_mcp.services.record.upload_schema import FILE_COLUMN_MIGRATIONS, UPLOAD_SCHEMA
from podcast_mcp.services.record.upload_sweep import (
    pending_record_upload_bytes,
    sweep_stale_record_uploads,
)
from podcast_mcp.services.session_sync import (
    cached_store,
    connect_session_db,
    open_store_operation,
    register_workspace_store,
    store_access,
    sync_db_path,
)
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.body_limits import record_upload_max_part_bytes
from podcast_mcp.util.progress import progress_task
from podcast_mcp.util.sqlite_open import close_sqlite_connection, sqlite_connection_finalizer
from podcast_mcp.util.wav import pcm_wav_header
from podcast_mcp.util.workspace_admission import WorkspaceRef, operation, project_ref

KEEPER_SAMPLE_RATE = 48_000
KEEPER_BYTES_PER_MS = KEEPER_SAMPLE_RATE * 2 // 1000
JOIN_OFFSET_MAX_MS = 24 * 60 * 60 * 1000
# Encoder clip regions (sample peak) sent with a segment's final part.
CLIPPING_MAX_REGIONS = 100
CLIPPING_PARAM_MAX_CHARS = 4096
RECORD_UPLOAD_MAX_PARTS = 256
RECORD_UPLOAD_MAX_ASSEMBLED = 512 * 1024 * 1024
RECORD_UPLOAD_PENDING_QUOTA = 2 * RECORD_UPLOAD_MAX_ASSEMBLED
RECORD_UPLOAD_COPY_CHUNK = 1024 * 1024
UPLOAD_KIND_KEEPER = "keeper"
UPLOAD_KIND_ROOM_TONE = "room_tone"
# The one-minute bed plus slack for a late stop; sent as 30 s parts, so no part nears the part cap.
ROOM_TONE_MAX_DURATION_SEC = ROOM_TONE_DURATION_SEC + 10
ROOM_TONE_MAX_PCM_BYTES = KEEPER_SAMPLE_RATE * 2 * ROOM_TONE_MAX_DURATION_SEC
_SAFE_ID = re.compile(r"^p_[A-Za-z0-9]+$")
_SAFE_SESSION = re.compile(r"^[A-Za-z0-9._-]+$")


class UploadPartExtras(TypedDict, total=False):
    input_device: str


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_upload_index(value: int | str, *, name: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise RecordUploadError(f"invalid {name}") from exc
    if parsed < 0:
        raise RecordUploadError(f"invalid {name}")
    return parsed


def parse_join_offset_ms(value: int | str) -> int:
    parsed = parse_upload_index(value, name="join_offset_ms")
    if parsed > JOIN_OFFSET_MAX_MS:
        raise RecordUploadError("join_offset_ms too large")
    return parsed


def parse_clipping_regions(value: str) -> list[list[int]]:
    """Parse ``a-b,c-d`` (segment-relative ms) into ascending, disjoint spans."""
    text = str(value)
    if len(text) > CLIPPING_PARAM_MAX_CHARS:
        raise RecordUploadError("clipping too long")
    if not text:
        return []
    spans: list[list[int]] = []
    previous_end = 0
    for chunk in text.split(","):
        start_text, sep, end_text = chunk.partition("-")
        if not sep:
            raise RecordUploadError("clipping span needs start-end")
        start = parse_upload_index(start_text, name="clipping")
        end = parse_upload_index(end_text, name="clipping")
        if end <= start:
            raise RecordUploadError("clipping span must end after it starts")
        if end > JOIN_OFFSET_MAX_MS:
            raise RecordUploadError("clipping span too large")
        if start < previous_end:
            raise RecordUploadError("clipping spans must be ascending and disjoint")
        spans.append([start, end])
        previous_end = end
        if len(spans) > CLIPPING_MAX_REGIONS:
            raise RecordUploadError("too many clipping spans")
    return spans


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


def parse_participant_id(value: str) -> str:
    pid = str(value or "").strip()
    if pid != "p_host" and not _SAFE_ID.fullmatch(pid):
        raise RecordUploadError("invalid participant_id")
    return pid


def parse_session_id(value: str) -> str:
    sid = str(value or "").strip()
    if not _SAFE_SESSION.fullmatch(sid) or sid in {".", ".."}:
        raise RecordUploadError("invalid session_id")
    return sid


_INPUT_DEVICE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def parse_input_device(value: str | None) -> str | None:
    """An opaque input-device key, or None when absent or malformed; never a refusal."""
    text = (value or "").strip()
    return text if _INPUT_DEVICE.fullmatch(text) else None


def parse_upload_kind(value: str | None) -> str:
    raw = str(value or UPLOAD_KIND_KEEPER).strip().lower()
    if raw in ("", UPLOAD_KIND_KEEPER):
        return UPLOAD_KIND_KEEPER
    if raw == UPLOAD_KIND_ROOM_TONE:
        return UPLOAD_KIND_ROOM_TONE
    raise RecordUploadError("invalid kind")


def _valid_rollback_key(key: LandRollbackKey) -> LandRollbackKey:
    return LandRollbackKey(
        session_id=parse_session_id(key.session_id),
        take_index=parse_upload_index(key.take_index, name="take_index"),
        participant_id=parse_participant_id(key.participant_id),
        segment_index=parse_upload_index(key.segment_index, name="segment_index"),
        file_sha256=key.file_sha256,
    )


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


class RecordUploadStore(LandMarks):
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
                    existing = {
                        str(row["name"])
                        for row in self._conn.execute("PRAGMA table_info(record_upload_files)")
                    }
                    for name, ddl in FILE_COLUMN_MIGRATIONS.items():
                        if name not in existing:
                            self._conn.execute(
                                f"ALTER TABLE record_upload_files ADD COLUMN {name} {ddl}"
                            )
            except BaseException:
                with contextlib.suppress(BaseException):
                    self.close()
                raise
        register_workspace_store(self, self._workspace_ref)

    def close(self) -> None:
        with self._lock:
            close_sqlite_connection(self._conn, self._connection_finalizer)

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

    def take_part_sizes(
        self, *, session_id: str, take_index: int, participant_id: str
    ) -> list[tuple[int, int, int]]:
        """``(segment_index, part_seq, byte_length)`` for one person's parts of one take."""
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(
                """
                SELECT segment_index, part_seq, byte_length FROM record_upload_parts
                WHERE session_id = ? AND take_index = ? AND participant_id = ?
                """,
                (session_id, take_index, participant_id),
            ).fetchall()
        return [
            (int(row["segment_index"]), int(row["part_seq"]), int(row["byte_length"]))
            for row in rows
        ]

    def join_offset(
        self, *, session_id: str, take_index: int, participant_id: str, segment_index: int
    ) -> int | None:
        with store_access(self._workspace_ref, self._lock):
            row = self._conn.execute(
                _FILE_COLUMNS["join_offset_ms"].select_sql,
                (session_id, take_index, participant_id, segment_index),
            ).fetchone()
        return None if row is None else _load_int(row["current"])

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

    def take_manifest_terminal(self, session_id: str, take_index: int) -> bool:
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
        pending = {(str(row["participant_id"]), int(row["segment_index"])) for row in part_rows}
        return pending <= acked

    def tombstone_take(self, session_id: str, take_index: int) -> None:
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
            self._conn.execute(
                "DELETE FROM record_land_rollbacks WHERE session_id = ? AND take_index = ?",
                (session_id, take_index),
            )
            if already is None:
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


class RecordUploadService:
    def __init__(self, project: EpisodeProject, *, release: str | None = None) -> None:
        """``release`` names the guest inbox envelope whose held file this caller may see."""
        self._project = project
        self.release = release
        self._store = cached_record_upload_store(
            sync_db_path(project), workspace_ref=project_ref(project)
        )
        record_dir = record_artifacts_dir(project.workspace_dir)
        self._root = record_dir / "uploads"
        self._acked = record_dir / "acked"

    def ingest_lock(
        self, session_id: str, kind: str, participant_id: str
    ) -> AbstractContextManager[None]:
        return ingest_lock(self._project.workspace_path(), session_id, kind, participant_id)

    def status(self, *, session_id: str, participant_id: str | None = None) -> UploadStatus:
        sid = parse_session_id(session_id)
        pid = parse_participant_id(participant_id) if participant_id else None
        segments = [
            row
            for row in self._store.status(session_id=sid, participant_id=pid, release=self.release)
            if int(row["take_index"]) != ROOM_TONE_TAKE_INDEX
        ]
        for row in segments:
            row["acked_parts"] = [
                seq
                for seq in row["acked_parts"]
                if self._part_path(
                    sid,
                    int(row["take_index"]),
                    str(row["participant_id"]),
                    int(row["segment_index"]),
                    seq,
                    kind=UPLOAD_KIND_KEEPER,
                ).is_file()
            ]
        return {
            "session_id": sid,
            "segments": segments,
            "room_tone_status": self.room_tone_status(session_id=sid, participant_id=pid),
        }

    def room_tone_status(
        self, *, session_id: str, participant_id: str | None = None
    ) -> list[dict[str, Any]]:
        sid = parse_session_id(session_id)
        pid = parse_participant_id(participant_id) if participant_id else None
        return [
            {**row, "kind": UPLOAD_KIND_ROOM_TONE}
            for row in self._store.status(session_id=sid, participant_id=pid, release=self.release)
            if int(row["take_index"]) == ROOM_TONE_TAKE_INDEX
        ]

    def ingest_part(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        part_seq: int,
        data: bytes,
        digest: str,
        file_sha256: str | None = None,
        final: bool = False,
        expected_parts: int | None = None,
        join_offset_ms: int | None = None,
        kind: str | None = None,
        clipping: str | None = None,
        clipping_truncated: bool = False,
        removed_limit_ms: int | None = None,
        **extras: Unpack[UploadPartExtras],
    ) -> UploadPartAck:
        sid = parse_session_id(session_id)
        pid = parse_participant_id(participant_id)
        upload_kind = parse_upload_kind(kind)
        parse_upload_index(take_index, name="take_index")
        parse_upload_index(segment_index, name="segment_index")
        seq = parse_upload_index(part_seq, name="part_seq")
        with operation(project_ref(self._project)), self.ingest_lock(sid, upload_kind, pid):
            return self._ingest_part_locked(
                sid=sid,
                pid=pid,
                take_index=take_index,
                segment_index=segment_index,
                seq=seq,
                data=data,
                digest=digest,
                file_sha256=file_sha256,
                final=final,
                join_offset_ms=join_offset_ms,
                upload_kind=upload_kind,
                expected_parts=expected_parts,
                clipping=clipping,
                clipping_truncated=clipping_truncated,
                removed_limit_ms=removed_limit_ms,
                **extras,
            )

    def _ingest_part_locked(
        self,
        *,
        sid: str,
        pid: str,
        take_index: int,
        segment_index: int,
        seq: int,
        data: bytes,
        digest: str,
        file_sha256: str | None,
        final: bool,
        expected_parts: int | None,
        join_offset_ms: int | None,
        upload_kind: str,
        clipping: str | None = None,
        clipping_truncated: bool = False,
        removed_limit_ms: int | None = None,
        **extras: Unpack[UploadPartExtras],
    ) -> UploadPartAck:
        if upload_kind == UPLOAD_KIND_ROOM_TONE:
            take = ROOM_TONE_TAKE_INDEX
            segment = ROOM_TONE_SEGMENT_INDEX
            if join_offset_ms is not None:
                raise RecordUploadError("join_offset_ms not allowed for room tone")
            if clipping is not None or clipping_truncated:
                raise RecordUploadError("clipping not allowed for room tone")
        else:
            take = parse_upload_index(take_index, name="take_index")
            segment = parse_upload_index(segment_index, name="segment_index")
        declared_parts = (
            parse_upload_index(expected_parts, name="expected_parts")
            if expected_parts is not None
            else None
        )
        if upload_kind == UPLOAD_KIND_ROOM_TONE:
            declared_parts = None
        else:
            if final and declared_parts is None:
                # Older recording tabs omit the count. Their final sequence still
                # gives an exact count, while the stored manifest (if present)
                # remains authoritative through set_expected_parts below.
                declared_parts = seq + 1
            if declared_parts is not None and seq >= declared_parts:
                raise RecordUploadError("part_seq exceeds expected_parts")
        if clipping is not None and not final:
            raise RecordUploadError("clipping only on the final part")
        if clipping_truncated and clipping is None:
            raise RecordUploadError("clipping_truncated needs clipping")
        clip_regions = parse_clipping_regions(clipping) if clipping is not None else None
        payload = bytes(data or b"")
        offset: int | None = None
        if join_offset_ms is not None:
            offset = parse_join_offset_ms(join_offset_ms)
        if seq >= RECORD_UPLOAD_MAX_PARTS:
            raise RecordUploadError("too many parts")
        if upload_kind == UPLOAD_KIND_ROOM_TONE and len(payload) > ROOM_TONE_MAX_PCM_BYTES:
            raise RecordUploadError("room tone too large")
        if len(payload) > record_upload_max_part_bytes():
            raise RecordUploadError("part too large")
        if final and not file_sha256:
            raise RecordUploadError("file_sha256 required")
        if not payload and not final:
            raise RecordUploadError("empty part")
        if payload and digest != sha256_hex(payload):
            raise RecordUploadError("sha256 mismatch")
        if removed_limit_ms is not None:
            self._refuse_past_removal(
                (sid, take, pid, segment), seq, len(payload), offset, removed_limit_ms
            )
        if payload:
            # Before anything is written: a refused part must not pin the part count.
            self.refuse_changed_part((sid, take, pid, segment), seq, digest, upload_kind)
        if declared_parts is not None:
            self._store.set_expected_parts(
                session_id=sid,
                take_index=take,
                participant_id=pid,
                segment_index=segment,
                expected_parts=declared_parts,
            )
        if payload:
            expected = digest
            path = self._part_path(sid, take, pid, segment, seq, kind=upload_kind)
            known = self._store.part_sha256(
                session_id=sid,
                take_index=take,
                participant_id=pid,
                segment_index=segment,
                part_seq=seq,
            )
            if upload_kind == UPLOAD_KIND_ROOM_TONE:
                existing_file = self._store.file_row(
                    session_id=sid, take_index=take, participant_id=pid, segment_index=segment
                )
                different_part = known is not None and known != expected
                different_file = (
                    existing_file is not None
                    and file_sha256
                    and existing_file["file_sha256"] != file_sha256
                )
                if different_part or different_file:
                    self._clear_room_tone(sid, pid)
                    known = None
                held = sum(
                    int(row["byte_length"])
                    for row in self._store.parts(
                        session_id=sid, take_index=take, participant_id=pid, segment_index=segment
                    )
                    if int(row["part_seq"]) != seq
                )
                if held + len(payload) > ROOM_TONE_MAX_PCM_BYTES:
                    raise RecordUploadError("room tone too large")
            if known is None or not path.is_file():
                sweep_stale_record_uploads(self._root)
                pending = pending_record_upload_bytes(self._root)
                if pending + len(payload) > RECORD_UPLOAD_PENDING_QUOTA:
                    raise RecordUploadError("pending upload quota exceeded")

                def register_part(_temp: Path) -> None:
                    self._store.put_part(
                        session_id=sid,
                        take_index=take,
                        participant_id=pid,
                        segment_index=segment,
                        part_seq=seq,
                        digest=expected,
                        byte_length=len(payload),
                    )

                atomic_write(
                    path,
                    lambda handle: handle.write(payload),
                    creation_mode=0o666,
                    prepare_temp=register_part,
                )
        if (
            final
            and declared_parts is not None
            and len(
                self._store.parts(
                    session_id=sid, take_index=take, participant_id=pid, segment_index=segment
                )
            )
            != declared_parts
        ):
            raise RecordUploadError("expected_parts incomplete")
        if offset is not None:
            self._store.set_join_offset(
                session_id=sid,
                take_index=take,
                participant_id=pid,
                segment_index=segment,
                join_offset_ms=offset,
            )
        if clip_regions is not None:
            self._store.set_clipping_regions(
                session_id=sid,
                take_index=take,
                participant_id=pid,
                segment_index=segment,
                regions=clip_regions,
            )
            self._store.set_clipping_truncated(
                session_id=sid,
                take_index=take,
                participant_id=pid,
                segment_index=segment,
                truncated=clipping_truncated,
            )
        newly_acked = rearmed = False
        if final:
            newly_acked = self._assemble(
                session_id=sid,
                take_index=take,
                participant_id=pid,
                segment_index=segment,
                file_sha256=str(file_sha256),
                kind=upload_kind,
                input_device=extras.get("input_device")
                if upload_kind == UPLOAD_KIND_ROOM_TONE
                else None,
            )
            rearmed = not newly_acked and self._resend_room_tone(sid, pid, upload_kind, file_sha256)
        existing = self._store.file_row(
            session_id=sid, take_index=take, participant_id=pid, segment_index=segment
        )
        return {
            "acked": True,
            "take_index": take,
            "participant_id": pid,
            "segment_index": segment,
            "part_seq": seq,
            "file_ack": bool(newly_acked or (existing and not existing["held"])),
            "landed": bool(existing and existing.get("landed")),
            "land_failed": bool(existing and existing.get("land_failed")),
            "newly_acked": newly_acked,
            "rearmed": rearmed,
            "kind": upload_kind,
        }

    def refuse_changed_part(
        self, key: tuple[str, int, str, int], seq: int, digest: str | int, kind: str
    ) -> None:
        """Raise when a keeper part differs from the one already held. Room tone is replaced."""
        if kind == UPLOAD_KIND_ROOM_TONE or not digest:
            return
        session_id, take_index, participant_id, segment_index = key
        known = self._store.part_sha256(
            session_id=session_id,
            take_index=take_index,
            participant_id=participant_id,
            segment_index=segment_index,
            part_seq=seq,
        )
        if known is not None and known != digest:
            raise RecordUploadError("part hash mismatch")

    def _refuse_past_removal(
        self,
        key: tuple[str, int, str, int],
        seq: int,
        size: int,
        join_offset_ms: int | None,
        limit_ms: int,
    ) -> None:
        """Bound a removed guest's part by the recording time before the removal.

        Call under the ingest lock, before anything is written.
        """
        session_id, take_index, participant_id, segment_index = key
        if join_offset_ms is None:
            raise RecordUploadError("join_offset_ms required")
        if segment_index >= MAX_REPORTED_SEGMENTS:
            raise RecordUploadError("segment_index too large")
        stored = self._store.join_offset(
            session_id=session_id,
            take_index=take_index,
            participant_id=participant_id,
            segment_index=segment_index,
        )
        if stored is not None and stored != join_offset_ms:
            raise RecordUploadError("join_offset_ms mismatch")
        others = [
            (segment, byte_length)
            for segment, part_seq, byte_length in self._store.take_part_sizes(
                session_id=session_id, take_index=take_index, participant_id=participant_id
            )
            if not (size and (segment, part_seq) == (segment_index, seq))
        ]
        segment_bytes = size + sum(length for segment, length in others if segment == segment_index)
        take_bytes = size + sum(length for _segment, length in others)
        if (
            join_offset_ms * KEEPER_BYTES_PER_MS + segment_bytes
            > (limit_ms + 1) * KEEPER_BYTES_PER_MS
            or take_bytes > (limit_ms + REMOVED_SEND_SLACK_MS) * KEEPER_BYTES_PER_MS
        ):
            raise RecordUploadError("audio runs past the removal")

    def _resend_room_tone(self, sid: str, pid: str, kind: str, file_sha256: str | None) -> bool:
        if kind != UPLOAD_KIND_ROOM_TONE:
            return False
        self._drop_room_tone_parts(sid, pid)
        return self._store.rearm_room_tone(sid, pid, str(file_sha256))

    def _part_path(
        self,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        part_seq: int,
        *,
        kind: str = UPLOAD_KIND_KEEPER,
    ) -> Path:
        if kind == UPLOAD_KIND_ROOM_TONE:
            return self._root / session_id / "room_tone" / participant_id / f"{part_seq}.part"
        return (
            self._root
            / session_id
            / str(take_index)
            / participant_id
            / str(segment_index)
            / f"{part_seq}.part"
        )

    def acked_wav(
        self,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
    ) -> Path:
        sid = parse_session_id(session_id)
        pid = parse_participant_id(participant_id)
        take = parse_upload_index(take_index, name="take_index")
        segment = parse_upload_index(segment_index, name="segment_index")
        kind = UPLOAD_KIND_ROOM_TONE if take == ROOM_TONE_TAKE_INDEX else UPLOAD_KIND_KEEPER
        return self._acked_path(sid, take, pid, segment, kind=kind)

    def tombstoned_takes(self, session_id: str) -> set[int]:
        return self._store.tombstoned_takes(parse_session_id(session_id))

    def segment_last_activity_ms(
        self, session_id: str, take_index: int, participant_id: str, segment_index: int
    ) -> int | None:
        """Wall time (ms) of the newest part saved for a segment; None if no part file is left."""
        folder = self._root / parse_session_id(session_id) / str(take_index) / participant_id
        folder = folder / str(segment_index)
        newest: float | None = None
        try:
            paths = list(folder.glob("*.part"))
        except OSError:
            return None
        for path in paths:
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue  # a part finished or was cleaned up between the listing and the stat
            newest = mtime if newest is None else max(newest, mtime)
        return None if newest is None else int(newest * 1000)

    def take_manifest_terminal(self, session_id: str, take_index: int) -> bool:
        return self._store.take_manifest_terminal(
            parse_session_id(session_id),
            parse_upload_index(take_index, name="take_index"),
        )

    def tombstone_take(self, session_id: str, take_index: int) -> None:
        sid = parse_session_id(session_id)
        take = parse_upload_index(take_index, name="take_index")
        with operation(project_ref(self._project)):
            root = self._acked / sid / str(take)
            if root.is_dir():
                for path in root.rglob("*"):
                    if path.is_file():
                        path.unlink(missing_ok=True)
            parts_root = self._root / sid / str(take)
            if parts_root.is_dir():
                for path in parts_root.rglob("*"):
                    if path.is_file():
                        path.unlink(missing_ok=True)
            self._store.tombstone_take(sid, take)

    def revoke_room_tone(self, session_id: str, participant_id: str) -> None:
        sid = parse_session_id(session_id)
        pid = parse_participant_id(participant_id)
        with (
            operation(project_ref(self._project)),
            self.ingest_lock(sid, UPLOAD_KIND_ROOM_TONE, pid),
        ):
            self._clear_room_tone(sid, pid)
            self._store.note_room_tone_revoked(sid, pid)

    def room_tone_revoked(
        self, key: tuple[str, int, str, int], file_sha256: str, completed_ns: int
    ) -> bool:
        """Whether a bed the guest inbox completed at *completed_ns* was revoked here since.

        Never so for bytes the direct route has stored again.
        """
        if key[1] != ROOM_TONE_TAKE_INDEX:
            return False
        revoked_ns = self._store.room_tone_revoked_ns(key[0], key[2])
        if revoked_ns is None or completed_ns > revoked_ns:
            return False
        row = self._store.file_row(
            session_id=key[0],
            take_index=key[1],
            participant_id=key[2],
            segment_index=ROOM_TONE_SEGMENT_INDEX,
        )
        return row is None or row["held"] or row["file_sha256"] != file_sha256

    def claim_hold(self, key: tuple[str, int, str, int], file_sha256: str, envelope: str) -> None:
        self._store.claim_hold(key, file_sha256, envelope)

    def drop_part_files(
        self,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        *,
        kind: str = UPLOAD_KIND_KEEPER,
    ) -> None:
        """Delete the part files of a segment whose whole file is stored."""
        first = self._part_path(session_id, take_index, participant_id, segment_index, 0, kind=kind)
        for path in first.parent.glob("*"):
            if path.is_file():
                path.unlink(missing_ok=True)

    def _drop_room_tone_parts(self, session_id: str, participant_id: str) -> None:
        self.drop_part_files(
            session_id,
            ROOM_TONE_TAKE_INDEX,
            participant_id,
            ROOM_TONE_SEGMENT_INDEX,
            kind=UPLOAD_KIND_ROOM_TONE,
        )

    def _clear_room_tone(self, session_id: str, participant_id: str) -> None:
        take = ROOM_TONE_TAKE_INDEX
        segment = ROOM_TONE_SEGMENT_INDEX
        self._drop_room_tone_parts(session_id, participant_id)
        acked = self._acked_path(
            session_id, take, participant_id, segment, kind=UPLOAD_KIND_ROOM_TONE
        )
        acked.unlink(missing_ok=True)
        tmp = acked.with_suffix(".wav.tmp")
        tmp.unlink(missing_ok=True)
        self._store.delete_segment(
            session_id=session_id,
            take_index=take,
            participant_id=participant_id,
            segment_index=segment,
        )

    def mark_landed(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        expected_sha256: str | None = None,
    ) -> bool:
        return self._store.mark_landed(
            session_id=parse_session_id(session_id),
            take_index=parse_upload_index(take_index, name="take_index"),
            participant_id=parse_participant_id(participant_id),
            segment_index=parse_upload_index(segment_index, name="segment_index"),
            expected_sha256=expected_sha256,
        )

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
        return self._store.mark_land_failed(
            session_id=parse_session_id(session_id),
            take_index=parse_upload_index(take_index, name="take_index"),
            participant_id=parse_participant_id(participant_id),
            segment_index=parse_upload_index(segment_index, name="segment_index"),
            expected_sha256=expected_sha256,
            reason=reason,
        )

    def landed_input_device(
        self, session_id: str, participant_id: str, sha_prefix: str
    ) -> str | None:
        return self._store.landed_input_device(
            parse_session_id(session_id), parse_participant_id(participant_id), sha_prefix
        )

    def clear_session_room_tone_landed(self, session_id: str) -> int:
        return self._store.clear_session_room_tone_landed(parse_session_id(session_id))

    def mark_land_held(
        self, *, session_id: str, participant_id: str, file_sha256: str, reason: str
    ) -> bool:
        if reason not in ROOM_TONE_WAITING_REASONS:
            raise RecordUploadError(f"not a held room-tone reason: {reason}")
        return self._store.mark_land_held(
            session_id=parse_session_id(session_id),
            participant_id=parse_participant_id(participant_id),
            file_sha256=file_sha256,
            reason=reason,
        )

    def acked_file_sha256(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
    ) -> str | None:
        """The current ACK generation's whole-file SHA-256, or None if un-ACKed.

        A re-ACK (replacement upload) or a revoke changes this between when
        landing copies bytes and when it registers them in the project, so
        callers compare this against the hash captured at copy time (#366).
        """
        row = self._store.file_row(
            session_id=parse_session_id(session_id),
            take_index=parse_upload_index(take_index, name="take_index"),
            participant_id=parse_participant_id(participant_id),
            segment_index=parse_upload_index(segment_index, name="segment_index"),
        )
        if row is None:
            return None
        return str(row["file_sha256"])

    def defer_land_rollback(
        self,
        key: LandRollbackKey,
        *,
        raw_rel: str,
        raw_revision: list[Any],
        prior_json: str,
    ) -> None:
        self._store.defer_land_rollback(
            _valid_rollback_key(key),
            raw_rel=raw_rel,
            raw_revision=raw_revision,
            prior_json=prior_json,
        )

    def land_rollbacks(self, *, session_id: str) -> list[dict[str, Any]]:
        return self._store.land_rollbacks(session_id=parse_session_id(session_id))

    def clear_land_rollback(self, key: LandRollbackKey) -> None:
        self._store.clear_land_rollback(_valid_rollback_key(key))

    def note_land_rollback_failure(self, key: LandRollbackKey, *, retry_after_ns: int) -> None:
        self._store.note_land_rollback_failure(
            _valid_rollback_key(key), retry_after_ns=retry_after_ns
        )

    def clear_session_land_rollbacks(self, session_id: str) -> int:
        return self._store.clear_session_land_rollbacks(parse_session_id(session_id))

    def _acked_path(
        self,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        *,
        kind: str = UPLOAD_KIND_KEEPER,
    ) -> Path:
        if kind == UPLOAD_KIND_ROOM_TONE:
            return self._acked / session_id / "room_tone" / f"{participant_id}.wav"
        return self._acked / session_id / str(take_index) / participant_id / f"{segment_index}.wav"

    def _assemble(
        self,
        *,
        session_id: str,
        take_index: int,
        participant_id: str,
        segment_index: int,
        file_sha256: str,
        kind: str = UPLOAD_KIND_KEEPER,
        input_device: str | None = None,
    ) -> bool:
        existing = self._store.file_row(
            session_id=session_id,
            take_index=take_index,
            participant_id=participant_id,
            segment_index=segment_index,
        )
        dest = self._acked_path(session_id, take_index, participant_id, segment_index, kind=kind)
        if (
            existing
            and existing["file_sha256"] == file_sha256
            and (dest.is_file() or (kind != UPLOAD_KIND_ROOM_TONE and not existing["held"]))
        ):
            released = False
            if dest.is_file() or existing["landed"]:
                released = self._store.release_hold(
                    session_id, take_index, participant_id, segment_index, file_sha256
                )
                self.drop_part_files(
                    session_id, take_index, participant_id, segment_index, kind=kind
                )
            return released
        parts = self._store.parts(
            session_id=session_id,
            take_index=take_index,
            participant_id=participant_id,
            segment_index=segment_index,
        )
        if not parts:
            raise RecordUploadError("missing parts")
        expected_seq = list(range(len(parts)))
        got_seq = [row["part_seq"] for row in parts]
        if got_seq != expected_seq:
            raise RecordUploadError("part gap")
        total_pcm = sum(int(row["byte_length"]) for row in parts)
        if kind == UPLOAD_KIND_ROOM_TONE and total_pcm > ROOM_TONE_MAX_PCM_BYTES:
            raise RecordUploadError("room tone too large")
        if total_pcm + 44 > RECORD_UPLOAD_MAX_ASSEMBLED:
            raise RecordUploadError("assembled file too large")
        header = pcm_wav_header(total_pcm, KEEPER_SAMPLE_RATE)
        digest = ""

        def write_assembled(out: IO[bytes]) -> None:
            nonlocal digest
            hasher = hashlib.sha256()
            with progress_task(
                "record_upload_assemble",
                "Assembling full-quality recording",
                total=len(parts),
            ) as progress:
                out.write(header)
                hasher.update(header)
                for row in parts:
                    part_path = self._part_path(
                        session_id,
                        take_index,
                        participant_id,
                        segment_index,
                        row["part_seq"],
                        kind=kind,
                    )
                    if not part_path.is_file():
                        raise RecordUploadError("missing parts")
                    part_hasher = hashlib.sha256()
                    remaining = int(row["byte_length"])
                    with part_path.open("rb") as src:
                        while True:
                            chunk = src.read(RECORD_UPLOAD_COPY_CHUNK)
                            if not chunk:
                                break
                            remaining -= len(chunk)
                            if remaining < 0:
                                raise RecordUploadError("part corrupt")
                            part_hasher.update(chunk)
                            hasher.update(chunk)
                            out.write(chunk)
                    if remaining != 0 or part_hasher.hexdigest() != row["sha256"]:
                        raise RecordUploadError("part corrupt")
                    progress.advance()
            digest = hasher.hexdigest()
            if digest != file_sha256:
                raise RecordUploadError("file sha256 mismatch")

        atomic_write(dest, write_assembled, creation_mode=0o666)
        self._store.mark_file(
            session_id=session_id,
            take_index=take_index,
            participant_id=participant_id,
            segment_index=segment_index,
            file_sha256=digest,
            byte_length=total_pcm + 44,
            input_device=input_device,
        )
        for row in parts:
            self._part_path(
                session_id,
                take_index,
                participant_id,
                segment_index,
                row["part_seq"],
                kind=kind,
            ).unlink(missing_ok=True)
        return True
