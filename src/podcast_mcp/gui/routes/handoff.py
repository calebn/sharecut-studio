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
import functools
import ipaddress
import json
import queue
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from podcast_mcp import __version__, settings
from podcast_mcp.cli.handoff import execute_command, plan_handoff
from podcast_mcp.gui.response_schemas_media import (
    HandoffCancelResponse,
    HandoffPageTokenResponse,
    HandoffPingResponse,
    HandoffRecordInviteKeysResponse,
)
from podcast_mcp.gui.routes.deps import peer_host
from podcast_mcp.models.actor import CLI_CLIENT_ID, cli_actor_from_wire
from podcast_mcp.services.app import (
    HANDOFF_PROTOCOL,
    HANDOFF_TOKEN_HEADER,
    HandoffRun,
    ProjectMatch,
    StudioAnnouncementParticipant,
    StudioHandoffHooks,
    StudioHostState,
    announce_studio_host,
    busy_notice,
    cancel_handoff_run,
    check_handoff_token,
    env_differences,
    match_served_project,
    read_studio_host,
    start_handoff_run,
    withdraw_studio_host,
)
from podcast_mcp.services.app import finalize_served_project as _finalize_served_project
from podcast_mcp.services.app import keep_announced as _keep_announced
from podcast_mcp.services.app import keeping_announced as _keeping_announced
from podcast_mcp.services.app import listening as _listening
from podcast_mcp.services.app import set_served_project as _set_served_project
from podcast_mcp.services.app import stopped as _stopped
from podcast_mcp.services.collaboration import (
    get_host_invite_key_broker,
    workspace_broker_key,
)
from podcast_mcp.services.document import queue_room_tone_pools
from podcast_mcp.services.session_sync import is_bind_loopback, is_loopback_host
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.proxy_paths import is_relayed_request

router = APIRouter(tags=["handoff"])

HEARTBEAT_SEC = 5.0
#: A handed-off command that has run this long is probably waiting for Studio's own job.
BUSY_NOTICE_AFTER_SEC = 2.0
BUSY_NOTICE_EVERY_SEC = 30.0
#: How often a serving Studio checks that its announcement is still there (#2534).
ANNOUNCE_CHECK_SEC = 2.0

_Run = HandoffRun


def _hooks() -> StudioHandoffHooks:
    return StudioHandoffHooks(
        announce_studio_host=announce_studio_host,
        withdraw_studio_host=withdraw_studio_host,
        read_studio_host=read_studio_host,
        queue_room_tone_pools=queue_room_tone_pools,
        execute_command=execute_command,
        busy_notice_after_sec=BUSY_NOTICE_AFTER_SEC,
        busy_notice_every_sec=BUSY_NOTICE_EVERY_SEC,
    )


def _state(app: Any) -> StudioHostState:
    return cast(StudioHostState, app.state.studio_host)


def set_served_project(app: Any, project_path: Path | None) -> None:
    """Point this Studio at ``project_path`` (None: none), keeping the announcement true."""
    _set_served_project(app.state, project_path, hooks=_hooks())


def finalize_served_project(app: Any) -> None:
    """Announce and schedule warmups once the served project's workspace is authoritative."""
    _finalize_served_project(app.state, hooks=_hooks())


def keep_announced(app: Any) -> None:
    """Announce again when the file no longer points at a live Studio (#2534)."""
    _keep_announced(app.state, hooks=_hooks())


@contextlib.asynccontextmanager
async def keeping_announced(app: Any) -> AsyncIterator[None]:
    """Run ``keep_announced`` every ``ANNOUNCE_CHECK_SEC`` while the server runs."""
    async with _keeping_announced(
        lambda: keep_announced(app),
        interval_sec=ANNOUNCE_CHECK_SEC,
    ):
        yield


def listening(app: Any, *, port: int, host: str | None = None) -> None:
    """The server is bound: from here local CLIs can reach it."""
    _listening(app.state, port=port, host=host, hooks=_hooks())


def stopped(app: Any) -> None:
    """The server is going down: withdraw the announcement."""
    _stopped(app.state, hooks=_hooks())


def _busy_notice(app: Any, project: str) -> str | None:
    return busy_notice(app.state.jobs, project)


def _refuse(status: int, code: str, detail: str) -> JSONResponse:
    return JSONResponse({"code": code, "detail": detail}, status_code=status)


def _is_local_handoff_peer(request: Request, peer: str | None) -> bool:
    if peer is None or is_loopback_host(peer):
        return True
    listen_host = _state(request.app).listen_host
    if not listen_host or peer != listen_host:
        return False
    try:
        return not ipaddress.ip_address(listen_host).is_unspecified
    except ValueError:
        return False


def _unauthorized(request: Request) -> JSONResponse | None:
    state = _state(request.app)
    if is_relayed_request(request.headers):
        return _refuse(403, "relayed", "Handed-off commands are not accepted through a relay.")
    peer = peer_host(request)
    if not _is_local_handoff_peer(request, peer):
        return _refuse(
            403, "not_local", "Handed-off commands are accepted from this computer only."
        )
    if not check_handoff_token(state, request.headers.get(HANDOFF_TOKEN_HEADER, "")):
        return _refuse(401, "bad_token", "The Studio announcement is out of date.")
    return None


def _alias_refusal(match: ProjectMatch) -> JSONResponse | None:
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
        "serves": match_served_project(request.app.state.served_project, project) is not None,
        "mcp": getattr(request.app.state, "host_mcp_session_manager", None) is not None,
        "version": __version__,
    }


