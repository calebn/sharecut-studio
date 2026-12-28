"""In-process coordination for readers of mutable episode state."""

from __future__ import annotations

import functools
import hashlib
import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import ClassVar, Concatenate, ParamSpec, TypeVar

from filelock import Timeout

from podcast_mcp.models import (
    EPISODE_PROJECT_FILENAME,
    EpisodeProject,
    project_file_path,
    record_artifacts_dir,
    workspace_artifacts_dir,
)
from podcast_mcp.util.file_locks import (
    acquire_file_lock,
    file_lock_holder_pid,
    hold_shared_file_lock,
    shared_file_lock,
    shared_file_lock_held,
)
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.keyed_lock import KeyedLocks
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.workspace_admission import operation, project_ref

_locks: KeyedLocks[str, RLock] = KeyedLocks(RLock)

FileRevision = tuple[int, int, int, int]

PROJECT_COMMIT_LOCK_TIMEOUT_SEC = 30.0
RENDER_LOCK_TIMEOUT_SEC = 3600.0
# MCP timeline tools wait this long for the render lock (a cancelled request stops the wait
# sooner), then RenderBusyError.
REQUEST_RENDER_LOCK_TIMEOUT_SEC = 30.0
# The idle pre-measure gives way to any render that holds the lock.
BACKGROUND_RENDER_LOCK_TIMEOUT_SEC = 2.0
RENDER_LOCK_POLL_SEC = 0.5

#: Shared across every adapter that maps a busy lock to a structured error (#488): the
#: GUI's ``X-Sharecut-Error-Code`` header, the MCP tool result's ``structured_content``,
#: and the guest remote-MCP JSON-RPC error ``data``.
PROJECT_BUSY_CODE = "project_busy"
#: Fixed text for ``ProjectBusyError`` (never names the lock path).
PROJECT_BUSY_MESSAGE = "Project is busy in another process; try again"
#: Fallback for a raw ``filelock.Timeout`` that is not one of ours (e.g. the transcript-context
#: lock, #396/#401): its default ``str()`` includes the lock path, which adapters must not leak.
LOCK_BUSY_MESSAGE = "This project is busy; try again"
#: Fixed text for a busy transcript-context lock (#396/#401), shared by the CLI and GUI.
TRANSCRIPT_CONTEXT_BUSY_MESSAGE = "Transcript context is busy; try again"

log = logging.getLogger(__name__)
_P = ParamSpec("_P")
_R = TypeVar("_R")

# (private step copy, live project it was copied from) for the running pipeline step (#357).
_step_copy: ContextVar[tuple[EpisodeProject, EpisodeProject] | None] = ContextVar(
    "pipeline_step_copy", default=None
)

# Cancel callback for render_lock waits in this context (a pipeline run's cancel_check).
_render_cancel_check: ContextVar[Callable[[], bool] | None] = ContextVar(
    "render_cancel_check", default=None
)


@dataclass(frozen=True)
class LockContention:
    waited_seconds: float
    holder_pid: int | None


class ProjectBusyError(Timeout):
    """A cross-process project lock timed out: the commit lock (#488) or a record room guard.

    A ``filelock.Timeout`` subclass, so every existing ``except Timeout`` keeps working.
    Fixed text that never names the lock path; every adapter's single busy-error choke
    point (CLI ``BusyErrorGroup``, MCP ``install_tool_errors``, guest remote MCP, and the
    GUI's app-wide exception handler) maps it to the same ``project_busy`` code.
    """

    lock_name: ClassVar[str] = "project commit"

    def __init__(self, lock_file: str, *, contention: LockContention | None = None) -> None:
        super().__init__(lock_file)
        self.contention = contention

    def __str__(self) -> str:
        return PROJECT_BUSY_MESSAGE


class RenderBusyError(ProjectBusyError):
    """Another render of this workspace held ``render_lock`` past the caller's timeout (#482).

    A ``ProjectBusyError`` (so, transitively, a ``filelock.Timeout``): every adapter that
    maps a busy project lock to ``project_busy`` maps this one the same way (#488).
    """

    lock_name = "render"

    def __str__(self) -> str:
        return "another render of this project is in progress; try again when it finishes"


class RecordRoomBusyError(ProjectBusyError):
    """The record room guard timed out."""

    lock_name = "record room"


def busy_message(exc: Timeout) -> str:
    """Fixed, path-free text for a busy lock timeout.

    ``ProjectBusyError`` (and ``RenderBusyError``) already format their own message without
    the lock path; a raw ``filelock.Timeout`` — e.g. the transcript-context lock (#396/#401)
    — gets a generic fallback instead of leaking its path (``str(Timeout)`` includes it).
    """
    if isinstance(exc, ProjectBusyError):
        return str(exc)
    return LOCK_BUSY_MESSAGE


