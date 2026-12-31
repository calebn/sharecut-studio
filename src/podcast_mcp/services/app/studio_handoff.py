"""Studio host announcement, quiescence fencing, and CLI handoff orchestration (#1733)."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import ipaddress
import logging
import os
import queue
import secrets
import socket
import threading
import time
import uuid
import weakref
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from podcast_mcp import __version__, settings
from podcast_mcp.models.actor import HostAgent, HostPerson
from podcast_mcp.project.io import resolve_project_path
from podcast_mcp.services.app.studio_host import (
    StudioHost,
    announce_studio_host,
    new_instance_id,
    new_token,
    read_studio_host,
    studio_host_path,
    withdraw_studio_host,
)
from podcast_mcp.services.app.workspace_quiescence import (
    ParticipantRegistration,
    WorkspaceGeneration,
    WorkspaceQuiescingError,
    current_workspace_generation,
    get_quiescence_coordinator,
    is_workspace_admitting,
    is_workspace_warmup_suspended,
    normalize_workspace_path,
)
from podcast_mcp.services.document import queue_room_tone_pools
from podcast_mcp.services.jobs import LIVE_JOB_STATUSES
from podcast_mcp.services.session_sync import is_bind_loopback
from podcast_mcp.util import host_platform
from podcast_mcp.util.process import pid_is_alive

log = logging.getLogger(__name__)

MAX_CONCURRENT_RUNS = 8
HEARTBEAT_SEC = 5.0
#: A handed-off command that has run this long is probably waiting for Studio's own job.
BUSY_NOTICE_AFTER_SEC = 2.0
BUSY_NOTICE_EVERY_SEC = 30.0
#: How often a serving Studio checks that its announcement is still there (#2534).
ANNOUNCE_CHECK_SEC = 2.0
_PINGABLE_ADDRESSES = ("127.0.0.1", "::1")


@dataclass
class HandoffRun:
    """In-flight handed-off command state, cancellation flag, and event queue."""

    id: str
    cancel: threading.Event = field(default_factory=threading.Event)
    events: queue.Queue[dict[str, Any]] = field(default_factory=queue.Queue)

    def emit(self, kind: str, **fields: Any) -> None:
        self.events.put({"t": kind, **fields})


@dataclass(frozen=True)
class ProjectMatch:
    """Result of matching a requested episode path against the served project."""

    served: Path
    hardlink_alias: bool


@dataclass(frozen=True)
class StudioHandoffHooks:
    """Injectable boundaries for announcement I/O, warmups, and handed-off command execution."""

    announce_studio_host: Callable[[Path, StudioHost], Any] = announce_studio_host
    withdraw_studio_host: Callable[[Path, str], Any] = withdraw_studio_host
    read_studio_host: Callable[[Path | str], StudioHost | None] = read_studio_host
    queue_room_tone_pools: Callable[[Path], Any] = queue_room_tone_pools
    execute_command: Callable[..., int] | None = None
    busy_notice_after_sec: float = BUSY_NOTICE_AFTER_SEC
    busy_notice_every_sec: float = BUSY_NOTICE_EVERY_SEC


class StudioAnnouncementParticipant:
    """``QuiesceParticipant`` pausing Studio host announcements for one workspace."""

    def __init__(self, state: StudioHostState, *, participant_id: str | None = None) -> None:
        self._state_ref = weakref.ref(state)
        self._participant_id = participant_id or f"studio-announce:{state.instance}"

    @property
    def participant_id(self) -> str:
        return self._participant_id

    def request_drain(self, token: WorkspaceGeneration, deadline: float) -> None:
        del deadline
        state = self._state_ref()
        if state is not None:
            state.pause_workspace_announcements(token.workspace, generation=token.generation)

    def wait_drained(self, token: WorkspaceGeneration, deadline: float) -> bool:
        state = self._state_ref()
        if state is None:
            return True
        return state.wait_announcements_drained(token.workspace, deadline=deadline)


class StudioHostState:
    """This Studio run's identity, announcement fencing state, and active handoff runs."""

    def __init__(self, bind_host: str) -> None:
        self.instance = new_instance_id()
        self.token = new_token()
        self.bind_host = bind_host
        self.port: int | None = None
        #: The address the socket is bound to, which tells a name or a wildcard from a literal.
        self.listen_host: str | None = None
        self.announced: Path | None = None
        self.runs: dict[str, HandoffRun] = {}
        self.lock = threading.Lock()
        # Serializes announce/withdraw so overlapping pins and a shutdown cannot orphan a file.
        self.announce_lock = threading.RLock()
        self._quiesce_lock = threading.Lock()
        self._quiesce_cond = threading.Condition(self._quiesce_lock)
        self._in_flight_announcements: dict[Path, int] = {}
        self._paused_workspaces: dict[Path, int] = {}
        self._announcement_reg: ParticipantRegistration | None = None
        #: Studios whose announcement this one replaced as ended (#2534). One that writes the file
        #: again is alive somewhere (another computer or container), so it is left alone.
        self.replaced: set[str] = set()

    def bind_announcement_participant(self, workspace: Path | None) -> None:
        """Register this Studio's announcement participant on ``workspace`` (or unregister)."""
        key = normalize_workspace_path(workspace) if workspace is not None else None
        old: ParticipantRegistration | None = None
        with self._quiesce_lock:
            existing = self._announcement_reg
            if key is not None and existing is not None and existing.token.workspace == key:
                return
            old, self._announcement_reg = existing, None
        if old is not None:
            old.unregister()
        if key is None:
            return
        try:
            reg = get_quiescence_coordinator().register_participant(key, self.quiesce_participant())
        except WorkspaceQuiescingError:
            return
        with self._quiesce_lock:
            if self._announcement_reg is None:
                self._announcement_reg = reg
            else:
                reg.unregister()

    def pause_workspace_announcements(self, workspace: Path, *, generation: int) -> None:
        """Stop new ``studio-host.json`` writes for ``workspace`` at or below ``generation``."""
        key = normalize_workspace_path(workspace)
        with self._quiesce_lock:
            prev = self._paused_workspaces.get(key)
            if prev is None or generation > prev:
                self._paused_workspaces[key] = generation

    def wait_announcements_drained(self, workspace: Path, *, deadline: float) -> bool:
        """Wait for any in-flight announcement write on ``workspace`` to exit before ``deadline``."""
        key = normalize_workspace_path(workspace)
        with self._quiesce_cond:
            while self._in_flight_announcements.get(key, 0) > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._quiesce_cond.wait(timeout=remaining)
            return True

    def quiesce_participant(
        self, *, participant_id: str | None = None
    ) -> StudioAnnouncementParticipant:
        """Return a ``QuiesceParticipant`` that fences and drains announcement writes."""
        return StudioAnnouncementParticipant(self, participant_id=participant_id)

    def _begin_announcement(self, workspace: Path) -> int | None:
        key = normalize_workspace_path(workspace)
        with self._quiesce_lock:
            if not is_workspace_admitting(key) or is_workspace_warmup_suspended(key):
                return None
            generation = current_workspace_generation(key)
            paused_gen = self._paused_workspaces.get(key)
            if paused_gen is not None:
                if generation <= paused_gen:
                    return None
                self._paused_workspaces.pop(key, None)
            self._in_flight_announcements[key] = self._in_flight_announcements.get(key, 0) + 1
            return generation

    def _end_announcement(self, workspace: Path) -> None:
        key = normalize_workspace_path(workspace)
        with self._quiesce_lock:
            remaining = self._in_flight_announcements.get(key, 1) - 1
            if remaining <= 0:
                self._in_flight_announcements.pop(key, None)
                self._quiesce_cond.notify_all()
            else:
                self._in_flight_announcements[key] = remaining

    def _can_write_announcement(self, workspace: Path, *, generation: int) -> bool:
        key = normalize_workspace_path(workspace)
        with self._quiesce_lock:
            paused_gen = self._paused_workspaces.get(key)
            if paused_gen is not None and generation <= paused_gen:
                return False
            return is_workspace_admitting(key, generation=generation) and not (
                is_workspace_warmup_suspended(key)
            )

    @property
    def address(self) -> str | None:
        """The address local processes reach this Studio at, or None when it is not known."""
        if self.bind_host in {"", "localhost"}:
            return "127.0.0.1"
        literal = self.listen_host or self.bind_host
        try:
            address = ipaddress.ip_address(literal)
        except ValueError:
            return None
        if address.is_unspecified:
            return "::1" if address.version == 6 else "127.0.0.1"
        return str(address)


