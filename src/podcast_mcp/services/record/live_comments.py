"""Dedicated live-comment rows in the same session-sync sqlite file."""

from __future__ import annotations

import contextlib
import re
import sqlite3
import threading
import time
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any, Literal, cast

from podcast_mcp.edits.comments import COMMENT_BODY_MAX
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record.event_filter import is_marker_comment
from podcast_mcp.services.record.live_comments_results import LiveCommentRow
from podcast_mcp.services.session_sync import (
    cached_store,
    connect_session_db,
    open_store_operation,
    register_workspace_store,
    store_access,
    sync_db_path,
)
from podcast_mcp.util.sqlite_open import close_sqlite_connection, sqlite_connection_finalizer
from podcast_mcp.util.sqlite_tx import add_missing_columns
from podcast_mcp.util.workspace_admission import WorkspaceRef, project_ref

RECORD_LIVE_COMMENT_MAX = 500
LIVE_COMMENT_ID_PREFIX = "live-"
_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
LiveCommentVisibility = Literal["everyone", "hosts"]
_VALID_VISIBILITIES: frozenset[str] = frozenset({"everyone", "hosts"})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS record_live_comments (
  session_id TEXT NOT NULL,
  comment_id TEXT NOT NULL,
  take_index INTEGER NOT NULL,
  recording_ms INTEGER NOT NULL,
  pressed_wall_ms INTEGER NOT NULL,
  author TEXT NOT NULL,
  body TEXT NOT NULL,
  created_ns INTEGER NOT NULL,
  landed_ns INTEGER,
  visibility TEXT,
  PRIMARY KEY (session_id, comment_id)
);
"""


# Landed comments a room's snapshot still lists, newest kept; unlanded ones are never dropped.
_ROOM_LANDED_COMMENTS_MAX = 500


def _room_comment_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The room's comments for its list: every unlanded row and the latest landed ones.

    A saved take keeps its comments in the room (#5637). The landed rows are capped so a
    long room's snapshot stays bounded; the oldest saved takes' comments drop first.
    """
    landed = [i for i, row in enumerate(rows) if row["landed_ns"] is not None]
    dropped = set(landed[: max(0, len(landed) - _ROOM_LANDED_COMMENTS_MAX)])
    return [row for i, row in enumerate(rows) if i not in dropped]


def as_hosts_only_if_unpinned(row: LiveCommentRow) -> LiveCommentRow:
    if row.get("visibility") is not None or is_marker_comment(row):
        return row
    return {**row, "visibility": "hosts"}


class RecordLiveCommentError(ValueError):
    """Reject a live comment upsert."""


def parse_comment_id(value: str) -> str:
    cid = str(value or "").strip()
    if not cid.startswith(LIVE_COMMENT_ID_PREFIX) or not _SAFE_ID.fullmatch(cid):
        raise RecordLiveCommentError("invalid comment id")
    return cid


def cached_record_live_comment_store(
    path: Path, *, workspace_ref: WorkspaceRef | Path | None = None
) -> RecordLiveCommentStore:
    store = cached_store(
        path,
        kind="record_live_comment",
        factory=lambda: RecordLiveCommentStore(path, workspace_ref=workspace_ref),
        workspace_ref=workspace_ref,
    )
    assert store is not None
    return store


def live_comment_store_for(project: EpisodeProject) -> RecordLiveCommentStore:
    return cached_record_live_comment_store(
        sync_db_path(project), workspace_ref=project_ref(project)
    )


