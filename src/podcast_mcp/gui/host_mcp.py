"""Host Streamable HTTP MCP on the local GUI (official SDK, not guest JSON-RPC).

Public URL is ``POST http://127.0.0.1:8765/mcp``. Guest share MCP stays on
``/mcp/{token}`` and ``/mcp/{token}/mcp`` — those routes are registered first.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs

import anyio
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from mcp.server import MCPServer
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, TextContent
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from podcast_mcp.gui.host_mcp_cancel import (
    MAX_INSPECT_BODY_BYTES,
    HostMcpCancelRegistry,
    InFlightHostCall,
    ParsedMcpPost,
    extract_client_scope,
    header_value,
    is_legacy_protocol_version,
    parse_mcp_post_body,
)
from podcast_mcp.mcp.server import mcp
from podcast_mcp.services.jobs import JobSlotBusyError, bind_job_manager
from podcast_mcp.util.mcp_call_tool import CallNext, wrap_call_tool
from podcast_mcp.util.mcp_profiles import (
    DEFAULT_MCP_PROFILE,
    default_profile_from_env,
    host_profile_tools,
    normalize_mcp_profile,
)
from podcast_mcp.util.tool_refusal import ToolRefusal, refusal_tool_result

HOST_MCP_PATH = "/mcp"
_REQUEST_CANCELLED_CODE = -32800

NO_OPEN_PROJECT = "No episode is open in ShareCut Studio. Open a project in the DAW, then retry."

_request_app: ContextVar[FastAPI | None] = ContextVar("host_mcp_app", default=None)
_request_profile: ContextVar[str | None] = ContextVar("host_mcp_profile", default=None)
_request_cancel_handle: ContextVar[InFlightHostCall | None] = ContextVar(
    "host_mcp_cancel_handle", default=None
)
_call_tool_wrapped = False


def _tool_accepts_project_path(name: str, target_mcp: MCPServer | None = None) -> bool:
    server = mcp if target_mcp is None else target_mcp
    tool = server._tool_manager.get_tool(name)
    if tool is None:
        return False
    parameters = tool.parameters or {}
    properties = parameters.get("properties") or {}
    return "project_path" in properties


def _no_open_project_result() -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=NO_OPEN_PROJECT)],
        is_error=True,
    )


def _wrap_list_tools(server: Any) -> None:
    if not hasattr(server, "list_tools"):
        return
    original_list_tools: Callable[[], Awaitable[list[Any]]] = server.list_tools

    async def list_tools() -> list[Any]:
        tools = await original_list_tools()
        allowed = host_profile_tools(_request_profile.get())
        if allowed is None:
            return tools
        return [tool for tool in tools if tool.name in allowed]

    server.list_tools = list_tools


async def _call_with_cancel(
    handle: InFlightHostCall | None,
    run: Callable[[], Awaitable[Any]],
    registry: HostMcpCancelRegistry | None = None,
) -> Any:
    if handle is None:
        return await run()
    if handle.cancelled.is_set():
        if registry is not None:
            registry.unregister(handle)
        raise MCPError(code=_REQUEST_CANCELLED_CODE, message=handle.cancel_message())
    scope = anyio.CancelScope()
    if not handle.attach_scope(scope):
        if registry is not None:
            registry.unregister(handle)
        raise MCPError(code=_REQUEST_CANCELLED_CODE, message=handle.cancel_message())
    result: Any = None
    try:
        with scope:
            result = await run()
    except BaseException as exc:
        if handle.cancelled.is_set() and not isinstance(exc, KeyboardInterrupt | SystemExit):
            raise MCPError(code=_REQUEST_CANCELLED_CODE, message=handle.cancel_message()) from None
        raise
    finally:
        handle.detach_scope(scope)
        if registry is not None:
            registry.unregister(handle)
    if scope.cancelled_caught or handle.cancelled.is_set():
        raise MCPError(code=_REQUEST_CANCELLED_CODE, message=handle.cancel_message())
    return result


def install_host_project_injection(target_mcp: MCPServer | None = None) -> None:
    """Bind the GUI's open episode and active MCP profile into host MCP tools (idempotent)."""
    global _call_tool_wrapped
    server = mcp if target_mcp is None else target_mcp
    if target_mcp is None and _call_tool_wrapped:
        return

    async def inject_project(
        name: str, arguments: dict[str, Any], context: Any, call_next: CallNext
    ) -> Any:
        arguments = dict(arguments or {})
        profile = _request_profile.get()
        allowed = host_profile_tools(profile)
        if allowed is not None and name not in allowed:
            return refusal_tool_result(
                ToolRefusal(
                    f"Tool {name!r} is not available in MCP profile {profile!r}.",
                    "mcp_profile_tool_denied",
                )
            )
        cancel_handle = _request_cancel_handle.get()
        app = _request_app.get()
        registry: HostMcpCancelRegistry | None = (
            getattr(app.state, "host_mcp_cancel_registry", None) if app is not None else None
        )

        async def run_bound() -> Any:
            if app is not None:
                served = getattr(app.state, "served_project", None)
                if served is None:
                    return _no_open_project_result()
                if _tool_accepts_project_path(name, server):
                    arguments["project_path"] = str(served)
                try:
                    with app.state.jobs.host_tool_call():
                        if (
                            name == "pipeline_run"
                            and app.state.setup_runs_enabled
                            and app.state.setup_runs.waiting(served)
                        ):
                            return refusal_tool_result(
                                ToolRefusal("Waiting for setup", "pipeline_setup_waiting")
                            )
                        return await call_next(arguments)
                except JobSlotBusyError as exc:
                    return refusal_tool_result(ToolRefusal(str(exc), exc.code))
            return await call_next(arguments)

        return await _call_with_cancel(cancel_handle, run_bound, registry)

    wrap_call_tool(server, inject_project)
    _wrap_list_tools(server)
    if target_mcp is None:
        _call_tool_wrapped = True