def _host_state(app_state: Any) -> StudioHostState:
    return cast(StudioHostState, app_state.studio_host)


def workspace_of_served(project_path: Path | str) -> Path | None:
    """Resolve the normalized parent workspace directory of ``project_path`` if readable."""
    try:
        return normalize_workspace_path(resolve_project_path(project_path).parent)
    except (OSError, ValueError):
        return None


def _withdraw(project_path: Path, state: StudioHostState, hooks: StudioHandoffHooks) -> None:
    try:
        hooks.withdraw_studio_host(project_path, state.instance)
    except OSError:
        log.warning("Could not withdraw the Studio announcement for %s", project_path)


def _announce_locked(
    app_state: Any,
    state: StudioHostState,
    *,
    workspace: Path | None = None,
    generation: int | None = None,
    hooks: StudioHandoffHooks = StudioHandoffHooks(),
) -> None:
    served = app_state.served_project
    previous, state.announced = state.announced, None
    if previous is not None and previous != served:
        prev_ws = workspace_of_served(previous)
        if prev_ws is None or is_workspace_admitting(prev_ws):
            _withdraw(previous, state, hooks)
    address = state.address
    if served is None or state.port is None or address is None:
        return
    target_ws = workspace if workspace is not None else workspace_of_served(served)
    if target_ws is not None:
        if generation is not None:
            if not state._can_write_announcement(target_ws, generation=generation):
                return
        elif not is_workspace_admitting(target_ws) or is_workspace_warmup_suspended(target_ws):
            return
    # Handed-off commands are not served here, so the announcement's token would only leak.
    if not host_platform.current().loopback_is_trusted:
        return
    try:
        hooks.announce_studio_host(
            served,
            StudioHost(
                instance=state.instance,
                pid=os.getpid(),
                host=address,
                port=state.port,
                token=state.token,
                version=__version__,
                hostname="" if address in _PINGABLE_ADDRESSES else socket.gethostname(),
                tls=bool(getattr(app_state, "listen_tls", False)),
                tls_certfile=str(getattr(app_state, "listen_tls_certfile", "") or ""),
            ),
        )
    except OSError:
        log.warning("Could not announce Studio for %s; the CLI will write directly", served)
        return
    state.announced = Path(served)


