"""One writer at a time for a participant's uploads of one kind, across processes (#5268)."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from filelock import Timeout as FileLockTimeout

from podcast_mcp.services.record.upload_errors import RecordUploadError
from podcast_mcp.util.file_locks import hold_shared_file_lock
from podcast_mcp.util.keyed_lock import KeyedLocks
from podcast_mcp.util.project_state import record_ingest_lock_path

INGEST_LOCK_TIMEOUT_SEC = 120.0

_INGEST_LOCKS: KeyedLocks[tuple[str, str, str], threading.Lock] = KeyedLocks(threading.Lock)


@contextmanager
def ingest_lock(
    workspace_dir: Path, session_id: str, kind: str, participant_id: str
) -> Iterator[None]:
    """The in-process lock, then a per-key file lock. Not re-entrant."""
    path = record_ingest_lock_path(workspace_dir, session_id, kind, participant_id)
    with _INGEST_LOCKS.get((session_id, kind, participant_id)), ExitStack() as stack:
        try:
            stack.enter_context(hold_shared_file_lock(path, timeout=INGEST_LOCK_TIMEOUT_SEC))
        except FileLockTimeout as exc:
            raise RecordUploadError("upload in progress") from exc
        yield
