"""Bring every freed original back before a render reads the project.

A render entry point calls ``restore_freed`` first, outside any project or render lock, or it
raises ``RestoreUnderLockError``. It runs the verified ``restore-local`` for the originals
``release-local`` freed and returns the reloaded project. A request route passes
``wait=False``: the restore runs as a Studio job and the call raises ``source_restoring``,
naming that job, until it is done.
"""

from __future__ import annotations

import itertools
import logging
import re
import threading
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from filelock import Timeout

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.storage_profiles import ByoProfileStore
from podcast_mcp.services.media.storage_record import freed_sound_paths, released_paths
from podcast_mcp.services.media.storage_restore import (
    RestoreStep,
    empty_claim,
    restore_local,
    restore_lock,
)
from podcast_mcp.services.media.storage_summary import cloud_only_paths
from podcast_mcp.services.media.storage_sync import StorageSyncError
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.progress import (
    CancelledProgress,
    ProgressTask,
    raise_if_cancel_requested,
    resolve_progress_task,
)
from podcast_mcp.util.project_state import project_or_render_lock_held
from podcast_mcp.util.workspace_paths import (
    SourceCancelledError,
    SourceReleasedError,
    resolve_under_workspace,
)

log = logging.getLogger(__name__)

_REASONS = {
    "storage_restore_head_failed": "offline",
    "storage_restore_download_failed": "offline",
    "storage_restore_remote_missing": "missing_remote",
    "storage_restore_not_synced": "missing_remote",
    "storage_restore_checksum_mismatch": "checksum_mismatch",
    "storage_restore_profile_mismatch": "profile_unavailable",
    "storage_restore_local_changed": "local_changed",
    "storage_restore_disk_full": "disk_full",
}

# Each reason in words, so the cause still reads where Studio drops the code.
_WHY = {
    "offline": "the bucket couldn't be reached or the file couldn't be saved",
    "missing_remote": "the copy is gone from the bucket",
    "checksum_mismatch": "the copy in the bucket doesn't match",
    "profile_unavailable": "this computer can't use that bucket",
    "local_changed": "the file on this computer has changed",
    "disk_full": "this computer is out of space",
    "failed": "the fetch didn't work",
    "cancelled": "the fetch was stopped",
}

_LOCK_POLL_SEC = 0.25

_guard = threading.Lock()
_failed: dict[Path, SourceReleasedError] = {}
_cancelled: set[Path] = set()
# How many host cancels each project has had, and that count when a request last asked for a
# fetch job: a cancel after the request answers it, even one before the job takes the lock.
_host_cancels: dict[Path, int] = {}
_asked_after: dict[Path, int] = {}
# The share links (share authors) through which a job's cancel stopped a fetch of each project,
# each with the moment it did, and the Play presses each link sent, by id, with the moment each
# was first seen, oldest first. Only a press first seen after a link's cancel undoes it: the page
# resends a request, its press id included, while a fetch runs.
_cancelled_by_guest: dict[Path, dict[str, int]] = {}
_plays: dict[tuple[Path, str], dict[str, int]] = {}
_moments = itertools.count(1)
PLAY_ID_PATTERN = r"^[A-Za-z0-9_-]{8,64}$"
_PLAY_ID = re.compile(PLAY_ID_PATTERN)
_PLAYS_PER_LINK = 8
_PLAYS_KEPT_MAX = 64  # however many cancels and presses alternate
_guest_job: ContextVar[str | None] = ContextVar("guest_job", default=None)


@contextmanager
def restoring_for_guest(share_id: str | None) -> Iterator[None]:
    """A job started through share link *share_id* neither stops nor resumes anyone else's fetch.

    Its cancel is remembered for that link alone, until Play or another job from it fetches again.
    """
    token = _guest_job.set(share_id)
    try:
        yield
    finally:
        _guest_job.reset(token)


class SourceRestoringError(CodedError):
    code = "source_restoring"

    def __init__(self, message: str, *, job_id: str | None = None) -> None:
        super().__init__(message)
        self.job_id = job_id


class RestoreUnderLockError(RuntimeError):
    """``restore_freed`` was called while this thread held a project or render lock."""


def _missing(
    project: EpisodeProject, picture: Collection[str] = (), *, sound: bool = True
) -> set[str]:
    """The freed originals that are not here: those of the sound, and the *picture* files."""
    missing: set[str] = set()
    wanted = released_paths(project) & set(picture)
    if sound:
        wanted |= freed_sound_paths(project)
    for path in wanted:
        try:
            file = resolve_under_workspace(project, path)
            if not file.is_file() or empty_claim(file):
                missing.add(path)
        except ValueError:
            continue
    return missing


