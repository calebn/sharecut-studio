"""Shared state of ShareService, the record room lock and the pending sweep."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from filelock import Timeout

from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import share_pending
from podcast_mcp.services.collaboration.review_shares import (
    effective_review_version_id,
)
from podcast_mcp.services.collaboration.share_access import workspace_from_share_row
from podcast_mcp.services.collaboration.share_registry import (
    get_share_registry,
)
from podcast_mcp.util.file_locks import file_lock_holder_pid, shared_file_lock
from podcast_mcp.util.project_state import (
    LockContention,
    RecordRoomBusyError,
    record_room_lock_path,
)
from podcast_mcp.util.workspace_admission import operation, project_ref

log = logging.getLogger("podcast_mcp.services.collaboration.share")


_room_thread_locks: dict[Path, threading.RLock] = {}


_room_thread_locks_guard = threading.Lock()


RECORD_ROOM_LOCK_TIMEOUT_SEC = 30.0


def _room_thread_lock(workspace: Path) -> threading.RLock:
    """The in-process room lock of one workspace; ``workspace`` must be a resolved path."""
    with _room_thread_locks_guard:
        return _room_thread_locks.setdefault(workspace, threading.RLock())


def _room_busy(path: Path, started: float) -> RecordRoomBusyError:
    return RecordRoomBusyError(
        str(path),
        contention=LockContention(time.monotonic() - started, file_lock_holder_pid(path)),
    )


def sweep_all_pending(*, now: datetime | None = None, workspace: str | None = None) -> int:
    """Finalize every due revoked link the host registry holds (or one workspace's)."""
    registry = get_share_registry()
    keys = sorted({str(p["project_workspace"]) for p in registry.list_pending(workspace)})
    done = 0
    if workspace is None:
        done += registry.finalize_unresolvable_pending()
        registry.demote_expired_unresolvable_active(now=now)
    for key in keys:
        try:
            ws = workspace_from_share_row({"project_workspace": key})
            done += share_pending.sweep(ws, now=now)
        except Exception:
            log.warning("sweeping revoked shares of %s failed", key, exc_info=True)
    return done


class ShareServiceBase:
    def __init__(self, ws: ProjectWorkspace) -> None:
        self.ws = ws

    def _served_version_id(self, row: Mapping[str, Any]) -> str:
        return effective_review_version_id(self.ws.project, row)

    def sweep_pending(self, *, now: datetime | None = None) -> int:
        return share_pending.sweep(self.ws, now=now)

    @contextmanager
    def _record_room_guard(self, project: EpisodeProject | None = None) -> Iterator[None]:
        """Serialize record room mint, restore and revoke on one project.

        The GUI server and the CLI or MCP are separate processes, and each mint revokes the
        other's new room, so a thread lock alone leaves no usable link. After workspace
        admission, the guard takes a per-workspace thread lock, then ``room.lock`` across
        processes. Together the room locks wait at
        most ``RECORD_ROOM_LOCK_TIMEOUT_SEC``, then raise ``RecordRoomBusyError``. Re-entrant.

        Taken before the land guard and the project commit lock, because a land-first mint
        takes both while holding this guard.
        """
        target_project = self.ws.project if project is None else project
        with operation(project_ref(target_project)):
            workspace = target_project.workspace_path()
            path = record_room_lock_path(workspace)
            thread_lock = _room_thread_lock(workspace)
            started = time.monotonic()
            if not thread_lock.acquire(timeout=RECORD_ROOM_LOCK_TIMEOUT_SEC):
                raise _room_busy(path, started)
            try:
                file_lock = shared_file_lock(path)
                try:
                    file_lock.acquire(
                        timeout=max(
                            0.0, RECORD_ROOM_LOCK_TIMEOUT_SEC - (time.monotonic() - started)
                        )
                    )
                except Timeout as exc:
                    raise _room_busy(path, started) from exc
                try:
                    yield
                finally:
                    file_lock.release()
            finally:
                thread_lock.release()

    def _invalidate_record_cache(self) -> None:
        from podcast_mcp.services.record import invalidate_record_session_cache

        invalidate_record_session_cache(self.ws.project)

    def _arm_sweep_timer(self, window: float) -> None:
        workspace = share_pending.workspace_key(self.ws)
        share_pending.start_sweep_timer(
            share_pending.clamp_window(window) + share_pending.SWEEP_TIMER_GRACE_SEC,
            lambda: sweep_all_pending(workspace=workspace),
        )
