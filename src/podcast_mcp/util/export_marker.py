"""A sign, seen by every process, that an export is writing a workspace's export folder (#2806).

The GUI refuses downloads and shows "Exporting now." while an export runs. Its own export jobs
it can see in memory, but an export started from the CLI or the stdio MCP runs in another
process. So each export holds a lock file of its own under ``artifacts/exporting/`` for as long
as it writes, and :func:`export_in_progress` asks whether anyone holds one. Exports never wait
on each other: every one has its own file.
"""

from __future__ import annotations

import functools
import logging
import os
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Concatenate, ParamSpec, TypeVar

from filelock import Timeout

from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.episode import workspace_artifacts_dir
from podcast_mcp.util.file_locks import exclusive_file_lock

EXPORT_MARKER_ACQUIRE_SEC = 5.0
"""How long an export waits for its own new marker. Only a probe can hold it meanwhile, and a
probe lets go at once."""

STALE_MARKER_SEC = 60.0
"""A marker nobody holds is swept by a probe once it is this old (counted from when it was made).
A younger one may belong to an export that has created its file and not yet locked it. On
Windows filelock deletes an unheld file whenever a probe lets go of it, whatever its age; the
export then makes it again within ``EXPORT_MARKER_ACQUIRE_SEC``."""

log = logging.getLogger(__name__)

_P = ParamSpec("_P")
_R = TypeVar("_R")


def export_markers_dir(workspace: Path) -> Path:
    """Where exports of *workspace* keep their markers; the files store nothing."""
    return workspace_artifacts_dir(workspace) / "exporting"


@contextmanager
def export_marker(project: EpisodeProject) -> Iterator[None]:
    """Hold a marker for *project*'s workspace while the block writes its export folder.

    The marker is only a sign for others: when it cannot be made, the export still runs and
    only goes unseen by other processes.
    """
    with _held_marker(export_markers_dir(project.workspace_path().resolve()), "export"):
        yield


@contextmanager
def merge_base_marker(project: EpisodeProject) -> Iterator[None]:
    with _held_marker(merge_base_markers_dir(project.workspace_path().resolve()), "merge base"):
        yield


def merge_base_markers_dir(workspace: Path) -> Path:
    return workspace_artifacts_dir(workspace) / "merging"


@contextmanager
def video_pieces_marker(workspace: Path) -> Iterator[None]:
    """Hold a marker while a render counts on the finished pieces in *workspace*'s cache, or on
    its own half made files there and in the export folder."""
    with _held_marker(video_pieces_markers_dir(workspace.resolve()), "video render"):
        yield


def video_pieces_markers_dir(workspace: Path) -> Path:
    return workspace_artifacts_dir(workspace) / "rendering-video"


@contextmanager
def _held_marker(folder: Path, kind: str) -> Iterator[None]:
    marker = folder / f"{os.getpid()}-{uuid.uuid4().hex}.lock"
    try:
        lock = exclusive_file_lock(marker)
        lock.acquire(timeout=EXPORT_MARKER_ACQUIRE_SEC)
    except (OSError, Timeout):
        log.warning("could not mark the %s of %s for other processes", kind, folder.parent.parent)
        yield
        return
    try:
        yield
    finally:
        lock.release()
        with suppress(OSError):
            marker.unlink(missing_ok=True)


def with_export_marker(
    fn: Callable[Concatenate[EpisodeProject, _P], _R],
) -> Callable[Concatenate[EpisodeProject, _P], _R]:
    """Decorator: hold :func:`export_marker` of the first argument (the project) around ``fn``."""

    @functools.wraps(fn)
    def wrapper(project: EpisodeProject, /, *args: _P.args, **kwargs: _P.kwargs) -> _R:
        with export_marker(project):
            return fn(project, *args, **kwargs)

    return wrapper


def _marker_held(marker: Path, now: float) -> bool:
    try:
        old = now - marker.stat().st_mtime >= STALE_MARKER_SEC
    except OSError:
        return False
    try:
        probe = exclusive_file_lock(marker)
        probe.acquire(timeout=0)
    except Timeout:
        return True
    except OSError:
        return False
    try:
        if old:
            with suppress(OSError):
                marker.unlink()
    finally:
        probe.release()
    return False


def export_in_progress(workspace: Path) -> bool:
    """Whether an export of *workspace* is writing now, in this process or another.

    Markers left by a killed export are swept here once they are old.
    """
    return _any_marker_held(export_markers_dir(workspace.resolve()))


def merge_base_in_progress(workspace: Path) -> bool:
    return _any_marker_held(merge_base_markers_dir(workspace.resolve()))


def video_pieces_in_use(workspace: Path) -> bool:
    return _any_marker_held(video_pieces_markers_dir(workspace.resolve()))


def _any_marker_held(folder: Path) -> bool:
    try:
        markers = sorted(folder.glob("*.lock"))
    except OSError:
        return False
    now = time.time()
    return any(_marker_held(marker, now) for marker in markers)