def _failure(reason: str, why: Mapping[str, str] | None = None) -> SourceReleasedError:
    return SourceReleasedError(
        "A freed original could not be fetched back from your bucket: "
        f"{_WHY[reason]} ({reason}). Fix that and try again, "
        "or run: podcast storage restore-local PROJECT",
        why=why,
    )


def _not_restored(reasons: Mapping[str, str], missing: Collection[str]) -> SourceReleasedError:
    why = {path: _WHY[reasons.get(path, "failed")] for path in missing}
    return _failure(next(iter(reasons.values()), "failed"), why)


def _report(task: ProgressTask, step: RestoreStep) -> None:
    task.advance_to(step.done_bytes, total=step.total_bytes, message=step.message())


def _restore(
    project_file: Path, paths: set[str], cancel_check: Callable[[], bool] | None
) -> Mapping[str, str]:
    """Fetch *paths*. Returns the reason for each one that failed."""
    try:
        with resolve_progress_task("storage-fetch", "Fetching your originals") as task:
            result = restore_local(
                str(project_file),
                only_paths=paths,
                cancel_check=cancel_check,
                on_step=lambda step: _report(task, step),
            )
    except CancelledProgress:
        raise
    except StorageSyncError:
        return dict.fromkeys(paths, "profile_unavailable")
    except Exception as exc:
        log.warning("storage fetch failed: %s", type(exc).__name__)
        return dict.fromkeys(paths, "failed")
    return {
        item["path"]: _REASONS.get(item["error"], "failed")
        for item in result.items
        if item["error"] is not None
    }


@contextmanager
def _locked(
    ws: ProjectWorkspace, cancel_check: Callable[[], bool] | None, *, fetch_job: bool = False
) -> Iterator[None]:
    """Hold the restore lock.

    A *fetch_job* stops once it has the lock when the host cancelled a fetch of this project
    after the last request that asked for one: that cancel answers the request.
    """
    with _guard:
        asked_after = _asked_after.get(ws.path, _host_cancels.get(ws.path, 0))
    while True:
        raise_if_cancel_requested(cancel_check)
        lock = restore_lock(ws.project, timeout=_LOCK_POLL_SEC)
        try:
            lock.__enter__()
        except Timeout:
            continue
        break
    try:
        with _guard:
            asked_after = _asked_after.get(ws.path, asked_after)
            cancelled = ws.path in _cancelled and _host_cancels.get(ws.path, 0) > asked_after
        if fetch_job and cancelled:
            raise CancelledProgress("cancelled after it was asked for")
        yield
    finally:
        lock.__exit__(None, None, None)


def _restore_missing(
    ws: ProjectWorkspace,
    cancel_check: Callable[[], bool] | None,
    picture: Collection[str] = (),
    *,
    sound: bool = True,
    fetch_job: bool = False,
) -> None:
    with _locked(ws, cancel_check, fetch_job=fetch_job):
        paths = _missing(ws.reload(), picture, sound=sound)
        if not paths:
            return
        reasons = _restore(ws.path, paths, cancel_check)
        if missing := _missing(ws.reload(), picture, sound=sound):
            raise _not_restored(reasons, missing)


def fetchable_paths(project: EpisodeProject, profiles: ByoProfileStore) -> set[str]:
    """What Get originals back fetches: every original that is only in the bucket."""
    return cloud_only_paths(project, profiles) | _missing(project, released_paths(project))


def _restore_all(ws: ProjectWorkspace, cancel_check: Callable[[], bool] | None) -> None:
    """Every original that is only in the bucket, freed or merely absent: Get originals back."""
    with _locked(ws, cancel_check):
        project = ws.reload()
        paths = fetchable_paths(project, ByoProfileStore())
        if not paths:
            return
        reasons = _restore(ws.path, paths, cancel_check)
        root = ws.reload().workspace_path()
        if missing := {path for path in paths if not (root / path).is_file()}:
            raise _not_restored(reasons, missing)


def run_restore_job(
    ws: ProjectWorkspace, cancel_check: Callable[[], bool], *, everything: bool = False
) -> None:
    """``everything`` also fetches originals that are absent here without having been freed."""
    try:
        if everything:  # the host asked for it with Get originals back: a host fetch
            with _guard:
                _forget_cancels(ws.path)
            _restore_all(ws, cancel_check)
        else:
            _restore_missing(ws, cancel_check, fetch_job=True)
    except SourceReleasedError as exc:
        with _guard:
            _failed[ws.path] = exc
        raise
    except CancelledProgress:
        with _guard:
            _note_host_cancel(ws.path)
        raise


def _note_host_cancel(project_file: Path) -> None:
    """Record a host cancel of *project_file*'s fetch; the caller holds ``_guard``."""
    _cancelled.add(project_file)
    _host_cancels[project_file] = _host_cancels.get(project_file, 0) + 1


