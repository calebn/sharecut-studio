"""Bring every freed original back before a render reads the project.

A render entry point calls ``restore_freed`` first, outside any project or render lock. It runs
the verified ``restore-local`` for the originals ``release-local`` freed and returns the
reloaded project. A request route passes ``wait=False``: the restore runs on a thread and the
call raises ``source_restoring`` until it is done.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.storage_record import released_paths
from podcast_mcp.services.media.storage_restore import restore_local, restore_lock
from podcast_mcp.services.media.storage_sync import StorageSyncError
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.progress import resolve_progress_task
from podcast_mcp.util.workspace_paths import SourceReleasedError, resolve_under_workspace

log = logging.getLogger(__name__)

_REASONS = {
    "storage_restore_head_failed": "offline",
    "storage_restore_download_failed": "offline",
    "storage_restore_remote_missing": "missing_remote",
    "storage_restore_not_synced": "missing_remote",
    "storage_restore_checksum_mismatch": "checksum_mismatch",
    "storage_restore_profile_mismatch": "profile_unavailable",
    "storage_restore_local_changed": "local_changed",
}

_guard = threading.Lock()
_running: dict[Path, threading.Thread] = {}
_failed: dict[Path, SourceReleasedError] = {}


class SourceRestoringError(CodedError):
    code = "source_restoring"


def _missing(project: EpisodeProject) -> set[str]:
    missing: set[str] = set()
    for path in released_paths(project):
        try:
            if not resolve_under_workspace(project, path).is_file():
                missing.add(path)
        except ValueError:
            continue
    return missing


def _failure(reason: str) -> SourceReleasedError:
    return SourceReleasedError(
        "A freed original could not be fetched back from your bucket "
        f"({reason}). Fix that and try again, or run: podcast storage restore-local PROJECT"
    )


def _restore(project_file: Path, paths: set[str]) -> str:
    try:
        with resolve_progress_task("storage-fetch", "Fetching your originals from the bucket"):
            result = restore_local(str(project_file), only_paths=paths)
    except StorageSyncError:
        return "profile_unavailable"
    except Exception as exc:
        log.warning("storage fetch failed: %s", type(exc).__name__)
        return "failed"
    errors = (item["error"] for item in result.items if item["error"] is not None)
    return _REASONS.get(next(errors, ""), "failed")


def _restore_missing(ws: ProjectWorkspace) -> None:
    with restore_lock(ws.project):
        paths = _missing(ws.reload())
        if not paths:
            return
        reason = _restore(ws.path, paths)
        if _missing(ws.reload()):
            raise _failure(reason)


def _background(project_file: Path) -> None:
    try:
        _restore_missing(ProjectWorkspace.open(project_file))
    except SourceReleasedError as exc:
        with _guard:
            _failed[project_file] = exc
    except Exception as exc:
        log.warning("storage fetch failed: %s", type(exc).__name__)
        with _guard:
            _failed[project_file] = _failure("failed")
    finally:
        with _guard:
            _running.pop(project_file, None)


def _start(project_file: Path) -> None:
    with _guard:
        if project_file in _running:
            return
        failed = _failed.pop(project_file, None)
        if failed is not None:
            raise failed
        thread = threading.Thread(target=_background, args=(project_file,), daemon=True)
        _running[project_file] = thread
        thread.start()


def restore_freed(ws: ProjectWorkspace, *, wait: bool = True) -> EpisodeProject:
    """Return the project with no freed original missing, else raise.

    Raises ``source_released`` with why the restore failed, or, with ``wait=False``,
    ``source_restoring`` while a background restore runs.
    """
    project = ws.project
    if any(not (project.workspace_path() / s.path).is_file() for s in project.sources):
        project = ws.reload()
    if not _missing(project):
        with _guard:
            _failed.pop(ws.path, None)
        return project
    if not wait:
        _start(ws.path)
        raise SourceRestoringError(
            "Your originals are being fetched back from your bucket. Try again in a moment."
        )
    _restore_missing(ws)
    return ws.reload()


__all__ = ["SourceRestoringError", "restore_freed"]
