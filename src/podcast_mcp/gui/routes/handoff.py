"""Run CLI commands for other processes while this Studio serves their project (#1733).

The CLI hands a project command to the Studio that serves the project (``cli/handoff.py``),
so Studio is the one writer and the change shows on screen as it happens. Three routes:
``GET /api/handoff/ping`` (does this run serve the project), ``POST /api/handoff/run``
(run a command, streamed back as one JSON object per line) and ``POST /api/handoff/cancel``.

Every route needs the per-run token that Studio wrote to ``artifacts/studio-host.json``
(mode 0600), so only a process that can read the project's folder can run commands, on top of
the loopback and Host checks every host route has. While Studio is busy with its own job for
the project, a handed-off command waits for it and says so, instead of failing with a busy
lock.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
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
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from podcast_mcp import __version__, settings
from podcast_mcp.cli.handoff import execute_command, plan_handoff
from podcast_mcp.gui.response_schemas_media import HandoffCancelResponse, HandoffPingResponse
from podcast_mcp.gui.routes.deps import peer_host
from podcast_mcp.models.actor import CLI_CLIENT_ID, HostAgent, HostPerson, cli_actor_from_wire
from podcast_mcp.project.io import resolve_project_path
from podcast_mcp.services.app import (
    HANDOFF_PROTOCOL,
    HANDOFF_TOKEN_HEADER,
    ParticipantRegistration,
    StudioHost,
    WorkspaceGeneration,
    WorkspaceQuiescingError,
    announce_studio_host,
    current_workspace_generation,
    env_differences,
    get_quiescence_coordinator,
    is_workspace_admitting,
    is_workspace_warmup_suspended,
    new_instance_id,
    new_token,
    normalize_workspace_path,
    read_studio_host,
    studio_host_path,
    withdraw_studio_host,
)
from podcast_mcp.services.document import queue_room_tone_pools
from podcast_mcp.services.jobs import LIVE_JOB_STATUSES
from podcast_mcp.services.session_sync import is_loopback_host
from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.process import pid_is_alive
from podcast_mcp.util.proxy_paths import is_relayed_request

log = logging.getLogger(__name__)
router = APIRouter(tags=["handoff"])

MAX_CONCURRENT_RUNS = 8
HEARTBEAT_SEC = 5.0
#: A handed-off command that has run this long is probably waiting for Studio's own job.
BUSY_NOTICE_AFTER_SEC = 2.0
BUSY_NOTICE_EVERY_SEC = 30.0
#: How often a serving Studio checks that its announcement is still there (#2534).
ANNOUNCE_CHECK_SEC = 2.0
_PINGABLE_ADDRESSES = ("127.0.0.1", "::1")


@dataclass
class _Run:
    id: str
    cancel: threading.Event = field(default_factory=threading.Event)
    events: queue.Queue[dict[str, Any]] = field(default_factory=queue.Queue)

    def emit(self, kind: str, **fields: Any) -> None:
        self.events.put({"t": kind, **fields})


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
    """This Studio run's identity, and the handed-off commands it is running."""

    def __init__(self, bind_host: str) -> None:
        self.instance = new_instance_id()
        self.token = new_token()
        self.bind_host = bind_host
        self.port: int | None = None
        #: The address the socket is bound to, which tells a name or a wildcard from a literal.
        self.listen_host: str | None = None
        self.announced: Path | None = None
        self.runs: dict[str, _Run] = {}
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
        """The address local processes reach this Studio at: loopback for a bind a client may
        ping (a wildcard bind answers there too, on its own family's loopback), else the bound
        address itself, or None when it is not known.

        An IPv6 wildcard (``::``) announces ``::1``: an IPv6-only socket (Windows) never answers
        on ``127.0.0.1``, and a dual-stack one sees an IPv4 caller as ``::ffff:127.0.0.1``, a
        peer the handoff routes do not count as this computer (#2534)."""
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


def _state(app: Any) -> StudioHostState:
    return cast(StudioHostState, app.state.studio_host)


def _workspace_of_served(project_path: Path | str) -> Path | None:
    try:
        return normalize_workspace_path(resolve_project_path(project_path).parent)
    except (OSError, ValueError):
        return None