def upsert_live_comment(
    conn: sqlite3.Connection,
    *,
    session_id: str,
    comment_id: str,
    take_index: int,
    recording_ms: int,
    pressed_wall_ms: int,
    author: str,
    body: str,
    visibility: LiveCommentVisibility | None = None,
) -> str:
    """Insert or update one live comment row; returns its id.

    Caller serializes: the store's lock, or the record ``SyncStore`` transaction that
    journals the Comment.
    """
    cid = parse_comment_id(comment_id)
    text = (body or "").strip()
    if not text:
        raise RecordLiveCommentError("comment body is required")
    if len(text) > COMMENT_BODY_MAX:
        raise RecordLiveCommentError("comment body exceeds limit")
    who = (author or "").strip()
    if not who:
        raise RecordLiveCommentError("author is required")
    if visibility is not None and (
        not isinstance(visibility, str) or visibility not in _VALID_VISIBILITIES
    ):
        raise RecordLiveCommentError("invalid comment visibility")
    now_ns = time.time_ns()
    existing = conn.execute(
        """
        SELECT comment_id, landed_ns, author FROM record_live_comments
        WHERE session_id = ? AND comment_id = ?
        """,
        (session_id, cid),
    ).fetchone()
    if existing is None:
        count = int(
            conn.execute(
                """
                SELECT COUNT(*) AS n FROM record_live_comments
                WHERE session_id = ? AND landed_ns IS NULL
                """,
                (session_id,),
            ).fetchone()["n"]
        )
        if count >= RECORD_LIVE_COMMENT_MAX:
            raise RecordLiveCommentError("too many live comments")
        conn.execute(
            """
            INSERT INTO record_live_comments (
              session_id, comment_id, take_index, recording_ms,
              pressed_wall_ms, author, body, created_ns, landed_ns, visibility
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
            """,
            (
                session_id,
                cid,
                take_index,
                recording_ms,
                pressed_wall_ms,
                who,
                text,
                now_ns,
                visibility,
            ),
        )
    elif existing["landed_ns"] is None:
        if str(existing["author"]) != who:
            raise RecordLiveCommentError("comment belongs to another participant")
        conn.execute(
            """
            UPDATE record_live_comments
            SET take_index = ?, recording_ms = ?, pressed_wall_ms = ?,
                body = ?, visibility = ?
            WHERE session_id = ? AND comment_id = ? AND landed_ns IS NULL
            """,
            (
                take_index,
                recording_ms,
                pressed_wall_ms,
                text,
                visibility,
                session_id,
                cid,
            ),
        )
    return cid