@router.get("/api/handoff/page-token", response_model=HandoffPageTokenResponse)
def page_token(request: Request, response: Response, project: str) -> dict[str, Any] | JSONResponse:
    """This run's session token, so a second launch can print a link that opens.

    Stricter than the other handoff routes: a loopback peer only. The token is never written
    to disk, and a Studio bound to loopback alone has none.
    """
    denied = _unauthorized(request)
    if denied is not None:
        return denied
    peer = peer_host(request)
    if peer is None or not is_loopback_host(peer):
        return _refuse(403, "not_local", "The session token is given to this computer only.")
    if match_served_project(request.app.state.served_project, project) is None:
        return _refuse(409, "not_served", "This Studio is not serving that project.")
    state = _state(request.app)
    token = None if is_bind_loopback(state.bind_host) else settings.text("PODCAST_SESSION_TOKEN")
    response.headers["Cache-Control"] = "no-store"
    return {"instance": state.instance, "session_token": token or None}


class RunBody(BaseModel):
    protocol: int
    argv: list[str] = Field(max_length=256)
    project: str
    cwd: str
    actor: str
    env: dict[str, str] = Field(default_factory=dict)
    client: dict[str, Any] = Field(default_factory=dict)


def _validate_run_request(body: RunBody, served_project: Path | None) -> Path | JSONResponse:
    matched = match_served_project(served_project, body.project)
    if matched is None:
        return _refuse(409, "not_served", "This Studio is not serving that project.")
    denied = _alias_refusal(matched)
    if denied is not None:
        return denied
    from podcast_mcp.cli.main import app as cli_app

    plan = plan_handoff(_click_root(cli_app), body.argv, Path(body.cwd))
    if plan is None or plan.argv != body.argv:
        return _refuse(409, "not_eligible", "That command does not run in Studio.")
    matched = match_served_project(matched.served, plan.project)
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
    differing = env_differences(body.env, settings.environ())
    if differing:
        return _refuse(
            409,
            "env_differs",
            f"Your {', '.join(differing)} setting differs from the one Studio runs with.",
        )
    return plan.project


@router.post("/api/handoff/run", response_model=None)
async def run(request: Request, body: RunBody) -> StreamingResponse | JSONResponse:
    denied = _unauthorized(request)
    if denied is not None:
        return denied
    validated = _validate_run_request(body, request.app.state.served_project)
    if isinstance(validated, JSONResponse):
        return validated
    try:
        actor = cli_actor_from_wire(body.actor, client_id=CLI_CLIENT_ID)
    except CodedValueError:
        return _refuse(
            409, "actor_unknown", "Studio did not recognise who is running this command."
        )
    handed = start_handoff_run(
        _state(request.app),
        jobs=request.app.state.jobs,
        argv=body.argv,
        project=str(validated),
        actor=actor,
        hooks=_hooks(),
    )
    if handed is None:
        return _refuse(429, "too_many", "Studio is already running several handed-off commands.")
    return StreamingResponse(_stream(handed), media_type="application/x-ndjson")


@functools.cache
def _click_root(typer_app: Any) -> Any:
    import typer.main

    return typer.main.get_command(typer_app)


async def _stream(handed: HandoffRun) -> AsyncIterator[str]:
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
    if not cancel_handoff_run(_state(request.app), run):
        return _refuse(404, "unknown_run", "That command is not running.")
    return {"ok": True}


class RecordInviteKeysBody(BaseModel):
    path: str
    session_id: str
    timeout_sec: float = Field(default=5.0, ge=0.1, le=15.0)


@router.post(
    "/api/handoff/record-invite-keys",
    response_model=HandoffRecordInviteKeysResponse,
    response_model_exclude_none=True,
)
async def record_invite_keys(
    request: Request,
    body: RecordInviteKeysBody,
    response: Response,
) -> dict[str, Any] | JSONResponse:
    """Obtain ephemeral live E2EE invite keys from this Studio's active hosting browser."""
    response.headers["Cache-Control"] = "no-store"
    denied = _unauthorized(request)
    if denied is not None:
        denied.headers["Cache-Control"] = "no-store"
        return denied
    matched = match_served_project(request.app.state.served_project, body.path)
    if matched is None:
        out = _refuse(409, "not_served", "This Studio is not serving that project.")
        out.headers["Cache-Control"] = "no-store"
        return out
    alias = _alias_refusal(matched)
    if alias is not None:
        alias.headers["Cache-Control"] = "no-store"
        return alias
    material = await run_in_threadpool(
        get_host_invite_key_broker().request_keys,
        workspace_broker_key(matched.served),
        body.session_id,
        timeout_sec=body.timeout_sec,
    )
    if material is None:
        return {"ok": False, "code": "host_browser_keys_unavailable"}
    return {
        "ok": True,
        "host_fingerprint": material.host_fingerprint,
        "link_secret": material.link_secret,
    }


__all__ = [
    "ANNOUNCE_CHECK_SEC",
    "BUSY_NOTICE_AFTER_SEC",
    "BUSY_NOTICE_EVERY_SEC",
    "HEARTBEAT_SEC",
    "RecordInviteKeysBody",
    "RunBody",
    "StudioAnnouncementParticipant",
    "StudioHostState",
    "_Run",
    "cancel",
    "finalize_served_project",
    "keep_announced",
    "keeping_announced",
    "listening",
    "ping",
    "record_invite_keys",
    "router",
    "run",
    "set_served_project",
    "stopped",
]