def set_served_project(app: Any, project_path: Path | None) -> None:
    """Point this Studio at ``project_path`` (None: none), keeping the announcement true."""
    app.state.served_project = project_path
    app.state.jobs.set_served_project(project_path)
    ws = _workspace_of_served(project_path) if project_path is not None else None
    _state(app).bind_announcement_participant(ws)
    _announce(app)
    if project_path is not None and (
        ws is None or (is_workspace_admitting(ws) and not is_workspace_warmup_suspended(ws))
    ):
        # A project at a new path has no room-tone pool under its key: record it now, ahead of
        # the idle warms the UI starts once it has loaded the project.
        queue_room_tone_pools(project_path)


def finalize_served_project(app: Any) -> None:
    """Announce and schedule warmups once the served project's workspace is authoritative."""
    served = getattr(app.state, "served_project", None)
    if served is None:
        return
    ws = _workspace_of_served(served)
    if ws is not None and (not is_workspace_admitting(ws) or is_workspace_warmup_suspended(ws)):
        return
    _state(app).bind_announcement_participant(ws)
    _announce(app)
    queue_room_tone_pools(served)


def _announce(app: Any) -> None:
    """Announce the served project to local CLIs, and withdraw the one it replaces."""
    state = _state(app)
    served = app.state.served_project
    ws = _workspace_of_served(served) if served is not None else None
    generation: int | None = None
    if ws is not None:
        generation = state._begin_announcement(ws)
        if generation is None:
            return
        state.bind_announcement_participant(ws)
    try:
        with state.announce_lock:
            _announce_locked(app, state, workspace=ws, generation=generation)
    finally:
        if ws is not None:
            state._end_announcement(ws)


def _announce_locked(
    app: Any,
    state: StudioHostState,
    *,
    workspace: Path | None = None,
    generation: int | None = None,
) -> None:
    served = app.state.served_project
    previous, state.announced = state.announced, None
    if previous is not None and previous != served:
        prev_ws = _workspace_of_served(previous)
        if prev_ws is None or is_workspace_admitting(prev_ws):
            _withdraw(previous, state)
    address = state.address
    if served is None or state.port is None or address is None:
        return
    target_ws = workspace if workspace is not None else _workspace_of_served(served)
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
        announce_studio_host(
            served,
            StudioHost(
                instance=state.instance,
                pid=os.getpid(),
                host=address,
                port=state.port,
                token=state.token,
                version=__version__,
                hostname="" if address in _PINGABLE_ADDRESSES else socket.gethostname(),
            ),
        )
    except OSError:
        log.warning("Could not announce Studio for %s; the CLI will write directly", served)
        return
    state.announced = Path(served)


def _withdraw(project_path: Path, state: StudioHostState) -> None:
    try:
        withdraw_studio_host(project_path, state.instance)
    except OSError:
        log.warning("Could not withdraw the Studio announcement for %s", project_path)


def keep_announced(app: Any) -> None:
    """Announce again when the file no longer points at a live Studio (#2534).

    Two Studios on one project share one announcement, and the last to announce wins. When
    that one withdraws (it closed, or switched project) or its process ended without
    withdrawing, the other would be left with no pointer and the CLI would write directly,
    racing it. A Studio that still serves the project therefore writes the file again when it
    is gone, or names a process on this computer that has ended. It is retried on every check,
    so a write that failed once (a full disk, a file held open) is not given up on. A project
    whose file is gone (deleted or moved by something else) gets no new announcement.

    A Studio never takes turns with another: a live Studio withdraws only its own file, so a
    live one named there still serves the project. A file it cannot read is left alone (a
    folder that cannot keep it private, for one). A Studio it replaced as ended that writes
    the file again is alive elsewhere, on another computer or in another container whose
    processes this one cannot see, so its file is left alone from then on.
    """
    state = _state(app)
    served = app.state.served_project
    if served is None or state.port is None:
        return
    ws = _workspace_of_served(served)
    generation: int | None = None
    if ws is not None:
        generation = state._begin_announcement(ws)
        if generation is None:
            return
        state.bind_announcement_participant(ws)
    try:
        with state.announce_lock:
            served = app.state.served_project
            if served is None or state.port is None:
                return
            current = read_studio_host(served)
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
            _announce_locked(app, state, workspace=ws, generation=generation)
            # Only once its file is replaced: a failed write leaves it named there, to retry.
            if current is not None and state.announced is not None:
                state.replaced.add(current.instance)
    finally:
        if ws is not None:
            state._end_announcement(ws)


