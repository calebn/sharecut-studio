"""Bounded teardown of in-process workspace resource owners."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from podcast_mcp.engines.room_tone_pool import drain_workspace_room_tone, forget_workspace_pools
from podcast_mcp.services.app.workspace_quiescence import normalize_workspace_path
from podcast_mcp.services.document import cross_process_bridge, drain_approval_warm
from podcast_mcp.services.media import video_prepare_queue
from podcast_mcp.services.record import drain_workspace_runtime
from podcast_mcp.services.session_sync import drain_cached_stores_under, drain_presence_fanout


def drain_workspace_resources(
    workspace: Path | str,
    *,
    deadline: float,
    cancel_check: Callable[[], bool] | None = None,
    check_cancelled: Callable[[], None] | None = None,
) -> str | None:
    """Drain every in-process background owner and SQLite handle under ``workspace``.

    Returns ``None`` once every resource owner drained before ``deadline``, or the
    human-readable name of the first owner that timed out.
    """
    key = normalize_workspace_path(workspace)

    def _guard_cancel() -> None:
        if check_cancelled is not None:
            check_cancelled()

    _guard_cancel()
    if not drain_approval_warm(key, deadline=deadline, cancel_check=cancel_check):
        return "approval warm"

    _guard_cancel()
    if not drain_workspace_room_tone(key, deadline=deadline, cancel_check=cancel_check):
        return "room-tone workers"

    _guard_cancel()
    if not video_prepare_queue().drain(key, deadline=deadline, cancel_check=cancel_check):
        return "video preparation"

    _guard_cancel()
    if not cross_process_bridge().drain_workspace(
        str(key), deadline=deadline, cancel_check=cancel_check
    ):
        return "cross-process watcher"

    _guard_cancel()
    if not drain_workspace_runtime(str(key), deadline=deadline, cancel_check=cancel_check):
        return "record runtime"

    _guard_cancel()
    if not drain_presence_fanout(str(key), deadline=deadline):
        return "presence fan-out"

    _guard_cancel()
    if not drain_cached_stores_under(key, deadline=deadline, cancel_check=cancel_check):
        return "workspace SQLite stores"

    forget_workspace_pools(key)
    return None
