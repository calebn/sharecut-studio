"""Tests for isolated, bounded legacy cancellation on stateless host MCP (#151)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient

from podcast_mcp.gui.host_mcp import (
    HOST_MCP_PATH,
    HostMcpActivity,
    _BindRequestApp,
    host_mcp_lifespan,
    install_host_project_injection,
    streamable_host_http_app,
)
from podcast_mcp.gui.host_mcp_cancel import HostMcpCancelRegistry
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp.request_cancel import install_request_cancel
from podcast_mcp.mcp.server import create_mcp_server
from podcast_mcp.services.app import exclusive_listen_socket
from podcast_mcp.services.jobs import JobManager
from podcast_mcp.util.project_state import current_cancel_check

HANDSHAKE_VERSION = "2025-06-18"
MODERN_VERSION = "2026-07-28"
MCP_ACCEPT = "application/json, text/event-stream"


def _mcp_headers(
    *,
    protocol_version: str | None = HANDSHAKE_VERSION,
    client_id: str | None = None,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    headers = {
        "Accept": MCP_ACCEPT,
        "Content-Type": "application/json",
        "Host": "127.0.0.1:8765",
    }
    if protocol_version is not None:
        headers["MCP-Protocol-Version"] = protocol_version
    if client_id is not None:
        headers["X-MCP-Client-Id"] = client_id
    if extra:
        headers.update(extra)
    return headers


def _parse_sse_last_rpc(response: httpx.Response) -> dict[str, Any]:
    ctype = (response.headers.get("content-type") or "").lower()
    if "text/event-stream" not in ctype:
        return dict(response.json())
    data_lines: list[str] = []
    messages: list[dict[str, Any]] = []
    for line in response.text.splitlines():
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
        elif line == "" and data_lines:
            raw = "\n".join(data_lines)
            data_lines = []
            if raw.strip():
                messages.append(json.loads(raw))
    if data_lines:
        raw = "\n".join(data_lines)
        if raw.strip():
            messages.append(json.loads(raw))
    for msg in reversed(messages):
        if "id" in msg:
            return msg
    return messages[-1]


@contextlib.contextmanager
def _running_loopback(app: FastAPI) -> Iterator[str]:
    sock = exclusive_listen_socket("127.0.0.1", 0)
    port = int(sock.getsockname()[1])
    app.state.listen_host = "127.0.0.1"
    app.state.listen_port = port
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 20.0
        tick = threading.Event()
        while not server.started:
            assert time.monotonic() < deadline, "test uvicorn server did not start"
            tick.wait(0.02)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(3)
        assert not thread.is_alive()
        sock.close()


def _wait_sync_event(event: threading.Event, msg: str) -> None:
    assert event.wait(timeout=10.0), msg


def test_real_create_app_concurrent_legacy_cancel_stops_worker_and_returns_cancelled(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Concurrent POST notifications/cancelled stops a blocking host tool call on real create_app()."""
    entered = threading.Event()
    saw_cancel = threading.Event()
    release = threading.Event()

    def slow_list(self: Any, **kwargs: Any) -> list[dict[str, Any]]:
        cancel_fn = current_cancel_check()
        assert cancel_fn is not None
        entered.set()
        deadline = time.monotonic() + 10.0
        tick = threading.Event()
        while time.monotonic() < deadline and not release.is_set():
            if cancel_fn():
                saw_cancel.set()
                return []
            tick.wait(0.01)
        return []

    monkeypatch.setattr(
        "podcast_mcp.services.document.CommentService.list",
        slow_list,
    )
    app = create_app(served_project=minimal_project)

    async def exercise(base_url: str) -> None:
        async with httpx.AsyncClient(base_url=base_url, timeout=15.0) as client:
            call_task = asyncio.create_task(
                client.post(
                    f"{HOST_MCP_PATH}?client=cli-a",
                    json={
                        "jsonrpc": "2.0",
                        "id": 42,
                        "method": "tools/call",
                        "params": {"name": "list_comments_tool", "arguments": {}},
                    },
                    headers=_mcp_headers(protocol_version=HANDSHAKE_VERSION),
                )
            )
            await asyncio.to_thread(_wait_sync_event, entered, "tool did not start")
            assert len(app.state.host_mcp_cancel_registry) == 1

            cancel_res = await client.post(
                f"{HOST_MCP_PATH}?client=cli-a",
                json={
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": 42, "reason": "operator stopped"},
                },
                headers=_mcp_headers(protocol_version=HANDSHAKE_VERSION),
            )
            assert cancel_res.status_code == 202, cancel_res.text

            call_res = await call_task
            assert call_res.status_code == 200
            rpc = _parse_sse_last_rpc(call_res)
            assert rpc["id"] == 42
            assert rpc["error"]["code"] == -32800
            assert "operator stopped" in rpc["error"]["message"]
            assert saw_cancel.is_set()
            assert len(app.state.host_mcp_cancel_registry) == 0

    with _running_loopback(app) as base_url:
        try:
            asyncio.run(exercise(base_url))
        finally:
            release.set()


