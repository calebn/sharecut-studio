"""Waiting for a room-tone pool still being measured, for a cut's preview and Approve (#4874)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from podcast_mcp.engines.room_tone_pool import (
    APPROVE_POOL_WAIT_SEC,
    MEASURING_RETRY_AFTER_SEC,
    POOL_WAIT_SEC,
    PREVIEW_POOL_WAIT_SEC,
    RoomToneMeasuringError,
    await_room_tone_pools,
    require_room_tone_pools,
)

if TYPE_CHECKING:
    from podcast_mcp.models import EpisodeProject

APPROVE_MEASURING_MESSAGE = "Measuring room tone for this episode. Approve again in a moment."


def require_approval_room_tone(project: EpisodeProject) -> None:
    """Refuse an approval while a room-tone pool is being recorded (#4874).

    Run under the project lock, so it queues nothing and waits for nothing: the caller waited
    first, outside the lock (``await_room_tone_pools``), which also queued a missing pool.
    A cut approved now fills from the same pool its preview played.
    """
    require_room_tone_pools(
        project, wait_sec=0.0, schedule=False, message=APPROVE_MEASURING_MESSAGE
    )


__all__ = [
    "APPROVE_MEASURING_MESSAGE",
    "APPROVE_POOL_WAIT_SEC",
    "MEASURING_RETRY_AFTER_SEC",
    "POOL_WAIT_SEC",
    "PREVIEW_POOL_WAIT_SEC",
    "RoomToneMeasuringError",
    "await_room_tone_pools",
    "require_approval_room_tone",
    "require_room_tone_pools",
]