def _workspace_key(project: EpisodeProject) -> str:
    return str(project.workspace_path().resolve())


def project_commit_lock_path(project: EpisodeProject) -> Path:
    """Lock file for cross-process commits (not under ``history/``: that dir arms index writes)."""
    return (
        workspace_artifacts_dir(project.workspace_path().resolve())
        / f"{EPISODE_PROJECT_FILENAME}.lock"
    )


def render_lock_path(project: EpisodeProject) -> Path:
    """Lock file serializing writers of stems, ``premix.wav`` and ``mastered.wav`` (#482)."""
    return workspace_artifacts_dir(project.workspace_path().resolve()) / "render.lock"


def transcript_context_lock_path(workspace: Path) -> Path:
    """Writer lock for ``transcript_context.yaml``; stores nothing."""
    return workspace_artifacts_dir(workspace) / "transcript_context.yaml.lock"


def asr_cache_lock_path(project: EpisodeProject, family: str) -> Path:
    """Publication/pruning lock for one ASR cache family (``{id}_{audio16}``); stores nothing."""
    return workspace_artifacts_dir(project.workspace_path()) / f"transcript-cache-{family}.lock"


def prosody_lock_path(prosody_dir: Path, safe_track_id: str) -> Path:
    """Per-track prosody profile writer lock inside ``transcripts/prosody/``; stores nothing."""
    return prosody_dir / f"{safe_track_id}.lock"


def waveform_lock_path(peaks_dir: Path) -> Path:
    """Lock for pyramid reuse, publication, pruning and GC in ``artifacts/peaks/``."""
    return peaks_dir / ".waveform.lock"


def play_cache_lock_path(play_cache_dir: Path) -> Path:
    """Lock for ``artifacts/play_cache/`` lease refresh and pruning; stores nothing."""
    return play_cache_dir / ".cache.lock"


def grounded_copy_lock_path(workspace: Path) -> Path:
    """Writer lock for ``artifacts/deliver/grounded_copy.json``; stores nothing."""
    return workspace_artifacts_dir(workspace.resolve()) / "deliver" / ".grounded_copy.lock"


def overlay_sound_lock_path(workspace: Path, name: str) -> Path:
    """Lock for taking one sound out of a b-roll file, by how its WAV is named; stores nothing."""
    return workspace_artifacts_dir(workspace.resolve()) / f"overlay{name}.lock"


@contextmanager
def grounded_copy_lock(workspace: Path, *, timeout: float = 10.0) -> Iterator[None]:
    """Serialize ``artifacts/deliver/grounded_copy.json`` writes across threads and processes."""
    with hold_shared_file_lock(grounded_copy_lock_path(workspace), timeout=timeout):
        yield


def record_session_summaries_lock_path(workspace_dir: Path) -> Path:
    """Writer lock for ``artifacts/record_session_summaries.json``; stores nothing."""
    return workspace_artifacts_dir(workspace_dir.resolve()) / "record_session_summaries.json.lock"


@contextmanager
def record_session_summaries_lock(workspace_dir: Path, *, timeout: float = 10.0) -> Iterator[None]:
    """Serialize ``artifacts/record_session_summaries.json`` writes across threads and processes."""
    with hold_shared_file_lock(record_session_summaries_lock_path(workspace_dir), timeout=timeout):
        yield


def record_ingest_lock_path(
    workspace_dir: Path, session_id: str, kind: str, participant_id: str
) -> Path:
    """Cross-process lock for one participant's uploads of one kind; the file holds no data."""
    key = "\n".join((session_id, kind, participant_id)).encode()
    name = f"ingest-{hashlib.sha256(key).hexdigest()[:16]}.lock"
    return record_artifacts_dir(workspace_dir) / name


def record_land_lock_path(workspace_dir: Path, session_id: str) -> Path:
    """Cross-process land/discard lock for one record room; the file holds no data.

    Per session, like the in-process lock, so overlapping rooms in one workspace do not
    block each other.
    """
    return record_artifacts_dir(workspace_dir) / f"land-{session_id}.lock"


def record_room_lock_path(workspace_dir: Path) -> Path:
    """Cross-process lock for minting, restoring and revoking record rooms; the file holds no data.

    Per workspace, since a mint replaces whichever room is live there.
    """
    return record_artifacts_dir(workspace_dir) / "room.lock"


def project_state_lock(project: EpisodeProject) -> RLock:
    """Return the in-process lock shared by this workspace's mutations and reads."""
    return _locks.get(_workspace_key(project))