@contextlib.asynccontextmanager
async def keeping_announced(app: Any) -> AsyncIterator[None]:
    """Run ``keep_announced`` every ``ANNOUNCE_CHECK_SEC`` while the server runs."""

    async def check() -> None:
        while True:
            await asyncio.sleep(ANNOUNCE_CHECK_SEC)
            try:
                await asyncio.to_thread(keep_announced, app)
            except Exception:
                log.warning("Could not check the Studio announcement", exc_info=True)

    task = asyncio.create_task(check(), name="studio-announcement")
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def listening(app: Any, *, port: int, host: str | None = None) -> None:
    """The server is bound: from here local CLIs can reach it."""
    state = _state(app)
    state.port = port
    state.listen_host = host
    _announce(app)


def stopped(app: Any) -> None:
    """The server is going down: withdraw the announcement."""
    state = _state(app)
    state.bind_announcement_participant(None)
    with state.announce_lock:
        announced, state.announced = state.announced, None
        state.port = None
        if announced is not None:
            _withdraw(announced, state)
    for run in list(state.runs.values()):
        run.cancel.set()


def _refuse(status: int, code: str, detail: str) -> JSONResponse:
    return JSONResponse({"code": code, "detail": detail}, status_code=status)


def _unauthorized(request: Request) -> JSONResponse | None:
    state = _state(request.app)
    if is_relayed_request(request.headers):
        return _refuse(403, "relayed", "Handed-off commands are not accepted through a relay.")
    peer = peer_host(request)
    if peer is not None and not is_loopback_host(peer):
        return _refuse(
            403, "not_local", "Handed-off commands are accepted from this computer only."
        )
    provided = request.headers.get(HANDOFF_TOKEN_HEADER, "")
    if not secrets.compare_digest(provided.encode(), state.token.encode()):
        return _refuse(401, "bad_token", "The Studio announcement is out of date.")
    return None


@dataclass(frozen=True)
class _ProjectMatch:
    served: Path
    hardlink_alias: bool


def _match_project(served: Path | None, project: Path | str) -> _ProjectMatch | None:
    if served is None:
        return None
    try:
        requested = resolve_project_path(project)
        served_path = resolve_project_path(served)
        requested_stat = requested.stat()
        if not os.path.samestat(requested_stat, served_path.stat()):
            return None
        return _ProjectMatch(served_path, requested != served_path and requested_stat.st_nlink > 1)
    except (OSError, ValueError):
        return None


def _alias_refusal(match: _ProjectMatch) -> JSONResponse | None:
    if match.hardlink_alias:
        return _refuse(
            409,
            "project_alias",
            f"Use Studio's served project filename, {match.served}, instead of another hardlink "
            "name. Nothing was run.",
        )
    return None


@router.get("/api/handoff/ping", response_model=HandoffPingResponse)
def ping(request: Request, project: str) -> dict[str, Any] | JSONResponse:
    denied = _unauthorized(request)
    if denied is not None:
        return denied
    return {
        "instance": _state(request.app).instance,
        "protocol": HANDOFF_PROTOCOL,
        "serves": _match_project(request.app.state.served_project, project) is not None,
        "mcp": getattr(request.app.state, "host_mcp_session_manager", None) is not None,
        "version": __version__,
    }


class RunBody(BaseModel):
    protocol: int
    argv: list[str] = Field(max_length=256)
    project: str
    cwd: str
    actor: str
    env: dict[str, str] = Field(default_factory=dict)
    client: dict[str, Any] = Field(default_factory=dict)