def _patch_tagged_comments(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[dict[str, threading.Event], threading.Event]:
    events_by_tag: dict[str, threading.Event] = {}
    release_all = threading.Event()
    lock = threading.Lock()

    def tagged_list(
        self: Any, *, include_resolved: bool = True, **kwargs: Any
    ) -> list[dict[str, Any]]:
        cancel_fn = current_cancel_check()
        assert cancel_fn is not None
        tag = "inc" if include_resolved else "exc"
        with lock:
            events_by_tag.setdefault(f"{tag}:entered", threading.Event()).set()
        deadline = time.monotonic() + 10.0
        tick = threading.Event()
        while time.monotonic() < deadline and not release_all.is_set():
            if cancel_fn():
                with lock:
                    events_by_tag.setdefault(f"{tag}:cancelled", threading.Event()).set()
                return []
            tick.wait(0.01)
        return []

    monkeypatch.setattr(
        "podcast_mcp.services.document.CommentService.list",
        tagged_list,
    )
    return events_by_tag, release_all


def test_cross_client_request_id_isolation(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Client A's reused id=1 cancels only Client A and never touches Client B."""
    events_by_tag, release_all = _patch_tagged_comments(monkeypatch)
    app = create_app(served_project=minimal_project)

    async def exercise(base_url: str) -> None:
        async with httpx.AsyncClient(base_url=base_url, timeout=15.0) as client:
            alice_call = asyncio.create_task(
                client.post(
                    HOST_MCP_PATH,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "list_comments_tool",
                            "arguments": {"include_resolved": True},
                        },
                    },
                    headers=_mcp_headers(client_id="alice"),
                )
            )
            bob_call = asyncio.create_task(
                client.post(
                    HOST_MCP_PATH,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "list_comments_tool",
                            "arguments": {"include_resolved": False},
                        },
                    },
                    headers=_mcp_headers(client_id="bob"),
                )
            )
            await asyncio.to_thread(
                _wait_sync_event,
                events_by_tag.setdefault("inc:entered", threading.Event()),
                "alice did not start",
            )
            await asyncio.to_thread(
                _wait_sync_event,
                events_by_tag.setdefault("exc:entered", threading.Event()),
                "bob did not start",
            )

            anon_miss = await client.post(
                HOST_MCP_PATH,
                json={
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": 1},
                },
                headers=_mcp_headers(),
            )
            assert anon_miss.status_code == 404
            assert anon_miss.json()["code"] == "mcp_cancel_not_found"

            alice_cancel = await client.post(
                HOST_MCP_PATH,
                json={
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": "1"},
                },
                headers=_mcp_headers(client_id="alice"),
            )
            assert alice_cancel.status_code == 202
            alice_rpc = _parse_sse_last_rpc(await alice_call)
            assert alice_rpc["error"]["code"] == -32800

            alice_stale = await client.post(
                HOST_MCP_PATH,
                json={
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": 1},
                },
                headers=_mcp_headers(client_id="alice"),
            )
            assert alice_stale.status_code == 404

            release_all.set()
            bob_rpc = _parse_sse_last_rpc(await bob_call)
            assert "result" in bob_rpc
            assert bob_rpc["result"]["isError"] is False
            assert len(app.state.host_mcp_cancel_registry) == 0

    with _running_loopback(app) as base_url:
        try:
            asyncio.run(exercise(base_url))
        finally:
            release_all.set()


