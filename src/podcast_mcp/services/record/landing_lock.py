"""Per-room land lock, its removal and the purge of a revoked room's deferred rollbacks."""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from filelock import Timeout as FileLockTimeout

from podcast_mcp.models import (
    EpisodeProject,
)
from podcast_mcp.services.record.landing_errors import (
    LandBusyError,
)
from podcast_mcp.services.record.upload import (
    RecordUploadService,
)
from podcast_mcp.util.file_locks import hold_shared_file_lock, unlink_if_unheld
from podcast_mcp.util.keyed_lock import KeyedLocks
from podcast_mcp.util.project_state import (
    record_land_lock_path,
)
from podcast_mcp.util.workspace_admission import operation, project_ref

log = logging.getLogger("podcast_mcp.services.record.landing")

_LAND_LOCKS: KeyedLocks[str, threading.Lock] = KeyedLocks(threading.Lock)

# A land includes WAV hashing, copies, and drift measurement, so allow more than the
# 30 s project commit lock, but never wait forever on a hung process (#503).
RECORD_LAND_LOCK_TIMEOUT_SEC = 120.0

_UNDO_HINT = "undo the record_land step through history to remove the stale registration"


def release_session_land_lock(session_id: str) -> None:
    """Drop the per-session land lock after the room ends."""
    _LAND_LOCKS.discard_idle(session_id)


def remove_session_land_lock_file(workspace_dir: Path, session_id: str) -> None:
    """Best-effort delete of a room's land lock file once the room has ended.

    Skipped while any holder, in this or another process, still has the lock, and on
    platforms that refuse to unlink an open file.
    """
    path = record_land_lock_path(workspace_dir, session_id)
    if not path.exists():
        return
    unlink_if_unheld(path)


@contextmanager
def room_land_lock(workspace_dir: Path, session_id: str) -> Iterator[None]:
    """Hold one room's land lock: the in-process session lock, then the cross-process file lock.

    Waits at most ``RECORD_LAND_LOCK_TIMEOUT_SEC``, then raises ``LandBusyError``. Only a
    timeout on entry becomes that error; one raised inside the body propagates unchanged.
    """
    with _LAND_LOCKS.get(session_id), ExitStack() as stack:
        try:
            stack.enter_context(
                hold_shared_file_lock(
                    record_land_lock_path(workspace_dir, session_id),
                    timeout=RECORD_LAND_LOCK_TIMEOUT_SEC,
                )
            )
        except FileLockTimeout as exc:
            raise LandBusyError("land in progress") from exc
        yield


def purge_session_land_rollbacks(project: EpisodeProject, session_id: str) -> None:
    """Drop a revoked room's deferred rollbacks: landing can no longer retry them.

    Runs under the room's land lock, so an in-flight land finishes and defers its
    rollbacks first instead of writing a row after the purge.
    """
    try:
        with operation(project_ref(project)), room_land_lock(project.workspace_path(), session_id):
            uploads = RecordUploadService(project)
            purged = uploads.clear_session_land_rollbacks(session_id)
            uploads.clear_session_room_tone_landed(session_id)
    except Exception:
        log.exception(
            "could not purge deferred land rollbacks session=%s; if a rollback was pending, %s",
            session_id,
            _UNDO_HINT,
        )
        return
    if purged:
        log.warning(
            "purged %d deferred land rollbacks of revoked room session=%s; %s",
            purged,
            session_id,
            _UNDO_HINT,
        )