def streamable_host_http_app(
    *,
    host: str = "127.0.0.1",
    target_mcp: MCPServer | None = None,
) -> ASGIApp:
    """Build the stateless SDK Streamable HTTP app (creates ``session_manager``)."""
    server = mcp if target_mcp is None else target_mcp
    return server.streamable_http_app(
        streamable_http_path=HOST_MCP_PATH,
        host=host,
        stateless_http=True,
    )


class HostMcpActivity:
    """When a request last got a 2xx answer from the host ``/mcp`` route, for this app only.

    Holds exactly one value: a ``(monotonic, wall)`` pair of floats. Nothing from the
    request (body, headers, client address, method) is kept, and it lives in memory only,
    so it resets when Studio restarts. The pair is replaced in one assignment and read in
    one load, which is atomic under the GIL: the ASGI wrapper writes on the event loop
    while the route handler reads on a worker thread, and a reader can never see one
    request's monotonic value paired with another's wall time. No lock is needed.
    """

    def __init__(self) -> None:
        self._stamp: tuple[float, float] | None = None

    def touch(self) -> None:
        self._stamp = (time.monotonic(), time.time())

    def snapshot(self) -> tuple[float | None, float | None]:
        """``(age_seconds, wall_epoch)``, both ``None`` before the first counted request."""
        stamp = self._stamp
        if stamp is None:
            return None, None
        return max(0.0, time.monotonic() - stamp[0]), stamp[1]


async def _peek_json_post(
    scope: Scope, receive: Receive | None
) -> tuple[ParsedMcpPost, Receive | None]:
    if receive is None or scope.get("method") != "POST":
        return ParsedMcpPost(), receive
    ctype = (header_value(scope, b"content-type") or "").split(";", 1)[0].strip().lower()
    if ctype != "application/json":
        return ParsedMcpPost(), receive
    buffered: list[dict[str, Any]] = []
    chunks: list[bytes] = []
    total = 0
    exceeded = False
    while True:
        event = await receive()
        buffered.append(dict(event))
        if event.get("type") != "http.request":
            break
        chunk = event.get("body") or b""
        total += len(chunk)
        if total > MAX_INSPECT_BODY_BYTES:
            exceeded = True
            break
        chunks.append(chunk)
        if not event.get("more_body", False):
            break

    async def replay_receive() -> Any:
        if buffered:
            return buffered.pop(0)
        return await receive()

    if exceeded or not buffered or buffered[-1].get("type") != "http.request":
        return ParsedMcpPost(), replay_receive
    return parse_mcp_post_body(b"".join(chunks)), replay_receive


@dataclass(frozen=True, slots=True)
class _CancelContext:
    parsed: ParsedMcpPost
    registry: HostMcpCancelRegistry | None
    project_key: str | None
    profile: str
    client_scope: str | None
    protocol_version: str | None


