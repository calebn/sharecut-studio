"""A sign, seen by every process, that an export is writing a workspace's export folder (#2806).

The GUI refuses downloads and shows "Exporting now." while an export runs. Its own export jobs
it can see in memory, but an export started from the CLI or the stdio MCP runs in another
process. So each export holds a lock file of its own under ``artifacts/exporting/`` for as long
as it writes, and :func:`export_in_progress` asks whether anyone holds one. Exports never wait
on each other: every one has its own file.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Concatenate, Literal, ParamSpec, TypeVar

from filelock import Timeout

from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.episode import workspace_artifacts_dir
from podcast_mcp.util.atomic_file import atomic_write, read_text_shared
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


ActiveRunKind = Literal["pipeline", "render_preview", "export", "render_final"]


@dataclass
class ActiveRunScope:
    """Scope metadata written beside a held merge-base marker for cross-process visibility."""

    kind: ActiveRunKind
    steps: list[str] | None = None
    completed_steps: int = 0
    job_id: str | None = None
    from_step: str | None = None
    only_step: str | None = None
    skip_steps: list[str] = field(default_factory=list)
    unattended: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "steps": list(self.steps) if self.steps is not None else None,
            "completed_steps": self.completed_steps,
            "job_id": self.job_id,
            "from_step": self.from_step,
            "only_step": self.only_step,
            "skip_steps": list(self.skip_steps),
            "unattended": self.unattended,
        }


class ActiveRunHandle:
    """Live handle yielded by :func:`merge_base_marker` to update run progress."""

    def __init__(self, meta_path: Path | None, scope: ActiveRunScope | None) -> None:
        self._meta_path = meta_path
        self.scope = scope

    def refresh(self) -> None:
        if self._meta_path is None or self.scope is None:
            return
        payload = json.dumps(self.scope.to_dict()).encode("utf-8")
        with suppress(OSError):
            atomic_write(self._meta_path, lambda handle: handle.write(payload))

    def mark_step_completed(self) -> None:
        if self.scope is None:
            return
        self.scope.completed_steps += 1
        self.refresh()


@contextmanager
def merge_base_marker(
    project: EpisodeProject, *, scope: ActiveRunScope | None = None
) -> Iterator[ActiveRunHandle]:
    folder = merge_base_markers_dir(project.workspace_path().resolve())
    marker = folder / f"{os.getpid()}-{uuid.uuid4().hex}.lock"
    meta_path = marker.with_suffix(".json")
    try:
        lock = exclusive_file_lock(marker)
        lock.acquire(timeout=EXPORT_MARKER_ACQUIRE_SEC)
    except (OSError, Timeout):
        log.warning("could not mark the merge base of %s for other processes", folder.parent.parent)
        yield ActiveRunHandle(None, scope)
        return
    handle = ActiveRunHandle(meta_path if scope is not None else None, scope)
    try:
        if scope is not None:
            handle.refresh()
        yield handle
    finally:
        with suppress(OSError):
            meta_path.unlink(missing_ok=True)
        lock.release()
        with suppress(OSError):
            marker.unlink(missing_ok=True)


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
            with suppress(OSError):
                marker.with_suffix(".json").unlink(missing_ok=True)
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


def active_merge_runs(workspace: Path) -> list[dict[str, Any]]:
    """Return metadata dicts for every currently held merge-base marker in *workspace*."""
    folder = merge_base_markers_dir(workspace.resolve())
    try:
        markers = sorted(folder.glob("*.lock"))
    except OSError:
        return []
    now = time.time()
    active: list[dict[str, Any]] = []
    for marker in markers:
        if not _marker_held(marker, now):
            continue
        meta_path = marker.with_suffix(".json")
        entry: dict[str, Any] | None = None
        try:
            raw = json.loads(read_text_shared(meta_path))
            if isinstance(raw, dict) and isinstance(raw.get("kind"), str):
                entry = raw
        except (OSError, ValueError):
            entry = None
        active.append(entry if entry is not None else {"kind": "pipeline", "steps": None})
    return active


def video_pieces_in_use(workspace: Path) -> bool:
    return _any_marker_held(video_pieces_markers_dir(workspace.resolve()))


def _any_marker_held(folder: Path) -> bool:
    try:
        markers = sorted(folder.glob("*.lock"))
    except OSError:
        return False
    now = time.time()
    return any(_marker_held(marker, now) for marker in markers)
