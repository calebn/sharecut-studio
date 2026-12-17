"""Host Streamable HTTP MCP on the local GUI (official SDK, not guest JSON-RPC).

Public URL is ``POST http://127.0.0.1:8765/mcp``. Guest share MCP stays on
``/mcp/{token}`` and ``/mcp/{token}/mcp`` — those routes are registered first.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any
from urllib.parse import parse_qs

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from podcast_mcp.mcp.server import mcp
from podcast_mcp.services.jobs import JobSlotBusyError
from podcast_mcp.util.mcp_call_tool import CallNext, wrap_call_tool
from podcast_mcp.util.mcp_profiles import (
    DEFAULT_MCP_PROFILE,
    default_profile_from_env,
    host_profile_tools,
    normalize_mcp_profile,
)
from podcast_mcp.util.tool_refusal import ToolRefusal, refusal_tool_result

HOST_MCP_PATH = "/mcp"

NO_OPEN_PROJECT = "No episode is open in ShareCut Studio. Open a project in the DAW, then retry."

_request_app: ContextVar[FastAPI | None] = ContextVar("host_mcp_app", default=None)
_request_profile: ContextVar[str | None] = ContextVar("host_mcp_profile", default=None)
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
        app = _request_app.get()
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

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        profile, err = self._resolve_profile(scope)
        if err is not None:
            resp = JSONResponse(
                {"error": str(err), "code": "mcp_profile_unknown"},
                status_code=400,
            )
            await resp(scope, receive, send)
            return

        token = _request_app.set(self._app)
        profile_token = _request_profile.set(profile)
        activity: HostMcpActivity | None = getattr(self._app.state, "host_mcp_activity", None)
        counted = False

        async def counting_send(message: Any) -> None:
            nonlocal counted
            if message["type"] == "http.response.start" and 200 <= message["status"] < 300:
                counted = True
                if activity is not None:
                    activity.touch()  # a long streamed call refreshes at its start and its end
            await send(message)

        try:
            await self._inner(scope, receive, counting_send)
        finally:
            _request_profile.reset(profile_token)
            _request_app.reset(token)
            if counted and activity is not None:
                activity.touch()


def mount_host_mcp(
    app: FastAPI,
    *,
    host: str = "127.0.0.1",
    enabled: bool = True,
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
        return

    default_profile = default_profile_from_env()
    http_app = streamable_host_http_app(host=host)
    app.state.host_mcp_session_manager = mcp.session_manager
    app.state.host_mcp_activity = HostMcpActivity()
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
    if manager is None:
        yield
        return
    async with manager.run():
        yield