def _forget_link_cancel(project_file: Path, share: str) -> None:
    """Drop the cancel made through share link *share*; the caller holds ``_guard``."""
    shares = _cancelled_by_guest.get(project_file)
    if shares is not None:
        shares.pop(share, None)
        if not shares:
            del _cancelled_by_guest[project_file]


def _play_seen(project_file: Path, share: str, play_id: str | None) -> int | None:
    """When link *share* first sent Play press *play_id*; the caller holds ``_guard``."""
    if play_id is None or not _PLAY_ID.fullmatch(play_id):
        return None
    seen = _plays.setdefault((project_file, share), {})
    if play_id not in seen:
        seen[play_id] = next(_moments)
        # A press from before the link's cancel stays known while the cancel stands, or a resend
        # of it would come back as new. A new press ends the cancel, so few are ever kept over.
        cancelled = _cancelled_by_guest.get(project_file, {}).get(share)
        while len(seen) > _PLAYS_PER_LINK:
            oldest = next(iter(seen))
            if cancelled is not None and seen[oldest] < cancelled and len(seen) <= _PLAYS_KEPT_MAX:
                break
            del seen[oldest]
    return seen[play_id]


def _forget_cancels(project_file: Path) -> None:
    """Drop the host's and every guest's cancel of *project_file*; the caller holds ``_guard``."""
    _cancelled.discard(project_file)
    _cancelled_by_guest.pop(project_file, None)


def _request_restore(
    project_file: Path, *, guest: bool, share: str | None, play_id: str | None
) -> None:
    from podcast_mcp.services.jobs import shared_job_manager

    with _guard:
        failed = _failed.pop(project_file, None)
        if failed is not None:
            raise failed
        if not guest:
            _forget_cancels(project_file)
        elif project_file in _cancelled:
            raise _failure("cancelled")
        elif share is not None:
            pressed = _play_seen(project_file, share, play_id)
            cancelled = _cancelled_by_guest.get(project_file, {}).get(share)
            if cancelled is not None:
                if pressed is None or pressed < cancelled:
                    raise SourceCancelledError(
                        "Fetching the freed originals was cancelled through this share link. "
                        "Press Play to fetch them again."
                    )
                _forget_link_cancel(project_file, share)
        _asked_after[project_file] = _host_cancels.get(project_file, 0)
    raise SourceRestoringError(
        "Your originals are being fetched back from your bucket. Try again in a moment.",
        job_id=shared_job_manager().start_restore(project_file),
    )


def restore_freed(
    ws: ProjectWorkspace,
    *,
    wait: bool = True,
    guest: bool = False,
    cancel_check: Callable[[], bool] | None = None,
    picture: Collection[str] = (),
    sound: bool = True,
    play_id: str | None = None,
) -> EpisodeProject:
    """Return the project with no freed original of its sound missing, else raise.

    Camera video is left in the bucket, since it can be hundreds of gigabytes and only an export
    needs it: *picture* names those files, by stored path, and a request has to wait for them.
    Without *sound* only they are fetched.
    Raises ``source_released`` with why the restore failed, or, with ``wait=False``,
    ``source_restoring`` while a restore job runs. A ``guest`` request does not restart a
    restore the host cancelled, nor one cancelled through its own share link. Only a fetch with
    the *sound* forgets a cancel: the host's forgets every one, a link's job only that link's.
    *play_id* names a guest's Play press: a press first seen after that link's own cancel
    fetches again, and a resend of an earlier press does not.
    ``cancel_check`` stops a waiting restore.
    """
    project = ws.project
    if project_or_render_lock_held(project):
        raise RestoreUnderLockError("restore_freed must run before the project or render lock")
    if any(not (project.workspace_path() / s.path).is_file() for s in project.sources):
        project = ws.reload()
    if not _missing(project, picture, sound=sound):
        # Without the sound this says nothing about what a listener's request would fetch.
        if sound:
            with _guard:
                _failed.pop(ws.path, None)
                _forget_cancels(ws.path)
        return project
    if not wait:
        _request_restore(ws.path, guest=guest, share=ws.share_author, play_id=play_id)
    share = _guest_job.get()
    if sound:
        with _guard:
            if share is None:
                _forget_cancels(ws.path)
            else:
                _forget_link_cancel(ws.path, share)
    try:
        _restore_missing(ws, cancel_check, picture, sound=sound)
    except CancelledProgress:
        with _guard:
            if share is None:
                _note_host_cancel(ws.path)
            else:
                _cancelled_by_guest.setdefault(ws.path, {})[share] = next(_moments)
        raise
    return ws.reload()


__all__ = [
    "PLAY_ID_PATTERN",
    "RestoreUnderLockError",
    "SourceRestoringError",
    "restore_freed",
    "restoring_for_guest",
    "run_restore_job",
]