def snapshot_project(project: EpisodeProject) -> EpisodeProject:
    """Copy a consistent project state before asynchronous render work."""
    with project_state_lock(project):
        return project.model_copy(deep=True)


def file_revision(path: Path) -> FileRevision:
    """Identity of a file that may be atomically replaced."""
    return file_stamp(path).revision


def file_revision_key(path: Path) -> str:
    """``file_revision`` as a 16-hex string, for cache file names and persisted staleness keys."""
    return short_digest(repr(file_revision(path)))


def project_file_revision(project: EpisodeProject) -> FileRevision | None:
    """Identity of the atomically replaced project JSON, if it exists."""
    try:
        return file_revision(project_file_path(project.workspace_path()))
    except FileNotFoundError:
        return None


@contextmanager
def step_copy(live: EpisodeProject, work: EpisodeProject) -> Iterator[None]:
    """Mark ``work`` as a pipeline step's private copy of ``live`` for this context (#357)."""
    token = _step_copy.set((work, live))
    try:
        yield
    finally:
        _step_copy.reset(token)


def live_project(project: EpisodeProject) -> EpisodeProject:
    """The live project ``project`` was copied from for a pipeline step, else ``project``.

    Guards that must notice concurrent in-memory edits (the stem render's "project changed
    during rendering" check) compare against this, not against the step's private copy,
    which nothing else mutates.
    """
    pair = _step_copy.get()
    if pair is not None and pair[0] is project:
        return pair[1]
    return project


@contextmanager
def _hold_state_lock(project: EpisodeProject) -> Iterator[None]:
    """Hold ``project_state_lock``; a wait stops once the context's cancel check turns true.

    Another thread of this process (Studio's mix build) can hold the lock for minutes while
    a handed-off CLI command waits here (#1733). With a cancel check bound (a request, a
    pipeline run, a handed-off command) the wait polls it, so Ctrl+C ends the command
    instead of leaving it to run once the lock frees.
    """
    state_lock = project_state_lock(project)
    check = current_cancel_check()
    if check is None:
        with state_lock:
            yield
        return
    while not state_lock.acquire(timeout=RENDER_LOCK_POLL_SEC):
        if check():
            raise CancelledProgress("cancelled while waiting for the project")
    try:
        yield
    finally:
        state_lock.release()


@contextmanager
def project_commit_lock(project: EpisodeProject, *, timeout: float | None = None) -> Iterator[None]:
    """Serialize history-index + project-JSON commits across threads and processes.

    Lock order: the in-process ``project_state_lock`` RLock first, then the shared
    per-workspace file lock (re-entrant per thread). Never take the file lock without
    the state lock. Take it before any sqlite write transaction (``SyncStore.write_transaction``
    / ``append_and_apply`` / ``BEGIN IMMEDIATE``), never while one is open: the order is
    project lock, then sqlite write lock, or two processes can deadlock until a timeout.
    ``ProjectWorkspace.transaction()`` holds it from the reload through the
    commit, so read-modify-write is serialized across processes (#213).

    Raises ``ProjectBusyError`` (a ``filelock.Timeout`` subclass) after
    ``timeout`` (default ``PROJECT_COMMIT_LOCK_TIMEOUT_SEC``) if *acquiring* the file lock
    times out. A ``filelock.Timeout`` raised by the body once the lock is held (a nested lock, e.g.
    the transcript-context lock, #396/#401) propagates unchanged — only the acquire is
    rewrapped (#488).
    """
    admitted_timeout = PROJECT_COMMIT_LOCK_TIMEOUT_SEC if timeout is None else timeout
    with (
        operation(
            project_ref(project), timeout=admitted_timeout, cancel_check=current_cancel_check()
        ),
        _hold_state_lock(project),
    ):
        lock_path = project_commit_lock_path(project)
        lock = shared_file_lock(lock_path)
        started = time.monotonic()
        try:
            acquire_file_lock(lock, timeout=admitted_timeout)
        except Timeout as exc:
            waited = time.monotonic() - started
            raise ProjectBusyError(
                str(lock_path),
                contention=LockContention(waited, file_lock_holder_pid(lock_path)),
            ) from exc
        try:
            yield
        finally:
            lock.release()


@contextmanager
def render_cancel_scope(cancel_check: Callable[[], bool] | None) -> Iterator[None]:
    """Let ``render_lock`` waits in this context stop once ``cancel_check()`` is true.

    ``None`` keeps the enclosing scope's check, so a nested scope never hides an outer
    cancel (an MCP request's, or an outer pipeline run's).
    """
    token = _render_cancel_check.set(
        cancel_check if cancel_check is not None else _render_cancel_check.get()
    )
    try:
        yield
    finally:
        _render_cancel_check.reset(token)