class RecordLiveCommentStore:
    def __init__(self, db_path: Path, *, workspace_ref: WorkspaceRef | Path | None = None) -> None:
        self.db_path = db_path
        with open_store_operation(db_path, workspace_ref) as admitted:
            self._workspace_ref = admitted
            db_path.parent.mkdir(parents=True, exist_ok=True)
            self._lock = threading.RLock()
            self._conn = connect_session_db(db_path, schema=_SCHEMA)
            self._connection_finalizer = sqlite_connection_finalizer(
                self, self._conn, lock=self._lock
            )
            try:
                with self._lock:
                    add_missing_columns(self._conn, "record_live_comments", {"visibility": "TEXT"})
            except BaseException:
                with contextlib.suppress(BaseException):
                    self.close()
                raise
        register_workspace_store(self, self._workspace_ref)

    def close(self) -> None:
        with self._lock:
            close_sqlite_connection(self._conn, self._connection_finalizer)

    def clear_all(self, project_comment_ids: Collection[str]) -> None:
        with store_access(self._workspace_ref, self._lock):
            self._conn.execute("DELETE FROM record_live_comments WHERE visibility IS NOT 'hosts'")
            unlanded = self._conn.execute(
                "SELECT comment_id FROM record_live_comments WHERE landed_ns IS NULL"
            ).fetchall()
            self._conn.executemany(
                "DELETE FROM record_live_comments WHERE comment_id = ? AND landed_ns IS NULL",
                [
                    (row["comment_id"],)
                    for row in unlanded
                    if row["comment_id"] not in project_comment_ids
                ],
            )

    def pin_unpinned_to_hosts(self, session_id: str) -> None:
        with store_access(self._workspace_ref, self._lock):
            self._conn.executemany(
                """
                UPDATE record_live_comments SET visibility = 'hosts'
                WHERE session_id = ? AND comment_id = ?
                """,
                [(session_id, cid) for cid in self._unpinned_note_ids(session_id)],
            )

    def _unpinned_note_ids(self, session_id: str) -> list[str]:
        rows = self._conn.execute(
            """
            SELECT comment_id, body FROM record_live_comments
            WHERE session_id = ? AND visibility IS NULL
            """,
            (session_id,),
        ).fetchall()
        return [str(row["comment_id"]) for row in rows if not is_marker_comment(dict(row))]

    def upsert(
        self,
        *,
        session_id: str,
        comment_id: str,
        take_index: int,
        recording_ms: int,
        pressed_wall_ms: int,
        author: str,
        body: str,
        visibility: LiveCommentVisibility | None = None,
    ) -> Mapping[str, Any]:
        with store_access(self._workspace_ref, self._lock):
            cid = upsert_live_comment(
                self._conn,
                session_id=session_id,
                comment_id=comment_id,
                take_index=take_index,
                recording_ms=recording_ms,
                pressed_wall_ms=pressed_wall_ms,
                author=author,
                body=body,
                visibility=visibility,
            )
        return self.get(session_id, cid) or {}

    def get(self, session_id: str, comment_id: str) -> LiveCommentRow | None:
        with store_access(self._workspace_ref, self._lock):
            row = self._conn.execute(
                """
                SELECT session_id, comment_id, take_index, recording_ms,
                       pressed_wall_ms, author, body, created_ns, landed_ns, visibility
                FROM record_live_comments
                WHERE session_id = ? AND comment_id = ?
                """,
                (session_id, comment_id),
            ).fetchone()
        return cast(LiveCommentRow, dict(row)) if row is not None else None

    def list_for_session(self, session_id: str) -> list[dict[str, Any]]:
        """The room's live comments, take by take in recording order; landed ones capped."""
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(
                """
                SELECT session_id, comment_id, take_index, recording_ms,
                       pressed_wall_ms, author, body, created_ns, landed_ns, visibility
                FROM record_live_comments
                WHERE session_id = ?
                ORDER BY take_index, recording_ms, created_ns
                """,
                (session_id,),
            ).fetchall()
        return _room_comment_rows([dict(row) for row in rows])

    def list_unlanded(self, session_id: str) -> list[LiveCommentRow]:
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(
                """
                SELECT session_id, comment_id, take_index, recording_ms,
                       pressed_wall_ms, author, body, created_ns, landed_ns, visibility
                FROM record_live_comments
                WHERE session_id = ? AND landed_ns IS NULL
                ORDER BY recording_ms, created_ns
                """,
                (session_id,),
            ).fetchall()
        return [cast(LiveCommentRow, dict(row)) for row in rows]

    def hosts_only_ids(self, unshared_session_id: str | None) -> set[str]:
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(
                "SELECT comment_id FROM record_live_comments WHERE visibility = 'hosts'"
            ).fetchall()
            unpinned = self._unpinned_note_ids(unshared_session_id) if unshared_session_id else []
        return {str(row["comment_id"]) for row in rows} | set(unpinned)

    def ids_for_take(self, session_id: str, take_index: int) -> list[str]:
        with store_access(self._workspace_ref, self._lock):
            rows = self._conn.execute(
                """
                SELECT comment_id FROM record_live_comments
                WHERE session_id = ? AND take_index = ?
                """,
                (session_id, take_index),
            ).fetchall()
        return [str(row["comment_id"]) for row in rows]

    def mark_landed(self, session_id: str, comment_ids: list[str]) -> None:
        if not comment_ids:
            return
        now_ns = time.time_ns()
        with store_access(self._workspace_ref, self._lock):
            self._conn.executemany(
                """
                UPDATE record_live_comments SET landed_ns = ?
                WHERE session_id = ? AND comment_id = ? AND landed_ns IS NULL
                """,
                [(now_ns, session_id, cid) for cid in comment_ids],
            )

    def delete_take(self, session_id: str, take_index: int) -> list[str]:
        ids = self.ids_for_take(session_id, take_index)
        if not ids:
            return []
        with store_access(self._workspace_ref, self._lock):
            self._conn.execute(
                """
                DELETE FROM record_live_comments
                WHERE session_id = ? AND take_index = ?
                """,
                (session_id, take_index),
            )
        return ids