def announce_served_project(
    app_state: Any, *, hooks: StudioHandoffHooks = StudioHandoffHooks()
) -> None:
    """Announce the served project to local CLIs, and withdraw the one it replaces."""
    state = _host_state(app_state)
    served = app_state.served_project
    ws = workspace_of_served(served) if served is not None else None
    generation: int | None = None
    if ws is not None:
        generation = state._begin_announcement(ws)
        if generation is None:
            return
        state.bind_announcement_participant(ws)
    try:
        with state.announce_lock:
            _announce_locked(app_state, state, workspace=ws, generation=generation, hooks=hooks)
    finally:
        if ws is not None:
            state._end_announcement(ws)


def set_served_project(
    app_state: Any,
    project_path: Path | None,
    *,
    hooks: StudioHandoffHooks = StudioHandoffHooks(),
) -> None:
    """Point this Studio state at ``project_path`` (None: none), keeping the announcement true."""
    app_state.served_project = project_path
    app_state.jobs.set_served_project(project_path)
    ws = workspace_of_served(project_path) if project_path is not None else None
    _host_state(app_state).bind_announcement_participant(ws)
    announce_served_project(app_state, hooks=hooks)
    if project_path is not None and (
        ws is None or (is_workspace_admitting(ws) and not is_workspace_warmup_suspended(ws))
    ):
        # A project at a new path has no room-tone pool under its key: record it now, ahead of
        # the idle warms the UI starts once it has loaded the project.
        hooks.queue_room_tone_pools(project_path)


def finalize_served_project(
    app_state: Any, *, hooks: StudioHandoffHooks = StudioHandoffHooks()
) -> None:
    """Announce and schedule warmups once the served project's workspace is authoritative."""
    served = getattr(app_state, "served_project", None)
    if served is None:
        return
    ws = workspace_of_served(served)
    if ws is not None and (not is_workspace_admitting(ws) or is_workspace_warmup_suspended(ws)):
        return
    _host_state(app_state).bind_announcement_participant(ws)
    announce_served_project(app_state, hooks=hooks)
    hooks.queue_room_tone_pools(served)