def current_cancel_check() -> Callable[[], bool] | None:
    """The ``cancel_check`` bound by ``render_cancel_scope`` (a pipeline run's, or an MCP
    request's via ``install_request_cancel``), else None."""
    return _render_cancel_check.get()


class RenderLockOrderError(RuntimeError):
    """A first ``render_lock`` acquire while this thread holds the project commit lock (#482)."""


def render_lock_held(project: EpisodeProject) -> bool:
    """Whether this thread holds ``render_lock(project)`` (the file lock is thread-local)."""
    return shared_file_lock_held(render_lock_path(project))


def _commit_lock_held(project: EpisodeProject) -> bool:
    return shared_file_lock_held(project_commit_lock_path(project))


def project_or_render_lock_held(project: EpisodeProject) -> bool:
    """Whether this thread holds the project commit lock or the render lock."""
    return _commit_lock_held(project) or render_lock_held(project)


@contextmanager
def render_lock(
    project: EpisodeProject,
    *,
    timeout: float = RENDER_LOCK_TIMEOUT_SEC,
    cancel_check: Callable[[], bool] | None = None,
) -> Iterator[None]:
    """Serialize render writers of this workspace across threads and processes (#356, #482).

    Held around every write of ``artifacts/tracks/<id>.wav`` + ``.hash``, ``premix.wav`` +
    ``premix.hash`` and ``mastered.wav`` + ``mastered.hash`` (stem render, mix, master,
    export, bleed-mute rewrite, on-demand ``ensure_stem``). Re-entrant per thread. Stem
    worker threads of the holder never take it: the file lock is thread-local, so a worker
    would wait on its own parent. Readers never take it.

    Lock order: take it before ``project_state_lock`` / ``project_commit_lock``, never while
    holding them (unless this thread already holds it). A first acquire while this thread
    holds the commit lock raises ``RuntimeError`` instead of risking a deadlock.

    Use ``@with_render_lock`` on functions whose first argument is the project (pipeline
    steps, ``rerender_preview``), and ``with render_lock(project):`` in services, which
    hold ``self.ws.project``.

    Waits in ``RENDER_LOCK_POLL_SEC`` slices for up to ``timeout``. Between slices,
    ``cancel_check`` (or the one set by ``render_cancel_scope``) returning true raises
    ``CancelledProgress``. After ``timeout`` it raises ``RenderBusyError``.
    """
    if not render_lock_held(project) and _commit_lock_held(project):
        raise RenderLockOrderError(
            "render_lock taken while holding project_commit_lock; lock order is the render "
            "lock, then the project locks (#482)"
        )
    check = cancel_check if cancel_check is not None else current_cancel_check()
    deadline = time.monotonic() + timeout
    with (
        operation(project_ref(project), timeout=timeout, cancel_check=check),
        _render_file_lock(
            project, timeout=max(0.0, deadline - time.monotonic()), cancel_check=check
        ),
    ):
        yield


@contextmanager
def _render_file_lock(
    project: EpisodeProject, *, timeout: float, cancel_check: Callable[[], bool] | None
) -> Iterator[None]:
    lock = shared_file_lock(render_lock_path(project))
    check = cancel_check if cancel_check is not None else current_cancel_check()
    started = time.monotonic()
    deadline = started + timeout
    try:
        acquire_file_lock(lock, timeout=0)
    except Timeout:
        log.info("waiting for another render of %s", project.workspace_path())
        while True:
            if check is not None and check():
                raise CancelledProgress("cancelled while waiting for another render") from None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                waited = time.monotonic() - started
                lock_path = render_lock_path(project)
                raise RenderBusyError(
                    str(lock_path),
                    contention=LockContention(waited, file_lock_holder_pid(lock_path)),
                ) from None
            try:
                acquire_file_lock(lock, timeout=min(RENDER_LOCK_POLL_SEC, remaining))
                break
            except Timeout:
                continue
    try:
        yield
    finally:
        lock.release()


def with_render_lock(
    fn: Callable[Concatenate[EpisodeProject, _P], _R],
) -> Callable[Concatenate[EpisodeProject, _P], _R]:
    """Decorator: hold ``render_lock`` of the first argument (the project) around ``fn``.

    For project-first functions (pipeline steps, ``rerender_preview``); services use
    ``with render_lock(self.ws.project):``.
    """

    @functools.wraps(fn)
    def wrapper(project: EpisodeProject, /, *args: _P.args, **kwargs: _P.kwargs) -> _R:
        with render_lock(project):
            return fn(project, *args, **kwargs)

    return wrapper
