"""The disk the live recording keeps while a take runs (#6521).

Guest video being received stops before it takes what the take still has to write.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from pathlib import Path

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.media import DISK_RESERVE_BYTES
from podcast_mcp.services.record.runtime import _store_for
from podcast_mcp.services.record.state import RECORDED_ROLES, RecordSnapshot
from podcast_mcp.services.record.video_landing_authority import take_live

log = logging.getLogger(__name__)

#: One person's keeper audio: 48 kHz, mono, 16 bit.
AUDIO_BYTES_PER_SEC = 96_000
#: It is on this disk this often: as parts, as the recording and on the timeline.
AUDIO_COPIES = 3
#: How much more of the take the floor keeps room for.
AHEAD_SEC = 3600
CAMERA_WINDOW_SEC = 30.0

_camera_lock = threading.Lock()
_camera: dict[str, deque[tuple[float, int]]] = {}


def note_camera_bytes(workspace: Path, count: int, *, now: float | None = None) -> None:
    """The host's own camera added *count* bytes."""
    at = time.monotonic() if now is None else now
    with _camera_lock:
        held = _camera.setdefault(str(workspace), deque())
        held.append((at, count))
        while held and at - held[0][0] > CAMERA_WINDOW_SEC:
            held.popleft()


def camera_bytes_per_sec(workspace: Path, *, now: float | None = None) -> float:
    """What the host's camera wrote in the last half minute, a second."""
    at = time.monotonic() if now is None else now
    with _camera_lock:
        recent = [
            (when, n)
            for when, n in _camera.get(str(workspace), ())
            if at - when <= CAMERA_WINDOW_SEC
        ]
    if not recent:
        return 0.0
    # At least 5 s, so that the first fragment does not read as a rate far above the camera's.
    return sum(n for _, n in recent) / max(at - recent[0][0], 5.0)


def _recorded_people(project: EpisodeProject) -> int:
    try:
        raw = _store_for(project).get_snapshot()
        people = RecordSnapshot.model_validate(raw).participants if raw else []
    except Exception as exc:
        log.warning("record roster unreadable (%s)", type(exc).__name__)
        return 0
    return sum(1 for p in people if p.role in RECORDED_ROLES and not p.removed)


def disk_reserve_bytes(project: EpisodeProject) -> int:
    """What must stay free on the project's disk after guest video is written."""
    if not take_live(project):
        return DISK_RESERVE_BYTES
    audio = _recorded_people(project) * AUDIO_BYTES_PER_SEC * AUDIO_COPIES
    camera = camera_bytes_per_sec(project.workspace_path())
    return DISK_RESERVE_BYTES + int(AHEAD_SEC * (audio + camera))


__all__ = [
    "AHEAD_SEC",
    "AUDIO_BYTES_PER_SEC",
    "AUDIO_COPIES",
    "camera_bytes_per_sec",
    "disk_reserve_bytes",
    "note_camera_bytes",
]