def keep_announced(app_state: Any, *, hooks: StudioHandoffHooks = StudioHandoffHooks()) -> None:
    """Announce again when the file no longer points at a live Studio (#2534)."""
    state = _host_state(app_state)
    served = app_state.served_project
    if served is None or state.port is None:
        return
    ws = workspace_of_served(served)
    generation: int | None = None
    if ws is not None:
        generation = state._begin_announcement(ws)
        if generation is None:
            return
        state.bind_announcement_participant(ws)
    try:
        with state.announce_lock:
            served = app_state.served_project
            if served is None or state.port is None:
                return
            current = hooks.read_studio_host(served)
            if current is None:
                # A file it cannot read stays; a project folder deleted or moved away is not
                # brought back by announcing into it.
                if studio_host_path(served).exists() or not resolve_project_path(served).is_file():
                    return
            elif (
                current.instance == state.instance
                or current.instance in state.replaced
                or pid_is_alive(current.pid)
            ):
                return
            _announce_locked(app_state, state, workspace=ws, generation=generation, hooks=hooks)
            # Only once its file is replaced: a failed write leaves it named there, to retry.
            if current is not None and state.announced is not None:
                state.replaced.add(current.instance)
    finally:
        if ws is not None:
            state._end_announcement(ws)


@contextlib.asynccontextmanager
async def keeping_announced(
    check_fn: Callable[[], None],
    *,
    interval_sec: float = ANNOUNCE_CHECK_SEC,
) -> AsyncIterator[None]:
    """Run ``check_fn`` every ``interval_sec`` while the server runs."""

    async def check() -> None:
        while True:
            await asyncio.sleep(interval_sec)
            try:
                await asyncio.to_thread(check_fn)
            except Exception:
                log.warning("Could not check the Studio announcement", exc_info=True)

    task = asyncio.create_task(check(), name="studio-announcement")
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def listening(
    app_state: Any,
    *,
    port: int,
    host: str | None = None,
    hooks: StudioHandoffHooks = StudioHandoffHooks(),
) -> None:
    """Record bound listen port/host and announce this Studio to local CLIs."""
    state = _host_state(app_state)
    state.port = port
    state.listen_host = host
    _LISTENING.add(state)
    announce_served_project(app_state, hooks=hooks)


def stopped(app_state: Any, *, hooks: StudioHandoffHooks = StudioHandoffHooks()) -> None:
    """Withdraw the Studio announcement and signal cancellation to active handoff runs."""
    state = _host_state(app_state)
    state.bind_announcement_participant(None)
    with state.announce_lock:
        announced, state.announced = state.announced, None
        state.port = None
        if announced is not None:
            _withdraw(announced, state, hooks)
    for run in list(state.runs.values()):
        run.cancel.set()


def check_handoff_token(state: StudioHostState, provided: str) -> bool:
    """Constant-time check comparing ``provided`` against ``state.token``."""
    return secrets.compare_digest(provided.encode(), state.token.encode())


def match_served_project(served: Path | None, project: Path | str) -> ProjectMatch | None:
    """Check whether ``project`` resolves to the same file as ``served`` and detect hardlinks."""
    if served is None:
        return None
    try:
        requested = resolve_project_path(project)
        served_path = resolve_project_path(served)
        requested_stat = requested.stat()
        if not os.path.samestat(requested_stat, served_path.stat()):
            return None
        return ProjectMatch(served_path, requested != served_path and requested_stat.st_nlink > 1)
    except (OSError, ValueError):
        return None


@dataclass(frozen=True)
class PageSessionAnswer:
    """What a run tells a second launch: its identity and its session token.

    The token is None for a Studio bound to loopback alone, which has none to give.
    """

    instance: str
    session_token: str | None
    bind_host: str


#: The Studios serving from this process, which hold their session token already.
_LISTENING: weakref.WeakSet[StudioHostState] = weakref.WeakSet()


def _answer(state: StudioHostState) -> PageSessionAnswer:
    token = None if is_bind_loopback(state.bind_host) else settings.text("PODCAST_SESSION_TOKEN")
    return PageSessionAnswer(state.instance, token or None, state.bind_host)


