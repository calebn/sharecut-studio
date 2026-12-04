"""The transcript reconcile that follows a render, run off the mix-ready path (#2362)."""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from podcast_mcp.util.workspace_admission import lease_worker

log = logging.getLogger(__name__)
_running: set[str] = set()
_again: dict[str, str] = {}
_lock = threading.Lock()


def _key(project_path: Path) -> str:
    return str(Path(project_path).resolve())


def reconcile_pending(project_path: Path) -> bool:
    """Whether a background reconcile of the project at ``project_path`` is queued or running."""
    with _lock:
        return _key(project_path) in _running


def reconcile_in_background(project_path: Path, fingerprint: str) -> None:
    """Reconcile the project's transcript after the render that stamped ``fingerprint``.

    One thread per project, at a lower CPU priority, off the caller. The thread holds the
    render lock, so it never runs beside a render, and reconciles only while the audio state
    still has ``fingerprint``: an edit committed since leaves the project stale for the next
    render. A failure leaves the project stale and is logged. A call while a thread runs
    makes it run once more with the newest fingerprint.
    """
    key = _key(project_path)
    with _lock:
        if key in _running:
            _again[key] = fingerprint
            return
        _running.add(key)
    try:
        with lease_worker(project_path.parent, _run) as worker:
            threading.Thread(
                target=worker,
                args=(Path(project_path), key, fingerprint),
                name="reconcile",
                daemon=True,
            ).start()
    except BaseException:
        with _lock:
            _running.discard(key)
            _again.pop(key, None)
        log.warning("could not start the background transcript reconcile", exc_info=True)


def _run(project_path: Path, key: str, fingerprint: str) -> None:
    while True:
        try:
            _reconcile_once(project_path, fingerprint)
        finally:
            with _lock:
                again = _again.pop(key, None)
                if again is None:
                    _running.discard(key)
        if again is None:
            return
        fingerprint = again


def _reconcile_once(project_path: Path, fingerprint: str) -> None:
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document_sync import after_agent_mutation
    from podcast_mcp.services.pipeline.service import PipelineService
    from podcast_mcp.util.process import low_priority

    try:
        with low_priority():
            ws = ProjectWorkspace.open(project_path)
            if PipelineService(ws).reconcile_after_render(fingerprint):
                after_agent_mutation(ws)
    except Exception:
        log.warning("could not reconcile the transcript in the background", exc_info=True)
