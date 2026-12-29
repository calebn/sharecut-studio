"""Whether the new audio of a track is a copy of the old, for the cameras that follow it (#6041).

The two files are compared before the edit holds the project, which takes a few seconds for long
ones. The edit then asks for what was found, by the content of both files. Where nothing is known,
because the sounds differ, a file can't be read or the comparison was cancelled, the edit goes on
and the cameras have to be synced again.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

from podcast_mcp.edits.audio_replacement import SAME_LENGTH_S
from podcast_mcp.edits.camera_places import followed_file
from podcast_mcp.engines.copy_sound import copy_distance
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.media.camera_sound_sync import UNREADABLE_SOUND, FileSound
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.progress.task import CancelledProgress, raise_if_cancel_requested
from podcast_mcp.util.project_state import current_cancel_check, project_or_render_lock_held

log = logging.getLogger(__name__)

_MOST_SEC = 60.0
"""When a comparison on a slow disk is given up."""

_FOUND: BoundedCache[tuple[str, str], float] = BoundedCache(64)
"""How much later a copy has the sound, by the content of the recording and the copy."""


def _by_content(old: Path, new: Path) -> tuple[str, str]:
    return compute_quick_fp(old).digest, compute_quick_fp(new).digest


def compare_copy(project: EpisodeProject, old: Path, new: Path) -> None:
    """Listen to the recording *old* and the file *new* that comes in its place. Never raises for
    what the files hold, nor for a cancel, and does nothing while *project* is held."""
    if project_or_render_lock_held(project):
        return
    until = time.monotonic() + _MOST_SEC

    def check() -> None:
        raise_if_cancel_requested(current_cancel_check())
        if time.monotonic() > until:
            raise TimeoutError(f"comparing {new.name} takes too long")

    try:
        key = _by_content(old, new)
        _FOUND.pop(key)
        probe = FFmpegEngine().probe
        was, now = (FileSound(path, probe(path).require_duration_sec()) for path in (old, new))
        if abs(was.duration_sec - now.duration_sec) > SAME_LENGTH_S:
            return
        later = copy_distance(was, now, check)
        if later is not None and key == _by_content(old, new):
            _FOUND.put(key, later)
    except CancelledProgress:
        log.info("comparing %s with the audio it replaces was cancelled", new.name)
    except UNREADABLE_SOUND:
        log.warning("%s can't be compared with the audio it replaces", new.name, exc_info=True)


def known_distance(old: Path, new: Path) -> float | None:
    """How much later *new* has the sound of *old*, as :func:`compare_copy` found it."""
    try:
        return 0.0 if old.samefile(new) else _FOUND.get(_by_content(old, new))
    except OSError:
        return None


def compare_new_audio(project: EpisodeProject, track_id: str, new: Path) -> None:
    """Compare the file *new* with the audio of the track it is for, where a camera follows that."""
    old = followed_file(project, track_id)
    if old is not None:
        compare_copy(project, old, new)


def new_audio_distance(project: EpisodeProject, track_id: str, new: Path) -> float | None:
    """How much later *new* has the sound of the track's audio, or None where nothing says so."""
    old = followed_file(project, track_id)
    return known_distance(old, new) if old is not None else None


__all__ = ["compare_copy", "compare_new_audio", "known_distance", "new_audio_distance"]