def test_concurrent_unisolated_request_id_refuses_with_409(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Concurrent un-isolated callers reusing requestId=9 return 409 without cancelling either."""
    events_by_tag, release_all = _patch_tagged_comments(monkeypatch)
    app = create_app(served_project=minimal_project)

    async def exercise(base_url: str) -> None:
        async with httpx.AsyncClient(base_url=base_url, timeout=15.0) as client:
            u1 = asyncio.create_task(
                client.post(
                    HOST_MCP_PATH,
                    json={
                        "jsonrpc": "2.0",
                        "id": 9,
                        "method": "tools/call",
                        "params": {
                            "name": "list_comments_tool",
                            "arguments": {"include_resolved": True},
                        },
                    },
                    headers=_mcp_headers(),
                )
            )
            u2 = asyncio.create_task(
                client.post(
                    HOST_MCP_PATH,
                    json={
                        "jsonrpc": "2.0",
                        "id": 9,
                        "method": "tools/call",
                        "params": {
                            "name": "list_comments_tool",
                            "arguments": {"include_resolved": False},
                        },
                    },
                    headers=_mcp_headers(),
                )
            )
            await asyncio.to_thread(
                _wait_sync_event,
                events_by_tag.setdefault("inc:entered", threading.Event()),
                "u1 did not start",
            )
            await asyncio.to_thread(
                _wait_sync_event,
                events_by_tag.setdefault("exc:entered", threading.Event()),
                "u2 did not start",
            )
            ambig = await client.post(
                HOST_MCP_PATH,
                json={
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": 9},
                },
                headers=_mcp_headers(),
            )
            assert ambig.status_code == 409
            assert ambig.json()["code"] == "mcp_cancel_ambiguous"
            release_all.set()
            assert "result" in _parse_sse_last_rpc(await u1)
            assert "result" in _parse_sse_last_rpc(await u2)
            assert len(app.state.host_mcp_cancel_registry) == 0

    with _running_loopback(app) as base_url:
        try:
            asyncio.run(exercise(base_url))
        finally:
            release_all.set()


def test_cancel_refuses_unknown_invalid_modern_and_project_mismatch(
    minimal_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HTTP 202 is never returned when work is not cancelled; project & protocol stay isolated."""
    entered = threading.Event()
    release = threading.Event()

    def blocked_list(self: Any, **kwargs: Any) -> list[dict[str, Any]]:
        entered.set()
        release.wait(10.0)
        return []

    monkeypatch.setattr(
        "podcast_mcp.services.document.CommentService.list",
        blocked_list,
    )
    other_project = tmp_path / "other" / "episode.sharecut"
    app = create_app(served_project=minimal_project)

    async def exercise(base_url: str) -> None:
        async with httpx.AsyncClient(base_url=base_url, timeout=15.0) as client:
            # Invalid client header/query mismatch -> 400.
            bad_client = await client.post(
                f"{HOST_MCP_PATH}?client=alpha",
                json={
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": 1},
                },
                headers=_mcp_headers(client_id="beta"),
            )
            assert bad_client.status_code == 400
            assert bad_client.json()["code"] == "mcp_client_mismatch"

            # Unknown requestId -> 404, activity untouched.
            miss = await client.post(
                HOST_MCP_PATH,
                json={
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": 99},
                },
                headers=_mcp_headers(),
            )
            assert miss.status_code == 404
            assert miss.json()["code"] == "mcp_cancel_not_found"
            assert app.state.host_mcp_activity.snapshot() == (None, None)

            # Invalid requestId (bool) -> 400.
            bad_id = await client.post(
                HOST_MCP_PATH,
                json={
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": True},
                },
                headers=_mcp_headers(),
            )
            assert bad_id.status_code == 400
            assert bad_id.json()["code"] == "mcp_cancel_invalid_request_id"

            # Modern 2026-07-28 notifications/cancelled -> 400 unsupported protocol.
            modern_noti = await client.post(
                HOST_MCP_PATH,
                json={
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": 5},
                },
                headers=_mcp_headers(protocol_version=MODERN_VERSION),
            )
            assert modern_noti.status_code == 400
            assert modern_noti.json()["code"] == "mcp_cancel_unsupported_protocol"

            # Security checks reject bad Origin before reaching cancel logic.
            bad_origin = await client.post(
                HOST_MCP_PATH,
                json={
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": 5},
                },
                headers=_mcp_headers(extra={"Origin": "https://evil.example"}),
            )
            assert bad_origin.status_code == 403

            # Switching served_project isolates earlier project's in-flight request.
            in_flight = asyncio.create_task(
                client.post(
                    f"{HOST_MCP_PATH}?client=proj-c",
                    json={
                        "jsonrpc": "2.0",
                        "id": 77,
                        "method": "tools/call",
                        "params": {"name": "list_comments_tool", "arguments": {}},
                    },
                    headers=_mcp_headers(),
                )
            )
            await asyncio.to_thread(_wait_sync_event, entered, "call did not enter")
            app.state.served_project = other_project
            wrong_proj = await client.post(
                f"{HOST_MCP_PATH}?client=proj-c",
                json={
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": 77},
                },
                headers=_mcp_headers(),
            )
            assert wrong_proj.status_code == 404
            release.set()
            rpc = _parse_sse_last_rpc(await in_flight)
            assert "result" in rpc
            assert len(app.state.host_mcp_cancel_registry) == 0

    with _running_loopback(app) as base_url:
        try:
            asyncio.run(exercise(base_url))
        finally:
            release.set()


def test_modern_stream_disconnect_and_legacy_disconnect_clean_up_registry(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Modern stream-close cancels work, and TCP disconnects clean registry without leaks."""
    entered = threading.Event()
    saw_cancel = threading.Event()
    release = threading.Event()

    def blocked_list(self: Any, **kwargs: Any) -> list[dict[str, Any]]:
        cancel_fn = current_cancel_check()
        assert cancel_fn is not None
        entered.set()
        deadline = time.monotonic() + 10.0
        tick = threading.Event()
        while time.monotonic() < deadline and not release.is_set():
            if cancel_fn():
                saw_cancel.set()
                return []
            tick.wait(0.01)
        return []

    monkeypatch.setattr(
        "podcast_mcp.services.document.CommentService.list",
        blocked_list,
    )
    app = create_app(served_project=minimal_project)
    cleared = threading.Event()
    orig_unregister = app.state.host_mcp_cancel_registry.unregister

    def track_unregister(handle: Any) -> None:
        orig_unregister(handle)
        if len(app.state.host_mcp_cancel_registry) == 0:
            cleared.set()

    monkeypatch.setattr(app.state.host_mcp_cancel_registry, "unregister", track_unregister)

    async def exercise(base_url: str) -> None:
        # 1) Modern 2026-07-28 stream disconnect cancels cleanly without touching registry.
        modern_payload = {
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {
                "_meta": {
                    "io.modelcontextprotocol/protocolVersion": MODERN_VERSION,
                    "io.modelcontextprotocol/clientCapabilities": {},
                },
                "name": "list_comments_tool",
                "arguments": {},
            },
        }
        modern_headers = _mcp_headers(
            protocol_version=MODERN_VERSION,
            extra={"Mcp-Method": "tools/call", "Mcp-Name": "list_comments_tool"},
        )
        with pytest.raises((httpx.ReadTimeout, httpx.TimeoutException)):
            async with httpx.AsyncClient(
                base_url=base_url, timeout=httpx.Timeout(0.35, connect=5.0)
            ) as client:
                await client.post(HOST_MCP_PATH, json=modern_payload, headers=modern_headers)
        await asyncio.to_thread(_wait_sync_event, saw_cancel, "modern disconnect did not cancel")
        assert len(app.state.host_mcp_cancel_registry) == 0

        # 2) Legacy client disconnecting mid-flight cleans up registry entry on exit.
        entered.clear()
        saw_cancel.clear()
        cleared.clear()
        with pytest.raises((httpx.ReadTimeout, httpx.TimeoutException)):
            async with httpx.AsyncClient(
                base_url=base_url, timeout=httpx.Timeout(0.35, connect=5.0)
            ) as client:
                await client.post(
                    HOST_MCP_PATH,
                    json={
                        "jsonrpc": "2.0",
                        "id": 12,
                        "method": "tools/call",
                        "params": {"name": "list_comments_tool", "arguments": {}},
                    },
                    headers=_mcp_headers(protocol_version=HANDSHAKE_VERSION),
                )
        await asyncio.to_thread(_wait_sync_event, entered, "legacy call did not start")
        release.set()
        await asyncio.to_thread(_wait_sync_event, cleared, "legacy disconnect did not clean up")
        assert len(app.state.host_mcp_cancel_registry) == 0

    with _running_loopback(app) as base_url:
        try:
            asyncio.run(exercise(base_url))
        finally:
            release.set()


def test_registry_capacity_ttl_and_shutdown_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Registry enforces capacity cap (429 over wire), TTL eviction, and shutdown clearing."""
    import podcast_mcp.gui.host_mcp_cancel as cancel_mod

    clock = [100.0]
    monkeypatch.setattr(cancel_mod.time, "monotonic", lambda: clock[0])

    async def run() -> None:
        loop = asyncio.get_running_loop()
        registry = HostMcpCancelRegistry(max_entries=1, ttl_seconds=5.0)
        h1, err1 = registry.register(
            project_key="/p", profile="full", client_scope="c1", request_id=1, loop=loop
        )
        assert h1 is not None and err1 is None
        h2, err2 = registry.register(
            project_key="/p", profile="full", client_scope="c2", request_id=2, loop=loop
        )
        assert h2 is None and err2 == "mcp_cancel_capacity_exceeded"
        clock[0] += 6.0
        h3, err3 = registry.register(
            project_key="/p", profile="full", client_scope="c2", request_id=2, loop=loop
        )
        assert h3 is not None and err3 is None
        assert h1.cancelled.is_set()
        assert len(registry) == 1
        registry.shutdown()
        assert h3.cancelled.is_set()
        assert len(registry) == 0
        assert (
            registry.cancel(project_key="/p", profile="full", client_scope="c2", request_id=2)
            == "shutdown"
        )

    asyncio.run(run())


def test_capacity_exceeded_returns_429_and_unbounded_shutdown_cleans(
    minimal_project: Path,
) -> None:
    """Saturated correlation registry refuses excess concurrent calls with HTTP 429."""
    test_mcp = create_mcp_server()
    entered = threading.Event()
    release = threading.Event()

    @test_mcp.tool()
    async def wait_here() -> dict[str, Any]:
        entered.set()
        await asyncio.to_thread(release.wait, 10.0)
        return {"ok": True}

    app = FastAPI(lifespan=host_mcp_lifespan)
    app.state.jobs = JobManager()
    app.state.served_project = minimal_project
    app.state.setup_runs_enabled = False
    install_request_cancel(test_mcp)
    install_host_project_injection(test_mcp)
    registry = HostMcpCancelRegistry(max_entries=1, ttl_seconds=60.0)
    app.state.host_mcp_session_manager = None
    app.state.host_mcp_activity = HostMcpActivity()
    app.state.host_mcp_cancel_registry = registry
    http_app = streamable_host_http_app(target_mcp=test_mcp)
    app.state.host_mcp_session_manager = test_mcp.session_manager
    from starlette.routing import Route

    app.router.routes.append(
        Route(HOST_MCP_PATH, endpoint=_BindRequestApp(app, http_app), methods=["POST"])
    )

    async def exercise(base_url: str) -> None:
        async with httpx.AsyncClient(base_url=base_url, timeout=15.0) as client:
            first = asyncio.create_task(
                client.post(
                    f"{HOST_MCP_PATH}?client=one",
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": "wait_here", "arguments": {}},
                    },
                    headers=_mcp_headers(),
                )
            )
            await asyncio.to_thread(_wait_sync_event, entered, "wait_here did not enter")
            second = await client.post(
                f"{HOST_MCP_PATH}?client=two",
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "wait_here", "arguments": {}},
                },
                headers=_mcp_headers(),
            )
            assert second.status_code == 429
            assert second.json()["code"] == "mcp_cancel_capacity_exceeded"
            release.set()
            rpc = _parse_sse_last_rpc(await first)
            assert "result" in rpc
            assert len(registry) == 0

    with _running_loopback(app) as base_url:
        try:
            asyncio.run(exercise(base_url))
        finally:
            release.set()


def test_stdio_create_mcp_server_and_notification_initialized_preserved() -> None:
    """notifications/initialized still returns 202 and stdio MCP stays unaffected."""
    srv = create_mcp_server()
    assert srv.name == "podcast-mcp"
    with TestClient(create_app()) as client:
        res = client.post(
            HOST_MCP_PATH,
            json={"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            headers=_mcp_headers(),
        )
        assert res.status_code == 202
        assert len(client.app.state.host_mcp_cancel_registry) == 0