class _BindRequestApp:
    """ASGI wrapper so Starlette ``Route`` does not treat the binder as ``func(request)``."""

    def __init__(
        self,
        app: FastAPI,
        inner: ASGIApp,
        *,
        default_profile: str = DEFAULT_MCP_PROFILE,
    ) -> None:
        self._app = app
        self._inner = inner
        self._default_profile = default_profile

    def _resolve_profile(self, scope: Scope) -> tuple[str | None, ValueError | None]:
        qs = parse_qs((scope.get("query_string") or b"").decode("latin-1"))
        raw = qs.get("profile", [None])[0]
        if raw is None:
            return self._default_profile, None
        try:
            return normalize_mcp_profile(raw), None
        except ValueError as exc:
            return None, exc

    def _project_scope_key(self) -> str | None:
        served = getattr(self._app.state, "served_project", None)
        return str(served) if served is not None else None

    async def _send_cancel_error(
        self,
        scope: Scope,
        receive: Receive | None,
        counting_send: Send,
        *,
        status_code: int,
        code: str,
        error: str,
    ) -> None:
        resp = JSONResponse({"error": error, "code": code}, status_code=status_code)

        async def empty_receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        await resp(scope, empty_receive if receive is None else receive, counting_send)

    async def _finish_cancel_notification(
        self,
        scope: Scope,
        receive: Receive | None,
        counting_send: Send,
        held_start: Any,
        held_bodies: list[Any],
        ctx: _CancelContext,
    ) -> None:
        if not is_legacy_protocol_version(ctx.protocol_version):
            await self._send_cancel_error(
                scope,
                receive,
                counting_send,
                status_code=400,
                code="mcp_cancel_unsupported_protocol",
                error=(
                    "Modern Streamable HTTP cancels by closing the original POST stream "
                    "rather than posting notifications/cancelled."
                ),
            )
            return
        if ctx.parsed.cancel_request_id is None:
            await self._send_cancel_error(
                scope,
                receive,
                counting_send,
                status_code=400,
                code="mcp_cancel_invalid_request_id",
                error="notifications/cancelled requires params.requestId (string or integer).",
            )
            return
        if ctx.registry is None:
            await self._send_cancel_error(
                scope,
                receive,
                counting_send,
                status_code=404,
                code="mcp_cancel_not_found",
                error="No active host MCP cancellation registry is configured.",
            )
            return
        outcome = ctx.registry.cancel(
            project_key=ctx.project_key,
            profile=ctx.profile,
            client_scope=ctx.client_scope,
            request_id=ctx.parsed.cancel_request_id,
            reason=ctx.parsed.cancel_reason,
        )
        if outcome == "cancelled":
            await counting_send(held_start)
            for msg in held_bodies:
                await counting_send(msg)
            return
        if outcome == "ambiguous":
            await self._send_cancel_error(
                scope,
                receive,
                counting_send,
                status_code=409,
                code="mcp_cancel_ambiguous",
                error=(
                    f"Multiple active host MCP requests share requestId "
                    f"{ctx.parsed.raw_cancel_request_id!r}; pass ?client=<id> or "
                    "X-MCP-Client-Id to isolate concurrent callers."
                ),
            )
            return
        if outcome == "shutdown":
            await self._send_cancel_error(
                scope,
                receive,
                counting_send,
                status_code=503,
                code="mcp_cancel_shutdown",
                error="Host MCP server is shutting down.",
            )
            return
        await self._send_cancel_error(
            scope,
            receive,
            counting_send,
            status_code=404,
            code="mcp_cancel_not_found",
            error=(
                f"No active host MCP request matches requestId "
                f"{ctx.parsed.raw_cancel_request_id!r}."
            ),
        )

    def _wrap_cancel_send(
        self,
        scope: Scope,
        replay_receive: Receive | None,
        counting_send: Send,
        ctx: _CancelContext,
    ) -> Send:
        intercepting: bool | None = None
        held_start: Any = None
        held_bodies: list[Any] = []

        async def cancel_send(message: Any) -> None:
            nonlocal intercepting, held_start
            if message["type"] == "http.response.start":
                if message["status"] == 202:
                    intercepting = True
                    held_start = message
                    return
                intercepting = False
                await counting_send(message)
                return
            if intercepting:
                held_bodies.append(message)
                if not message.get("more_body", False):
                    await self._finish_cancel_notification(
                        scope,
                        replay_receive,
                        counting_send,
                        held_start,
                        held_bodies,
                        ctx,
                    )
                return
            await counting_send(message)

        return cancel_send

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        profile, err = self._resolve_profile(scope)
        if err is not None:
            resp = JSONResponse(
                {"error": str(err), "code": "mcp_profile_unknown"},
                status_code=400,
            )
            await resp(scope, receive, send)
            return
        assert profile is not None

        client_scope, client_err_code, client_err_msg = extract_client_scope(scope)
        if client_err_code is not None:
            resp = JSONResponse(
                {"error": client_err_msg, "code": client_err_code},
                status_code=400,
            )
            await resp(scope, receive, send)
            return

        parsed, replay_receive = await _peek_json_post(scope, receive)
        protocol_version = header_value(scope, b"mcp-protocol-version")
        project_key = self._project_scope_key()
        registry: HostMcpCancelRegistry | None = getattr(
            self._app.state, "host_mcp_cancel_registry", None
        )

        handle: InFlightHostCall | None = None
        if (
            parsed.is_trackable_request
            and parsed.request_id is not None
            and registry is not None
            and is_legacy_protocol_version(protocol_version)
        ):
            handle, reg_err = registry.register(
                project_key=project_key,
                profile=profile,
                client_scope=client_scope,
                request_id=parsed.request_id,
                loop=asyncio.get_running_loop(),
            )
            if reg_err is not None:
                status = 503 if reg_err == "mcp_cancel_shutdown" else 429
                resp = JSONResponse(
                    {
                        "error": "Host MCP cancellation correlation registry capacity reached.",
                        "code": reg_err,
                    },
                    status_code=status,
                )
                await resp(scope, replay_receive or receive, send)
                return

        token = _request_app.set(self._app)
        profile_token = _request_profile.set(profile)
        cancel_token = _request_cancel_handle.set(handle)
        activity: HostMcpActivity | None = getattr(self._app.state, "host_mcp_activity", None)
        counted = False

        async def counting_send(message: Any) -> None:
            nonlocal counted
            if message["type"] == "http.response.start" and 200 <= message["status"] < 300:
                counted = True
                if activity is not None:
                    activity.touch()  # a long streamed call refreshes at its start and its end
            await send(message)

        inner_send: Send = counting_send
        if parsed.is_cancel_notification:
            inner_send = self._wrap_cancel_send(
                scope,
                replay_receive,
                counting_send,
                _CancelContext(
                    parsed=parsed,
                    registry=registry,
                    project_key=project_key,
                    profile=profile,
                    client_scope=client_scope,
                    protocol_version=protocol_version,
                ),
            )

        effective_receive: Receive = receive if replay_receive is None else replay_receive

        try:
            with bind_job_manager(getattr(self._app.state, "jobs", None)):
                await self._inner(scope, effective_receive, inner_send)
        finally:
            if handle is not None and registry is not None:
                registry.unregister(handle)
            _request_cancel_handle.reset(cancel_token)
            _request_profile.reset(profile_token)
            _request_app.reset(token)
            if counted and activity is not None:
                activity.touch()


