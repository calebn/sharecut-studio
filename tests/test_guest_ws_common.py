"""Shared guest WebSocket admission helpers: token, concurrency gate, guard lifecycle."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.routes import guest_ws_common as gwc
from podcast_mcp.gui.routes.guest_ws_common import (
    GUEST_WS_CONCURRENCY_REASON,
    GUEST_WS_INVALID_TOKEN_REASON,
    WsTaskSet,
    admit_guest_ws,
    guest_ws_share_row,
)
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.remote_mcp.limits import reset_host_limiters_for_tests
from podcast_mcp.util.workspace_admission import WorkspaceBusyError


def _seed_premix(minimal_project, sample_wav):
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


class _Ws:
    def __init__(self) -> None:
        self.accepted = False
        self.closed: list[tuple[int, str]] = []
        self.sent: list[dict] = []
        self.headers: dict[str, str] = {}
        self.close_event = asyncio.Event()

    async def accept(self) -> None:
        self.accepted = True

    async def close(self, code: int, reason: str) -> None:
        self.closed.append((code, reason))
        self.close_event.set()

    async def send_json(self, payload: dict) -> None:
        self.sent.append(payload)


@pytest.mark.asyncio
async def test_guest_ws_share_row_rejects_unknown_token():
    ws = _Ws()
    row = await guest_ws_share_row(ws, "no-such-token", kind="review")
    assert row is None
    assert ws.closed == [(4403, GUEST_WS_INVALID_TOKEN_REASON)]


@pytest.mark.asyncio
async def test_guest_ws_share_row_returns_row(monkeypatch):
    monkeypatch.setattr(gwc, "lookup_share", lambda tok, kind=None: {"token": tok})
    ws = _Ws()
    row = await guest_ws_share_row(ws, "tok", kind="review")
    assert row == {"token": "tok"}
    assert ws.closed == []


@pytest.mark.asyncio
async def test_admit_guest_ws_rate_limit_disabled(monkeypatch):
    monkeypatch.setattr(gwc, "host_rate_limit_enabled", lambda: False)

    def _boom():
        raise AssertionError("limiters must not be touched")

    monkeypatch.setattr(gwc, "get_host_limiters", _boom)
    ws = _Ws()
    conn = await admit_guest_ws(ws, "tok", share_id="a1b2c3d4e5f6", log_label="test")
    assert conn is not None
    conn.release()


@pytest.mark.asyncio
async def test_admit_guest_ws_rejects_when_full(monkeypatch):
    monkeypatch.setenv("PODCAST_GUEST_WS_CONCURRENT", "1")
    reset_host_limiters_for_tests()
    lim = gwc.get_host_limiters()
    assert lim.guest_ws_concurrent.try_enter("tok").allowed
    try:
        ws = _Ws()
        conn = await admit_guest_ws(ws, "tok", share_id="a1b2c3d4e5f6", log_label="test")
        assert conn is None
        assert ws.closed == [(4429, GUEST_WS_CONCURRENCY_REASON)]
    finally:
        lim.guest_ws_concurrent.exit("tok")
        reset_host_limiters_for_tests()


@pytest.mark.asyncio
async def test_admit_guest_ws_release_is_idempotent(monkeypatch):
    monkeypatch.setenv("PODCAST_GUEST_WS_CONCURRENT", "1")
    reset_host_limiters_for_tests()
    try:
        ws = _Ws()
        conn = await admit_guest_ws(ws, "tok", share_id="a1b2c3d4e5f6", log_label="test")
        assert conn is not None
        conn.release()
        conn.release()
        lim = gwc.get_host_limiters()
        assert lim.guest_ws_concurrent.try_enter("tok").allowed
        lim.guest_ws_concurrent.exit("tok")
    finally:
        reset_host_limiters_for_tests()


@pytest.mark.asyncio
async def test_start_accepts_and_rechecks(monkeypatch):
    monkeypatch.setattr(gwc, "host_rate_limit_enabled", lambda: False)
    monkeypatch.setattr(gwc, "GUEST_SHARE_RECHECK_S", 0.01)
    ws = _Ws()
    conn = await admit_guest_ws(ws, "tok", share_id="a1b2c3d4e5f6", log_label="test")
    assert conn is not None
    guard = await conn.start(lambda: False)
    assert ws.accepted is True
    await asyncio.wait_for(ws.close_event.wait(), timeout=2)
    assert (4403, "share revoked or expired") in ws.closed
    assert guard.closed is True
    await conn.stop_tasks()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [WorkspaceBusyError(), sqlite3.OperationalError("disk I/O error")],
    ids=["busy", "registry"],
)
async def test_a_failed_recheck_leaves_the_guest_in_and_a_later_end_still_closes(
    monkeypatch, failure
):
    monkeypatch.setattr(gwc, "host_rate_limit_enabled", lambda: False)
    monkeypatch.setattr(gwc, "GUEST_SHARE_RECHECK_S", 0.01)
    ws = _Ws()
    conn = await admit_guest_ws(ws, "tok", share_id="a1b2c3d4e5f6", log_label="test")
    assert conn is not None
    loop = asyncio.get_running_loop()
    asked_again = asyncio.Event()
    asked = 0
    ended = False

    def still_valid() -> bool:
        nonlocal asked
        asked += 1
        if asked == 3:
            loop.call_soon_threadsafe(asked_again.set)
        if ended:
            return False
        raise failure

    await conn.start(still_valid)
    try:
        await asyncio.wait_for(asked_again.wait(), timeout=2)
        assert ws.closed == []
        ended = True
        await asyncio.wait_for(ws.close_event.wait(), timeout=2)
        assert (4403, "share revoked or expired") in ws.closed
    finally:
        await conn.stop_tasks()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", [sqlite3.OperationalError("disk I/O error"), FileNotFoundError("moved")]
)
async def test_a_guest_who_sends_something_is_turned_away_by_a_failed_check(monkeypatch, failure):
    monkeypatch.setattr(gwc, "host_rate_limit_enabled", lambda: False)
    monkeypatch.setattr(gwc, "GUEST_SHARE_RECHECK_ON_FRAME_S", 0.0)
    conn = await admit_guest_ws(_Ws(), "tok", share_id="a1b2c3d4e5f6", log_label="test")
    assert conn is not None

    def still_valid() -> bool:
        raise failure

    guard = await conn.start(still_valid)
    try:
        with pytest.raises(type(failure)):
            await guard.share_ok_on_frame()
    finally:
        await conn.stop_tasks()


@pytest.mark.asyncio
async def test_start_passes_send_gate(monkeypatch):
    monkeypatch.setattr(gwc, "host_rate_limit_enabled", lambda: False)
    ws = _Ws()
    conn = await admit_guest_ws(ws, "tok", share_id="a1b2c3d4e5f6", log_label="test")
    assert conn is not None
    guard = await conn.start(lambda: True, send_gate=lambda: False)
    try:
        await guard.send_json({"hello": "guest"})
        assert (4403, "participant removed") in ws.closed
        assert ws.sent == []
    finally:
        await conn.stop_tasks()


async def _until_cancelled() -> None:
    await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_stop_tasks_cancels_and_logs_failures(caplog):
    ws = _Ws()
    conn = await admit_guest_ws(ws, "tok", share_id="a1b2c3d4e5f6", log_label="test")
    assert conn is not None

    boomed = asyncio.Event()

    async def _boom() -> None:
        boomed.set()
        raise RuntimeError("boom")

    sleeper_task = conn.spawn(_until_cancelled())
    conn.spawn(_boom())
    await asyncio.wait_for(boomed.wait(), 2)

    with caplog.at_level(logging.ERROR):
        await conn.stop_tasks()
    assert sleeper_task.cancelled()
    assert any(rec.message == "test share=a1b2c3d4e5f6 pump exit" for rec in caplog.records)

    caplog.clear()
    await conn.stop_tasks()
    assert caplog.records == []


GUEST_WS_PATHS = (
    "/api/review/{token}/daw/ws",
    "/api/rec/{token}/ws",
)


@pytest.mark.parametrize("path", GUEST_WS_PATHS)
def test_guest_sockets_reject_unknown_token_identically(path, tmp_workspace):
    client = TestClient(create_app())
    with client.websocket_connect(path.format(token="no-such-token")) as sock:
        payload = sock.receive()
    assert payload["type"] == "websocket.close"
    assert (payload["code"], payload["reason"]) == (4403, GUEST_WS_INVALID_TOKEN_REASON)


@pytest.mark.parametrize("path", GUEST_WS_PATHS)
def test_guest_sockets_reject_revoked_token_identically(path, minimal_project, sample_wav):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="RevokedParity")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
    )
    token = share["token"]
    ShareService(ws).revoke(token)

    client = TestClient(create_app())
    with client.websocket_connect(path.format(token=token)) as sock:
        payload = sock.receive()
    assert payload["type"] == "websocket.close"
    assert (payload["code"], payload["reason"]) == (4403, GUEST_WS_INVALID_TOKEN_REASON)


@pytest.mark.asyncio
async def test_ws_task_set_stop_propagates_outer_cancel():
    unwinding = asyncio.Event()

    started = asyncio.Event()
    hold_unwind = asyncio.Event()

    async def _slow_unwind() -> None:
        started.set()
        try:
            await _until_cancelled()
        except asyncio.CancelledError:
            unwinding.set()
            await hold_unwind.wait()
            raise

    tasks = WsTaskSet("test")
    inner = tasks.spawn(_slow_unwind())
    await asyncio.wait_for(started.wait(), 2)
    outer = asyncio.create_task(tasks.stop())
    await unwinding.wait()
    outer.cancel()
    hold_unwind.set()
    with pytest.raises(asyncio.CancelledError):
        await outer
    assert outer.cancelled()
    assert inner.done()


@pytest.mark.asyncio
async def test_ws_task_set_stop_without_outer_cancel_returns_normally():
    started = asyncio.Event()

    async def _sleeper() -> None:
        started.set()
        await _until_cancelled()

    tasks = WsTaskSet("test")
    t = tasks.spawn(_sleeper())
    await asyncio.wait_for(started.wait(), 2)
    await tasks.stop()
    assert t.cancelled()


@pytest.mark.asyncio
async def test_ws_task_set_stop_in_finally_keeps_the_delivered_cancel():
    tasks = WsTaskSet("test")
    stop_outcome: list[str] = []

    entered = asyncio.Event()

    async def _route() -> None:
        child = tasks.spawn(_until_cancelled())
        try:
            entered.set()
            await _until_cancelled()
        finally:
            try:
                await tasks.stop()
                stop_outcome.append("returned")
            except asyncio.CancelledError:
                stop_outcome.append("raised")
                raise
            assert child.cancelled()

    route = asyncio.create_task(_route())
    await asyncio.wait_for(entered.wait(), 2)
    route.cancel("shutdown-msg")
    with pytest.raises(asyncio.CancelledError) as excinfo:
        await route
    assert excinfo.value.args == ("shutdown-msg",)
    assert stop_outcome == ["returned"]
    assert route.cancelled()


@pytest.mark.asyncio
async def test_ws_task_set_logs_failures(caplog):
    boomed = asyncio.Event()

    async def _boom() -> None:
        boomed.set()
        raise RuntimeError("boom")

    tasks = WsTaskSet("owner ws")
    tasks.spawn(_boom())
    await asyncio.wait_for(boomed.wait(), 2)
    with caplog.at_level(logging.ERROR):
        await tasks.stop()
    assert any("owner ws pump exit" in rec.message for rec in caplog.records)
    caplog.clear()
    await tasks.stop()
    assert caplog.records == []


@pytest.mark.asyncio
async def test_ws_task_set_is_reusable_after_stop():
    tasks = WsTaskSet("owner ws")
    first = tasks.spawn(_until_cancelled())
    await tasks.stop()
    assert first.cancelled()

    started = asyncio.Event()

    async def _sleeper() -> None:
        started.set()
        await _until_cancelled()

    t = tasks.spawn(_sleeper())
    await asyncio.wait_for(started.wait(), 2)
    await tasks.stop()
    assert t.cancelled()