@router.post("/api/handoff/run", response_model=None)
async def run(request: Request, body: RunBody) -> StreamingResponse | JSONResponse:
    denied = _unauthorized(request)
    if denied is not None:
        return denied
    matched = _match_project(request.app.state.served_project, body.project)
    if matched is None:
        return _refuse(409, "not_served", "This Studio is not serving that project.")
    denied = _alias_refusal(matched)
    if denied is not None:
        return denied
    from podcast_mcp.cli.main import app as cli_app

    plan = plan_handoff(_click_root(cli_app), body.argv, Path(body.cwd))
    if plan is None or plan.argv != body.argv:
        return _refuse(409, "not_eligible", "That command does not run in Studio.")
    matched = _match_project(matched.served, plan.project)
    if matched is None:
        return _refuse(409, "not_eligible", "That command does not run in Studio.")
    denied = _alias_refusal(matched)
    if denied is not None:
        return denied
    if body.protocol != HANDOFF_PROTOCOL:
        return _refuse(
            409,
            "protocol",
            f"Studio {__version__} and this podcast command speak different handoff versions.",
        )
    try:
        actor = cli_actor_from_wire(body.actor, client_id=CLI_CLIENT_ID)
    except CodedValueError:
        return _refuse(
            409, "actor_unknown", "Studio did not recognise who is running this command."
        )
    differing = env_differences(body.env, settings.environ())
    if differing:
        return _refuse(
            409,
            "env_differs",
            f"Your {', '.join(differing)} setting differs from the one Studio runs with.",
        )
    state = _state(request.app)
    with state.lock:
        if len(state.runs) >= MAX_CONCURRENT_RUNS:
            return _refuse(
                429, "too_many", "Studio is already running several handed-off commands."
            )
        handed = _Run(id=uuid.uuid4().hex)
        state.runs[handed.id] = handed
    threading.Thread(
        target=_work,
        args=(request.app, handed, plan.argv, str(plan.project), actor),
        name=f"handoff-{handed.id[:8]}",
        daemon=True,
    ).start()
    return StreamingResponse(_stream(state, handed), media_type="application/x-ndjson")


@functools.cache
def _click_root(typer_app: Any) -> Any:
    import typer.main

    return typer.main.get_command(typer_app)


async def _stream(state: StudioHostState, handed: _Run) -> Any:
    import json

    try:
        yield json.dumps({"t": "start", "run": handed.id}) + "\n"
        while True:
            try:
                event = await asyncio.to_thread(handed.events.get, True, HEARTBEAT_SEC)
            except queue.Empty:
                yield json.dumps({"t": "hb"}) + "\n"
                continue
            yield json.dumps(event) + "\n"
            if event["t"] == "exit":
                return
    finally:
        # The caller went away (or the command ended): a command still running stops.
        handed.cancel.set()


@router.post("/api/handoff/cancel", response_model=HandoffCancelResponse)
def cancel(request: Request, run: str) -> dict[str, bool] | JSONResponse:
    denied = _unauthorized(request)
    if denied is not None:
        return denied
    state = _state(request.app)
    with state.lock:
        handed = state.runs.get(run)
    if handed is None:
        return _refuse(404, "unknown_run", "That command is not running.")
    handed.cancel.set()
    return {"ok": True}


def _busy_notice(app: Any, project: str) -> str | None:
    """What Studio itself is doing with the project right now, or None.

    Jobs that handed-off commands run for other processes are not Studio's own work, so
    they never hold another command back (an edit made during a pipeline run still lands).
    An automatic copy holds nothing back either.
    """
    status = app.state.jobs.status(project)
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
    app: Any, handed: _Run, project: str, finished: threading.Event
) -> None:
    """While the command runs, tell the caller what Studio is busy with (a command waiting on
    Studio's own job otherwise looks stuck)."""
    wait = BUSY_NOTICE_AFTER_SEC
    while not finished.wait(wait):
        notice = _busy_notice(app, project)
        if notice is not None:
            handed.emit("err", s=notice + "\n")
        wait = BUSY_NOTICE_EVERY_SEC


def _work(
    app: Any, handed: _Run, argv: list[str], project: str, actor: HostPerson | HostAgent
) -> None:
    code = 1
    finished = threading.Event()
    threading.Thread(
        target=_say_when_studio_is_busy,
        args=(app, handed, project, finished),
        name=f"handoff-notice-{handed.id[:8]}",
        daemon=True,
    ).start()
    try:
        code = contextvars.Context().run(
            execute_command,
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
        with _state(app).lock:
            _state(app).runs.pop(handed.id, None)
        with contextlib.suppress(Exception):
            handed.emit("exit", code=code)