def own_page_session(port: int) -> PageSessionAnswer | None:
    """The answer of the Studio this process serves on ``port``, if it serves one there."""
    for state in list(_LISTENING):
        if state.port == port:
            return _answer(state)
    return None


def serves_here() -> bool:
    """Whether this process is a running Studio."""
    return any(state.port is not None for state in list(_LISTENING))


def page_session(
    state: StudioHostState, served: Path | None, project: str
) -> PageSessionAnswer | None:
    """This run's answer to a second launch; None for another project."""
    if match_served_project(served, project) is None:
        return None
    return _answer(state)


def busy_notice(jobs: Any, project: str) -> str | None:
    """Describe Studio's own active job blocking ``project``, or None when idle."""
    status = jobs.status(project)
    own = [
        job
        for job in status.get("jobs", [])
        if job.get("kind") != "agent"
        and not job.get("automatic")
        and job.get("status") in LIVE_JOB_STATUSES
    ]
    if not own:
        return None
    job = own[0]
    what = job.get("label") or job.get("kind") or "a job"
    elapsed = int(job.get("elapsed_sec") or 0)
    return (
        f"Studio is busy with {what} ({elapsed}s so far); this command waits for it if it needs "
        "the project."
    )


def _say_when_studio_is_busy(
    jobs: Any,
    handed: HandoffRun,
    project: str,
    finished: threading.Event,
    *,
    after_sec: float,
    every_sec: float,
) -> None:
    wait = after_sec
    while not finished.wait(wait):
        notice = busy_notice(jobs, project)
        if notice is not None:
            handed.emit("err", s=notice + "\n")
        wait = every_sec


def _run_handoff_worker(
    state: StudioHostState,
    handed: HandoffRun,
    jobs: Any,
    argv: list[str],
    project: str,
    actor: HostPerson | HostAgent,
    hooks: StudioHandoffHooks,
) -> None:
    code = 1
    finished = threading.Event()
    threading.Thread(
        target=_say_when_studio_is_busy,
        args=(jobs, handed, project, finished),
        kwargs={
            "after_sec": hooks.busy_notice_after_sec,
            "every_sec": hooks.busy_notice_every_sec,
        },
        name=f"handoff-notice-{handed.id[:8]}",
        daemon=True,
    ).start()
    try:
        if hooks.execute_command is None:
            raise RuntimeError("execute_command hook is required for handoff worker")
        code = contextvars.Context().run(
            hooks.execute_command,
            argv,
            actor=actor,
            cancel=handed.cancel.is_set,
            stdout=lambda text: handed.emit("out", s=text),
            stderr=lambda text: handed.emit("err", s=text),
        )
    except Exception:  # the caller must always get an exit
        log.exception("handed-off command crashed: %s", argv[:2])
        handed.emit("err", s="Error: the command crashed inside Studio (see Studio's log).\n")
    finally:
        finished.set()
        # The slot is held until the command itself ends, not just until the caller leaves.
        with state.lock:
            state.runs.pop(handed.id, None)
        with contextlib.suppress(Exception):
            handed.emit("exit", code=code)


def start_handoff_run(
    state: StudioHostState,
    *,
    jobs: Any,
    argv: list[str],
    project: str,
    actor: HostPerson | HostAgent,
    hooks: StudioHandoffHooks,
) -> HandoffRun | None:
    """Reserve a handoff run slot and start its worker thread, or None at capacity."""
    with state.lock:
        if len(state.runs) >= MAX_CONCURRENT_RUNS:
            return None
        handed = HandoffRun(id=uuid.uuid4().hex)
        state.runs[handed.id] = handed
    threading.Thread(
        target=_run_handoff_worker,
        args=(state, handed, jobs, argv, project, actor, hooks),
        name=f"handoff-{handed.id[:8]}",
        daemon=True,
    ).start()
    return handed


def cancel_handoff_run(state: StudioHostState, run_id: str) -> bool:
    """Mark an active handoff run as cancelled; return False when ``run_id`` is unknown."""
    with state.lock:
        handed = state.runs.get(run_id)
    if handed is None:
        return False
    handed.cancel.set()
    return True
