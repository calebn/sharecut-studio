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


def reserve_reconcile(project_path: Path, fingerprint: str) -> bool:
    """Mark the project's reconcile pending without starting its thread.

    Returns whether the caller now holds the reservation and must call
    ``start_reserved_reconcile``. A reconcile already queued or running is asked to run once
    more with ``fingerprint`` instead, and the caller holds nothing.
    """
    key = _key(project_path)
    with _lock:
        if key in _running:
            _again[key] = fingerprint
            return False
        _running.add(key)
    return True


def start_reserved_reconcile(project_path: Path, fingerprint: str) -> None:
    """Start the thread for a reservation taken by ``reserve_reconcile``.

    The thread reconciles the project's transcript after the render that stamped
    ``fingerprint``: one thread per project, at a lower CPU priority, off the caller. It holds
    the render lock, so it never runs beside a render, and reconciles only while the audio
    state still has ``fingerprint``: an edit committed since leaves the project stale for the
    next render. A failure leaves the project stale and is logged. A reserve while it runs
    makes it run once more with the newest fingerprint. A thread that cannot start releases
    the reservation and pushes the project once.
    """
    key = _key(project_path)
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
        _push(Path(project_path))


def reconcile_in_background(project_path: Path, fingerprint: str) -> None:
    """Reserve and start the reconcile in one step, for a caller with no push of its own."""
    if reserve_reconcile(project_path, fingerprint):
        start_reserved_reconcile(project_path, fingerprint)


def _run(project_path: Path, key: str, fingerprint: str) -> None:
    released = False
    try:
        while True:
            _reconcile_once(project_path, fingerprint)
            with _lock:
                again = _again.pop(key, None)
                if again is None:
                    _running.discard(key)
                    released = True
                    break
            fingerprint = again
    finally:
        if not released:
            with _lock:
                _running.discard(key)
                _again.pop(key, None)
        _push(project_path)


def _reconcile_once(project_path: Path, fingerprint: str) -> None:
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.pipeline.service import PipelineService
    from podcast_mcp.util.process import low_priority

    try:
        with low_priority():
            ws = ProjectWorkspace.open(project_path)
            PipelineService(ws).reconcile_after_render(fingerprint)
    except Exception:
        log.warning("could not reconcile the transcript in the background", exc_info=True)


def _push(project_path: Path) -> None:
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document_sync import after_agent_mutation

    try:
        after_agent_mutation(ProjectWorkspace.open(project_path))
    except Exception:
        log.warning("could not push the reconciled transcript", exc_info=True)