def mount_host_mcp(
    app: FastAPI,
    *,
    host: str = "127.0.0.1",
    enabled: bool = True,
    cancel_registry: HostMcpCancelRegistry | None = None,
) -> None:
    """Register exact ``/mcp`` last so guest ``/mcp/{token}`` routes stay first.

    The stateless host transport supports request-scoped POST only. Keeping the
    route POST-only makes GET and HEAD fail promptly with ``405 Allow: POST``
    instead of opening the SDK's standalone SSE stream. Off-loopback binds skip
    this mount so LAN peers cannot forge ``Host: 127.0.0.1``.
    """
    install_host_project_injection()
    if not enabled:
        app.state.host_mcp_session_manager = None
        app.state.host_mcp_activity = None
        app.state.host_mcp_cancel_registry = None
        return

    default_profile = default_profile_from_env()
    http_app = streamable_host_http_app(host=host)
    app.state.host_mcp_session_manager = mcp.session_manager
    app.state.host_mcp_activity = HostMcpActivity()
    app.state.host_mcp_cancel_registry = (
        cancel_registry if cancel_registry is not None else HostMcpCancelRegistry()
    )
    app.router.routes.append(
        Route(
            HOST_MCP_PATH,
            endpoint=_BindRequestApp(app, http_app, default_profile=default_profile),
            methods=["POST"],
        )
    )


@asynccontextmanager
async def host_mcp_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Run the SDK session manager captured on this app (not the process global)."""
    manager = getattr(app.state, "host_mcp_session_manager", None)
    registry: HostMcpCancelRegistry | None = getattr(app.state, "host_mcp_cancel_registry", None)
    try:
        if manager is None:
            yield
            return
        async with manager.run():
            yield
    finally:
        if registry is not None:
            registry.shutdown()
