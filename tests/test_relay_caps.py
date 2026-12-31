"""Relay caps: shares, monthly bytes, byte rate, idle cutoff, the legacy tier and the notice."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import html
import json
import re
import socket
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from tests.polling import until, wait_for
from tests.relay_enroll import enable_enrollment
from tests.relay_live import live_relay
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import ClientConnection
from websockets.sync.client import connect as ws_connect

from podcast_mcp.util.relay_protocol.share_claims import attach_share_claims
from podcast_relay.app import create_relay_app
from podcast_relay.caps import ByteBucket, RelayMeter, Tier, load_caps_config
from podcast_relay.limits import get_relay_limiters
from podcast_relay.routes.tunnel import _ingest_http_response
from podcast_relay.state import TunnelSession
from podcast_relay.usage import UsageLedger, current_period

LEGACY_SECRET = "legacy-secret-" + "x" * 20
PAGE = b"<html><body>hi</body></html>"
NAVIGATE = {"sec-fetch-mode": "navigate", "sec-fetch-dest": "document"}
SAME_ORIGIN = {"sec-fetch-site": "same-origin"}


@pytest.fixture(autouse=True)
def _unlimited_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "0")


class FakeHost:
    """A host websocket that answers every ``http`` frame with a fixed response."""

    def __init__(
        self,
        *,
        body: bytes = PAGE,
        content_type: str = "text/html",
        type_key: str = "Content-Type",
        status: int = 200,
    ) -> None:
        self.session: TunnelSession | None = None
        self.body = body
        self.content_type = content_type
        self.type_key = type_key
        self.status = status
        self.sent: list[dict[str, Any]] = []
        self.closed: list[tuple[int, str]] = []

    async def send_json(self, data: dict[str, Any]) -> None:
        self.sent.append(data)
        if data["type"] == "http" and self.session is not None:
            await _ingest_http_response(
                self.session.pending[data["id"]],
                {
                    "status": self.status,
                    "headers": {self.type_key: self.content_type},
                    "body_b64": base64.b64encode(self.body).decode(),
                    "eof": True,
                },
            )

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed.append((code, reason))


async def host_session(
    app: FastAPI,
    *,
    install_id: str = "",
    host_id: str = "h1",
    tokens: tuple[str, ...] = ("tok",),
    host: FakeHost | None = None,
    client_ip: str = "198.51.100.7",
) -> TunnelSession:
    state = app.state.relay
    host = host or FakeHost()
    meter = state.meter.session(
        install_id=install_id, host_token="" if install_id else LEGACY_SECRET, client_ip=client_ip
    )
    session = TunnelSession(
        host_id=host_id,
        websocket=host,  # type: ignore[arg-type]
        host_token="" if install_id else LEGACY_SECRET,
        install_id=install_id,
        meter=meter,
    )
    host.session = session
    await state.register_tunnel(session)
    secret = state.policy.claim_key(install_id) if install_id else LEGACY_SECRET
    rows = attach_share_claims(
        [{"token": t, "capabilities": ["view", "play"]} for t in tokens],
        host_id=host_id,
        secret=secret,
    )
    await state.update_shares(state.route_key(session), rows, expected_session=session)
    return session


def signing_relay(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **env: str) -> FastAPI:
    enable_enrollment(monkeypatch, tmp_path, PODCAST_RELAY_HOST_TOKENS=LEGACY_SECRET, **env)
    return create_relay_app()


def visible_text(page: str) -> str:
    unstyled = re.sub(r"<style>.*?</style>", "", page, flags=re.S)
    return re.sub(r'\baction="[^"]*"', "", unstyled).lower()


def client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="https://relay.test")


class _FailingOnce:
    """A sqlite connection whose first executemany fails, then behaves."""

    def __init__(self, db) -> None:
        self._db = db
        self.failed = False

    def executemany(self, *args):
        if not self.failed:
            self.failed = True
            raise sqlite3.OperationalError("database is locked")
        return self._db.executemany(*args)

    def __getattr__(self, name):
        return getattr(self._db, name)


def test_a_failed_flush_keeps_the_counters_for_the_next_one(tmp_path: Path) -> None:
    path = tmp_path / "usage.sqlite3"
    ledger = UsageLedger(path)
    ledger._db = _FailingOnce(ledger._db)
    ledger.add("install:a", 7)

    with pytest.raises(sqlite3.OperationalError):
        ledger.flush()
    ledger.flush()
    ledger.close()

    assert UsageLedger(path).used("install:a") == 7


@pytest.mark.asyncio
async def test_the_usage_flush_loop_keeps_running_after_a_failed_write() -> None:
    from podcast_relay.app import flush_usage_every

    class Ledger:
        calls = 0

        def flush(self) -> None:
            self.calls += 1
            if self.calls == 1:
                raise sqlite3.OperationalError("disk I/O error")

    ledger = Ledger()
    task = asyncio.create_task(flush_usage_every(ledger, 0.01))  # type: ignore[arg-type]
    try:
        await until(lambda: ledger.calls >= 3)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert ledger.calls >= 3


def test_the_ledger_counts_per_key_and_a_new_month_starts_at_zero() -> None:
    now = [time.mktime((2026, 11, 30, 12, 0, 0, 0, 0, 0))]
    ledger = UsageLedger(clock=lambda: now[0])
    ledger.add("install:a", 10)
    ledger.add("install:a", 5)
    ledger.add("install:b", 1)

    assert (ledger.used("install:a"), ledger.used("install:b")) == (15, 1)

    now[0] += 7 * 24 * 3600
    assert (ledger.used("install:a"), ledger.used("install:b")) == (0, 0)


def test_the_ledger_file_keeps_the_month_across_a_restart_and_drops_old_months(
    tmp_path: Path,
) -> None:
    path = tmp_path / "state" / "usage.sqlite3"
    now = [1_000_000_000.0]
    first = UsageLedger(path, clock=lambda: now[0])
    first.add("install:a", 42)
    first.close()

    again = UsageLedger(path, clock=lambda: now[0])
    assert again.used("install:a") == 42
    again.close()

    now[0] += 40 * 24 * 3600
    later = UsageLedger(path, clock=lambda: now[0])
    assert later.used("install:a") == 0
    later.close()
    assert UsageLedger(path, clock=lambda: now[0]).used("install:a") == 0
    assert current_period(1_000_000_000.0) == "2001-09"


def test_a_byte_bucket_asks_for_a_wait_only_after_its_burst() -> None:
    clock = [0.0]
    bucket = ByteBucket(1000, clock=lambda: clock[0])
    burst = bucket.burst

    assert bucket.reserve(burst) == 0.0
    assert bucket.reserve(1000) == pytest.approx(1.0)
    clock[0] += 5.0
    assert bucket.reserve(0) == 0.0


def test_the_defaults_are_five_shares_twenty_gigabytes_and_two_minutes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (
        "PODCAST_RELAY_INSTALL_MAX_SHARES",
        "PODCAST_RELAY_INSTALL_MAX_RECORDING_LINKS",
        "PODCAST_RELAY_INSTALL_MONTHLY_BYTES",
        "PODCAST_RELAY_LEGACY_MAX_RECORDING_LINKS",
        "PODCAST_RELAY_IDLE_SEC",
        "PODCAST_RELAY_LEGACY_MAX_SHARES",
        "PODCAST_RELAY_LEGACY_MONTHLY_BYTES",
        "PODCAST_RELAY_LEGACY_TIER",
    ):
        monkeypatch.delenv(name, raising=False)

    cfg = load_caps_config()

    assert (cfg.lease.max_shares, cfg.lease.monthly_bytes, cfg.idle_sec) == (5, 20_000_000_000, 120)
    assert (cfg.legacy.max_shares, cfg.legacy.monthly_bytes) == (1, 2_000_000_000)
    assert cfg.legacy_enabled
    assert (cfg.lease.max_recording_links, cfg.legacy.max_recording_links) == (1000, 1000)


@pytest.mark.asyncio
async def test_a_sixth_share_is_refused_and_the_host_is_told(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    state = app.state.relay
    session = await host_session(app, install_id="i1", tokens=("a", "b", "c", "d", "e"))
    secret = state.policy.claim_key("i1")

    rows = attach_share_claims(
        [{"token": t, "capabilities": ["view"]} for t in ("new", "a", "b", "c", "d", "e")],
        host_id="h1",
        secret=secret,
    )
    await state.update_shares("h1", rows, expected_session=session)

    assert session.share_tokens == {"a", "b", "c", "d", "e"}
    assert session.refused_shares == 1
    assert state.limit_kind(session) == "shares"
    assert state.tunnel_for_token("new") is None


@pytest.mark.asyncio
async def test_a_spent_month_outranks_too_many_links(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path, PODCAST_RELAY_INSTALL_MAX_SHARES="1")
    state = app.state.relay
    session = await host_session(app, install_id="i1", tokens=("a", "b"))
    assert state.limit_kind(session) == "shares"

    session.meter.charge(20_000_000_000)
    await state.notify_limit(session)

    assert await asyncio.wait_for(session.to_host.get(), 1) == {
        "type": "limit",
        "kind": "bandwidth",
        "video": "spent",
    }


@pytest.mark.asyncio
async def test_registering_within_the_cap_clears_the_share_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path, PODCAST_RELAY_INSTALL_MAX_SHARES="1")
    session = await host_session(app, install_id="i1", tokens=("a", "b"))
    assert session.refused_shares == 1

    rows = attach_share_claims(
        [{"token": "a", "capabilities": ["view"]}],
        host_id="h1",
        secret=app.state.relay.policy.claim_key("i1"),
    )
    await app.state.relay.update_shares("h1", rows, expected_session=session)

    assert app.state.relay.limit_kind(session) == ""


def test_the_register_ack_names_the_limit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from tests.relay_enroll import enroll_body

    app = signing_relay(monkeypatch, tmp_path, PODCAST_RELAY_INSTALL_MAX_SHARES="2")
    http = TestClient(app)
    grant = http.post("/api/relay/enroll", json=enroll_body()).json()
    shares = attach_share_claims(
        [{"token": t, "capabilities": ["view"]} for t in ("a", "b", "c")],
        host_id=grant["install_id"],
        secret=grant["claim_key"],
    )

    with http.websocket_connect("/tunnel") as ws:
        ws.send_json({"type": "hello", "host_id": grant["install_id"], "lease": grant["lease"]})
        ws.receive_json()
        ws.send_json({"type": "register", "shares": shares})
        ack = ws.receive_json()

    assert ack == {
        "type": "register",
        "ok": True,
        "share_count": 2,
        "limited": "shares",
        "refused": 1,
    }


@pytest.mark.asyncio
async def test_proxied_bytes_count_both_ways_and_the_cap_pauses_the_link(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path, PODCAST_RELAY_INSTALL_MONTHLY_BYTES="100")
    session = await host_session(app, install_id="i1", host=FakeHost(body=b"x" * 60))
    ledger = app.state.relay.meter.ledger
    async with client(app) as http:
        first = await http.post("/r/tok/x", content=b"y" * 30)
        assert (first.status_code, len(first.content)) == (200, 60)
        assert ledger.used("install:i1") == 90

        with pytest.raises(RuntimeError, match="relay byte cap reached"):
            await http.get("/r/tok/x")

        paused = await http.get("/r/tok/x", headers=NAVIGATE)
        api = await http.get("/api/review/tok/state")

    assert paused.status_code == 503
    assert "paused for now" in paused.text
    assert not any(
        word in visible_text(paused.text) for word in ("tunnel", "relay", "lease", "token")
    )
    assert api.status_code == 503
    assert api.json()["detail"] == "sharing paused"
    for response in (paused, api):
        assert response.headers["retry-after"] == "3600"
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-robots-tag"] == "noindex"
    assert [await asyncio.wait_for(session.to_host.get(), 1) for _ in range(2)] == [
        {"type": "limit", "kind": "", "video": "spent"},
        {"type": "limit", "kind": "bandwidth", "video": "spent"},
    ]


@pytest.mark.parametrize(
    ("used", "budget"),
    [
        (7_999_999_999, None),
        (8_000_000_000, "low"),
        (9_999_999_999, "low"),
        (10_000_000_000, "spent"),
        (30_000_000_000, "spent"),
    ],
)
def test_video_stops_at_ten_of_the_twenty_gigabytes_after_a_warning_at_eight(
    monkeypatch: pytest.MonkeyPatch, used: int, budget: str | None
) -> None:
    monkeypatch.delenv("PODCAST_RELAY_INSTALL_MONTHLY_BYTES", raising=False)
    monkeypatch.delenv("PODCAST_RELAY_SOUND_RESERVE_PERCENT", raising=False)
    meter = RelayMeter(load_caps_config(), UsageLedger()).session(install_id="i1")

    meter.charge(used)

    assert meter.video_budget() == budget


@pytest.mark.parametrize(
    ("env", "used", "budget"),
    [
        ({"PODCAST_RELAY_SOUND_RESERVE_PERCENT": "0"}, 10**12, None),
        ({"PODCAST_RELAY_INSTALL_MONTHLY_BYTES": "0"}, 10**12, None),
        ({"PODCAST_RELAY_SOUND_RESERVE_PERCENT": "500"}, 1, "spent"),
        ({"PODCAST_RELAY_SOUND_RESERVE_PERCENT": "100"}, 0, None),
    ],
)
def test_the_video_budget_follows_the_relay_settings(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], used: int, budget: str | None
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    meter = RelayMeter(load_caps_config(), UsageLedger()).session(install_id="i1")

    meter.charge(used)

    assert meter.video_budget() == budget


def test_a_legacy_host_goes_by_its_own_smaller_month_and_the_one_for_its_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay = RelayMeter(load_caps_config(), UsageLedger())
    one, other = (relay.session(install_id="", host_token=t, client_ip="ip") for t in "ab")

    one.charge(1_000_000_000)
    assert (one.video_budget(), other.video_budget()) == ("spent", None)
    other.charge(900_000_000)
    relay.session(install_id="", host_token="c", client_ip="ip").charge(100_000_000)
    third = relay.session(install_id="", host_token="d", client_ip="ip")
    assert third.video_budget() == "spent"


@pytest.mark.asyncio
async def test_the_host_hears_once_that_video_runs_low_and_once_that_it_ran_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path, PODCAST_RELAY_INSTALL_MONTHLY_BYTES="400")
    session = await host_session(app, install_id="i1", host=FakeHost(body=b"x" * 60))
    told: list[dict[str, object]] = []
    async with client(app) as http:
        for _ in range(6):
            assert (await http.get("/r/tok/x")).content == b"x" * 60
            while not session.to_host.empty():
                told.append(await session.to_host.get())

    assert told == [
        {"type": "limit", "kind": "", "video": "low"},
        {"type": "limit", "kind": "", "video": "spent"},
    ]


@pytest.mark.asyncio
async def test_the_next_month_lifts_the_pause_and_tells_the_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path, PODCAST_RELAY_INSTALL_MONTHLY_BYTES="100")
    session = await host_session(app, install_id="i1")
    state = app.state.relay
    now = [1_000_000_000.0]
    state.meter.ledger.clock = lambda: now[0]
    state.meter.ledger.add("install:i1", 100)
    async with client(app) as http:
        assert (await http.get("/r/tok/x")).status_code == 503
        await asyncio.wait_for(session.to_host.get(), 1)

        now[0] += 40 * 24 * 3600
        assert (await http.get("/r/tok/x")).status_code == 200

    assert (await asyncio.wait_for(session.to_host.get(), 1)) == {
        "type": "limit",
        "kind": "",
        "video": "",
    }


@pytest.mark.asyncio
async def test_a_denied_install_s_link_shows_the_offline_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    session = await host_session(app, install_id="i1")
    await app.state.relay.unregister_tunnel("h1", expected_session=session)
    async with client(app) as http:
        res = await http.get("/r/tok/", headers=NAVIGATE)

    assert res.status_code == 503
    assert "Host offline" in res.text


@pytest.mark.asyncio
async def test_a_stream_with_no_traffic_for_the_idle_time_ends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path, PODCAST_RELAY_IDLE_SEC="0.2")
    session = await host_session(app, install_id="i1")

    async def stall(data: dict[str, Any]) -> None:
        await _ingest_http_response(
            session.pending[data["id"]],
            {
                "status": 200,
                "headers": {"Content-Type": "audio/mpeg"},
                "body_b64": "YWJj",
                "eof": False,
            },
        )

    session.websocket.send_json = stall  # type: ignore[method-assign,union-attr]
    started = time.monotonic()
    async with client(app) as http:
        with pytest.raises(RuntimeError, match="host delivery timed out"):
            await http.get("/api/review/tok/audio")

    assert time.monotonic() - started < 3
    assert session.pending == {}


@pytest.mark.asyncio
async def test_the_session_rate_paces_a_response(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    session = await host_session(app, install_id="i1")
    naps: list[float] = []

    async def record_nap(seconds: float) -> None:
        naps.append(seconds)

    meter = session.meter
    assert meter is not None
    meter.sleep = record_nap
    meter.session_bucket = ByteBucket(1000, clock=lambda: 0.0)
    await meter.pace(meter.session_bucket.burst)
    await meter.pace(2000)

    assert naps == [pytest.approx(2.0)]


@pytest.mark.asyncio
async def test_the_relay_wide_rate_is_shared_by_every_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    one = await host_session(app, install_id="i1", host_id="i1")
    two = await host_session(app, install_id="i2", host_id="i2", tokens=("tok2",))

    assert one.meter is not None and two.meter is not None
    assert one.meter.global_bucket is two.meter.global_bucket
    assert one.meter.session_bucket is not two.meter.session_bucket


@pytest.mark.asyncio
async def test_a_legacy_host_gets_one_share_and_a_small_allowance(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path, PODCAST_RELAY_LEGACY_MONTHLY_BYTES="50")
    session = await host_session(app, host_id="old-host", tokens=("a", "b"))

    assert session.meter is not None and session.meter.tier is Tier.LEGACY
    assert session.share_tokens == {"a"}
    assert app.state.relay.limit_kind(session) == "shares"
    async with client(app) as http:
        with pytest.raises(RuntimeError, match="relay byte cap reached"):
            await http.post("/r/a/x", content=b"z" * 60)
        assert (await http.get("/r/a/x")).status_code == 503

    lim = get_relay_limiters()
    gates = (lim.token_concurrent, lim.host_concurrent, lim.audio_concurrent)
    assert [gate._counts for gate in gates] == [{}, {}, {}]
    assert session.pending == {}


@pytest.mark.asyncio
async def test_legacy_hosts_behind_one_address_share_a_cap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path, PODCAST_RELAY_LEGACY_IP_MONTHLY_BYTES="50")
    await host_session(app, host_id="h1", tokens=("a",), client_ip="203.0.113.9")
    await host_session(app, host_id="h2", tokens=("b",), client_ip="203.0.113.9")
    await host_session(app, host_id="h3", tokens=("c",), client_ip="203.0.113.10")
    async with client(app) as http:
        with pytest.raises(RuntimeError, match="relay byte cap reached"):
            await http.post("/r/a/x", content=b"z" * 60)

        assert (await http.get("/r/b/x")).status_code == 503
        assert (await http.get("/r/c/x")).status_code == 200


@pytest.mark.asyncio
async def test_a_legacy_token_has_one_allowance_whatever_host_ids_it_presents(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path, PODCAST_RELAY_LEGACY_MONTHLY_BYTES="50")
    await host_session(app, host_id="h1", tokens=("a",))
    await host_session(app, host_id="h2-fresh-id", tokens=("b",))
    async with client(app) as http:
        with pytest.raises(RuntimeError, match="relay byte cap reached"):
            await http.post("/r/a/x", content=b"z" * 60)

        assert (await http.get("/r/b/x")).status_code == 503


def _legacy_hello(ws, host_id: str) -> dict[str, Any]:
    ws.send_json({"type": "hello", "host_id": host_id, "host_token": LEGACY_SECRET})
    return ws.receive_json()


def test_a_legacy_token_cannot_hold_more_than_its_tunnel_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    app = signing_relay(monkeypatch, tmp_path, PODCAST_RELAY_LEGACY_MAX_TUNNELS="2")
    http = TestClient(app)
    with (
        http.websocket_connect("/tunnel") as one,
        http.websocket_connect("/tunnel") as two,
        http.websocket_connect("/tunnel") as three,
    ):
        assert _legacy_hello(one, "a")["ok"] is True
        assert _legacy_hello(two, "b")["ok"] is True
        refused = _legacy_hello(three, "c")
        with pytest.raises(WebSocketDisconnect) as closed:
            three.receive_json()

    assert refused["type"] == "error" and "rate limit exceeded" in refused["detail"]
    assert closed.value.code == 4429


def test_a_legacy_hello_naming_a_denied_install_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    app = signing_relay(monkeypatch, tmp_path)
    app.state.relay.policy.deny = frozenset({"banned-install"})
    with TestClient(app).websocket_connect("/tunnel") as ws:
        reply = _legacy_hello(ws, "banned-install")
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()

    assert reply == {"type": "error", "detail": "lease_refused:denied"}
    assert closed.value.code == 4403


@pytest.mark.asyncio
async def test_denying_an_id_closes_a_legacy_tunnel_that_presented_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    host = FakeHost()
    await host_session(app, host_id="banned-install", host=host)

    await app.state.relay.close_denied(frozenset({"banned-install"}))

    assert host.closed == [(4403, "install denied")]


def test_ending_the_legacy_tier_refuses_a_host_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    app = signing_relay(monkeypatch, tmp_path, PODCAST_RELAY_LEGACY_TIER="0")
    with TestClient(app).websocket_connect("/tunnel") as ws:
        ws.send_json({"type": "hello", "host_id": "old", "host_token": LEGACY_SECRET})
        assert ws.receive_json() == {"type": "error", "detail": "legacy_tier_ended"}
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 4403


def test_a_relay_with_no_signing_key_has_no_caps_and_no_notice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PODCAST_RELAY_SIGNING_KEY", raising=False)
    monkeypatch.setenv("PODCAST_RELAY_HOST_TOKENS", LEGACY_SECRET)
    app = create_relay_app()
    state = app.state.relay

    async def scenario() -> tuple[int, str, set[str]]:
        host = FakeHost()
        session = TunnelSession(host_id="h1", websocket=host, host_token=LEGACY_SECRET)  # type: ignore[arg-type]
        host.session = session
        await state.register_tunnel(session)
        tokens = tuple(f"tok{n}" for n in range(8))
        rows = attach_share_claims(
            [{"token": t, "capabilities": ["view"]} for t in tokens],
            host_id="h1",
            secret=LEGACY_SECRET,
        )
        await state.update_shares("h1", rows, expected_session=session)
        async with client(app) as http:
            res = await http.get("/r/tok0/", headers=NAVIGATE)
        return res.status_code, res.text, session.share_tokens

    status, text, shares = asyncio.run(scenario())

    assert state.meter is None
    assert (status, text) == (200, PAGE.decode())
    assert len(shares) == 8


@pytest.mark.asyncio
async def test_a_guest_of_a_legacy_host_sees_the_notice_once_per_browser_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    await host_session(app, host_id="old-host")
    async with client(app) as http:
        first = await http.get("/r/tok/?t=12", headers=NAVIGATE)
        assert first.status_code == 200
        assert "This link is shared through ShareCut" in first.text
        assert "<button" in first.text and "Continue" in first.text
        assert first.headers["cache-control"] == "no-store"
        assert PAGE.decode() not in first.text

        passed = await http.post(
            "/api/relay/notice/continue", data={"next": "/r/tok/?t=12"}, headers=SAME_ORIGIN
        )
        assert passed.status_code == 303
        assert passed.headers["location"] == "/r/tok/?t=12"
        cookie = passed.headers["set-cookie"]
        assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Secure" in cookie
        assert "Max-Age" not in cookie and "expires" not in cookie.lower()

        second = await http.get("/r/tok/?t=12", headers=NAVIGATE)

    assert second.text == PAGE.decode()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "headers"),
    [
        ("GET", "/r/tok/assets/app.js", {"sec-fetch-mode": "no-cors", "sec-fetch-dest": "script"}),
        ("GET", "/r/tok/", {"sec-fetch-mode": "navigate", "sec-fetch-dest": "iframe"}),
        ("GET", "/r/tok/", {"sec-fetch-mode": "cors", "sec-fetch-dest": "empty"}),
        ("POST", "/r/tok/", NAVIGATE),
        ("GET", "/r/tok/", {"accept": "audio/mpeg"}),
    ],
)
async def test_only_a_top_level_page_navigation_gets_the_notice(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    method: str,
    path: str,
    headers: dict[str, str],
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    session = await host_session(app, host_id="old-host")
    session.capabilities["tok"] = ["view", "mcp"]
    async with client(app) as http:
        res = await http.request(method, path, headers=headers)

    assert "shared through ShareCut" not in res.text


NEW_PAGE_PATHS = [
    "/api/review/tok/",
    "/api/review/tok/daw/export/archive?x=1",
    "/api/rec/tok/state",
    "/mcp/tok",
    "/mcp/tok/x",
]


async def legacy_session(app: FastAPI, host: FakeHost | None = None) -> TunnelSession:
    session = await host_session(app, host_id="old-host", host=host)
    session.capabilities["tok"] = ["view", "mcp"]
    return session


@pytest.mark.asyncio
@pytest.mark.parametrize("path", NEW_PAGE_PATHS)
async def test_html_from_a_legacy_host_at_an_api_or_mcp_path_gets_the_notice_then_continues(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, path: str
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    session = await legacy_session(app)
    async with client(app) as http:
        first = await http.get(path, headers=NAVIGATE)
        assert "This link is shared through ShareCut" in first.text
        assert f'name="next" value="{path}"' in first.text
        assert PAGE.decode() not in first.text
        assert session.pending == {}

        passed = await http.post(
            "/api/relay/notice/continue", data={"next": path}, headers=SAME_ORIGIN
        )
        assert passed.status_code == 303
        assert passed.headers["location"] == path

        second = await http.get(path, headers=NAVIGATE)

    assert second.text == PAGE.decode()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/review/tok/", "/mcp/tok"])
@pytest.mark.parametrize(
    "type_key", ["Content-Type", "content-type", "Content-type", "CONTENT-TYPE"]
)
@pytest.mark.parametrize(
    "content_type",
    ["text/html", "text/html; charset=utf-8", "TEXT/HTML", "  text/html ;charset=x"],
)
async def test_html_is_recognised_whatever_the_case_or_shape_of_the_host_s_content_type(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, path: str, type_key: str, content_type: str
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    await legacy_session(app, FakeHost(content_type=content_type, type_key=type_key))
    async with client(app) as http:
        res = await http.get(path, headers=NAVIGATE)

    assert "This link is shared through ShareCut" in res.text
    assert PAGE.decode() not in res.text


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [404, 500])
async def test_a_host_s_html_error_page_is_replaced_by_the_notice_too(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, status: int
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    await legacy_session(app, FakeHost(status=status))
    async with client(app) as http:
        res = await http.get("/api/review/tok/", headers=NAVIGATE)

    assert "This link is shared through ShareCut" in res.text
    assert PAGE.decode() not in res.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "status"),
    [("/api/review/tok/", 429), ("/api/rec/tok/state", 429), ("/mcp/tok", 429), ("/r/tok/", 200)],
)
async def test_only_a_link_page_s_notice_is_shown_to_a_rate_limited_guest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, path: str, status: int
) -> None:
    from podcast_mcp.util.rate_limit import RateLimitDecision

    monkeypatch.setattr(
        "podcast_relay.routes.proxy.check_proxy_rpm",
        lambda **_: RateLimitDecision(allowed=False, bucket="relay_token", retry_after_sec=1),
    )
    app = signing_relay(monkeypatch, tmp_path)
    await legacy_session(app)
    async with client(app) as http:
        res = await http.get(path, headers=NAVIGATE)

    assert res.status_code == status
    assert ("shared through ShareCut" in res.text) is (status == 200)


@pytest.mark.asyncio
@pytest.mark.parametrize("html_page", [True, False])
async def test_the_notice_decision_leaves_no_concurrency_slot_held(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, html_page: bool
) -> None:
    from podcast_relay.limits import get_relay_limiters, reset_relay_limiters_for_tests

    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "1")
    reset_relay_limiters_for_tests()
    app = signing_relay(monkeypatch, tmp_path)
    host = FakeHost() if html_page else FakeHost(body=b"PK", content_type="application/zip")
    await legacy_session(app, host)
    try:
        async with client(app) as http:
            res = await http.get("/api/review/tok/daw/export/archive", headers=NAVIGATE)
        limiters = get_relay_limiters()
        assert ("shared through ShareCut" in res.text) is html_page
        assert limiters.token_concurrent._counts == {}
        assert limiters.host_concurrent._counts == {}
    finally:
        reset_relay_limiters_for_tests()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/review/tok/", "/api/rec/tok/state", "/mcp/tok"])
@pytest.mark.parametrize(
    "content_type",
    [
        "text/plain",
        "text/csv; charset=utf-8",
        "text/xml",
        # A host that sends two Content-Type values reaches the relay joined into one string.
        "text/html, application/zip",
    ],
)
async def test_only_text_html_is_replaced_by_the_notice(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, path: str, content_type: str
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    await legacy_session(app, FakeHost(body=b"a,b", content_type=content_type))
    async with client(app) as http:
        res = await http.get(path, headers=NAVIGATE)

    assert res.content == b"a,b"


@pytest.mark.asyncio
async def test_the_notice_path_releases_each_concurrency_gate_exactly_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from podcast_mcp.util.rate_limit import ConcurrencyGate
    from podcast_relay.limits import reset_relay_limiters_for_tests

    exits: list[str] = []
    real_exit = ConcurrencyGate.exit

    def counting_exit(self: ConcurrencyGate, key: str) -> None:
        exits.append(key)
        real_exit(self, key)

    monkeypatch.setattr(ConcurrencyGate, "exit", counting_exit)
    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "1")
    reset_relay_limiters_for_tests()
    app = signing_relay(monkeypatch, tmp_path)
    await legacy_session(app)
    try:
        async with client(app) as http:
            res = await http.get("/api/review/tok/", headers=NAVIGATE)
    finally:
        reset_relay_limiters_for_tests()

    assert "shared through ShareCut" in res.text
    # One entry each in the token and the host gate, so a second release would add two more.
    assert sorted(exits) == ["host-token:old-host", "tok"]


@pytest.mark.asyncio
async def test_a_percent_encoded_non_ascii_file_name_round_trips_through_the_notice(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Browsers send the path percent-encoded, and the notice keeps it that way.

    A client that puts raw UTF-8 bytes in the request line is not covered: the raw path is
    decoded as latin-1 for the form field, so such a name would not round trip.
    """
    app = signing_relay(monkeypatch, tmp_path)
    await legacy_session(app)
    target = "/api/review/tok/daw/export/files/caf%C3%A9.mp3"
    async with client(app) as http:
        first = await http.get(target, headers=NAVIGATE)
        field = re.search(r'name="next" value="([^"]*)"', first.text)
        assert field is not None
        passed = await http.post(
            "/api/relay/notice/continue",
            data={"next": html.unescape(field.group(1))},
            headers=SAME_ORIGIN,
        )

    assert field.group(1) == target
    assert passed.headers["location"] == target


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target", "status"),
    [
        ("/api/review/tok/x?next=//evil.test/", 303),
        ("/mcp/tok?u=http://a.test//b", 303),
        ("/api/review/tok//x?q=1", 404),
        ("/api/rec//tok/state", 404),
    ],
)
async def test_continue_checks_double_slashes_in_the_path_but_not_the_query(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, target: str, status: int
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    async with client(app) as http:
        res = await http.post(
            "/api/relay/notice/continue", data={"next": target}, headers=SAME_ORIGIN
        )

    assert res.status_code == status
    if status == 303:
        assert res.headers["location"] == target


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/r/tok/", "/rec/tok/"])
async def test_a_link_page_notice_is_shown_without_asking_the_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, path: str
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    host = FakeHost()
    await legacy_session(app, host)
    async with client(app) as http:
        res = await http.get(path, headers=NAVIGATE)

    assert "shared through ShareCut" in res.text
    assert host.sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("path", NEW_PAGE_PATHS)
@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        ("audio/mpeg", b"ID3-audio"),
        ("application/zip", b"PK-zip"),
        ("application/json", b'{"ok": true}'),
        ("application/octet-stream", b"bytes"),
    ],
)
async def test_a_download_or_json_at_an_api_or_mcp_path_streams_through_without_the_cookie(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    path: str,
    content_type: str,
    body: bytes,
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    await legacy_session(app, FakeHost(body=body, content_type=content_type))
    async with client(app) as http:
        res = await http.get(path, headers=NAVIGATE)

    assert res.content == body
    assert "set-cookie" not in res.headers


@pytest.mark.asyncio
@pytest.mark.parametrize("path", NEW_PAGE_PATHS)
@pytest.mark.parametrize(
    ("method", "headers"),
    [
        ("GET", {"sec-fetch-mode": "cors", "sec-fetch-dest": "empty"}),
        ("GET", {"sec-fetch-mode": "navigate", "sec-fetch-dest": "iframe"}),
        ("GET", {"sec-fetch-mode": "no-cors", "sec-fetch-dest": "audio"}),
        ("POST", NAVIGATE),
        ("HEAD", NAVIGATE),
        ("GET", {"accept": "application/json"}),
    ],
)
async def test_html_at_an_api_or_mcp_path_is_not_gated_for_a_non_navigation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    path: str,
    method: str,
    headers: dict[str, str],
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    await legacy_session(app)
    async with client(app) as http:
        res = await http.request(method, path, headers=headers)

    assert "shared through ShareCut" not in res.text
    if method != "HEAD":
        assert res.text == PAGE.decode()


@pytest.mark.asyncio
async def test_an_api_page_is_judged_by_accept_when_the_browser_sends_no_fetch_metadata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    await legacy_session(app)
    async with client(app) as http:
        page = await http.get("/api/review/tok/", headers={"accept": "text/html,*/*;q=0.8"})

    assert "shared through ShareCut" in page.text


@pytest.mark.asyncio
async def test_the_notice_return_path_keeps_the_encoded_form_of_a_file_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    await legacy_session(app)
    target = "/api/review/tok/daw/export/files/100%25%20a%2Fb.mp3?x=1"
    async with client(app) as http:
        first = await http.get(target, headers=NAVIGATE)
        field = re.search(r'name="next" value="([^"]*)"', first.text)
        assert field is not None
        passed = await http.post(
            "/api/relay/notice/continue",
            data={"next": html.unescape(field.group(1))},
            headers=SAME_ORIGIN,
        )

    assert 'value="/api/review/tok/daw/export/files/100%25%20a%2Fb.mp3?x=1"' in first.text
    assert passed.status_code == 303
    assert passed.headers["location"] == target


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "target",
    [
        "/api/review/../x",
        "/api/review/%2e%2e/x",
        "/mcp//x",
        "/mcp/\\x",
        "/api/rec/x\n",
        "/api/review",
        "/api/relay/x",
        "/mcpx/",
        "/mcp",
        "/api/recfoo/x",
    ],
)
async def test_continue_refuses_traversal_and_near_misses_of_the_api_prefixes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, target: str
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    async with client(app) as http:
        res = await http.post(
            "/api/relay/notice/continue", data={"next": target}, headers=SAME_ORIGIN
        )

    assert res.status_code == 404
    assert "set-cookie" not in res.headers


@pytest.mark.asyncio
@pytest.mark.parametrize("path", NEW_PAGE_PATHS)
async def test_an_enrolled_install_s_guests_never_see_the_notice_on_api_or_mcp_pages(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, path: str
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    session = await host_session(app, install_id="i1")
    session.capabilities["tok"] = ["view", "mcp"]
    async with client(app) as http:
        res = await http.get(path, headers=NAVIGATE)

    assert res.text == PAGE.decode()


@pytest.mark.asyncio
async def test_the_cookie_from_a_link_page_lets_an_api_page_navigation_through(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    session = await host_session(app, host_id="old-host")
    session.capabilities["tok"] = ["view", "mcp"]
    async with client(app) as http:
        await http.post("/api/relay/notice/continue", data={"next": "/r/tok/"}, headers=SAME_ORIGIN)
        res = await http.get("/api/review/tok/", headers=NAVIGATE)

    assert res.text == PAGE.decode()


@pytest.mark.asyncio
async def test_a_browser_without_fetch_metadata_is_judged_by_accept(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    await host_session(app, host_id="old-host")
    async with client(app) as http:
        page = await http.get("/rec/tok/", headers={"accept": "text/html,*/*;q=0.8"})

    assert "shared through ShareCut" in page.text


@pytest.mark.asyncio
async def test_an_enrolled_install_s_guests_never_see_the_notice(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    await host_session(app, install_id="i1")
    async with client(app) as http:
        res = await http.get("/r/tok/", headers=NAVIGATE)

    assert res.text == PAGE.decode()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "target",
    [
        "https://evil.test/",
        "//evil.test/r/x",
        "/other",
        "/r//evil.test",
        "/r/x\\y",
        "/r/x\n",
        "",
        "/r/../../healthz",
        "/r/..%2F..%2Fhealthz",
        "/r/./x",
        "/rec/%2e%2e/api",
        "/r/%2E/x",
    ],
)
async def test_continue_only_returns_to_a_link_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, target: str
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    async with client(app) as http:
        res = await http.post(
            "/api/relay/notice/continue", data={"next": target}, headers=SAME_ORIGIN
        )

    assert res.status_code == 404
    assert "set-cookie" not in res.headers


@pytest.mark.asyncio
async def test_continue_still_returns_to_a_normal_link_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    async with client(app) as http:
        res = await http.post(
            "/api/relay/notice/continue", data={"next": "/r/tok/?t=12"}, headers=SAME_ORIGIN
        )

    assert res.status_code == 303
    assert res.headers["location"] == "/r/tok/?t=12"


@pytest.mark.asyncio
async def test_continue_still_reads_next_from_the_query_for_pages_already_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    async with client(app) as http:
        # A browser posting an old page's empty form still sends the form content type.
        res = await http.post(
            "/api/relay/notice/continue?next=%2Fr%2Ftok%2F%3Ft%3D12",
            content=b"",
            headers={**SAME_ORIGIN, "content-type": "application/x-www-form-urlencoded"},
        )
        body_wins = await http.post(
            "/api/relay/notice/continue?next=%2Fr%2Fold%2F",
            data={"next": "/r/new/"},
            headers=SAME_ORIGIN,
        )
        bad_query_is_still_checked = await http.post(
            "/api/relay/notice/continue?next=https%3A%2F%2Fevil.test%2F",
            content=b"",
            headers={**SAME_ORIGIN, "content-type": "application/x-www-form-urlencoded"},
        )

    assert (res.status_code, res.headers["location"]) == (303, "/r/tok/?t=12")
    assert body_wins.headers["location"] == "/r/new/"
    assert bad_query_is_still_checked.status_code == 404


@pytest.mark.asyncio
async def test_continue_with_no_next_anywhere_is_not_found(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    async with client(app) as http:
        res = await http.post("/api/relay/notice/continue", data={"x": "1"}, headers=SAME_ORIGIN)

    assert res.status_code == 404
    assert "set-cookie" not in res.headers


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content_type", ["application/json", "text/plain", "multipart/form-data; boundary=x"]
)
async def test_continue_refuses_a_body_that_is_not_a_url_encoded_form(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, content_type: str
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    async with client(app) as http:
        res = await http.post(
            "/api/relay/notice/continue",
            content=b"next=%2Fr%2Ftok%2F",
            headers={**SAME_ORIGIN, "content-type": content_type},
        )

    assert res.status_code == 415
    assert "set-cookie" not in res.headers


@pytest.mark.asyncio
async def test_continue_refuses_an_oversize_body(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    async with client(app) as http:
        res = await http.post(
            "/api/relay/notice/continue",
            data={"next": "/r/tok/", "pad": "x" * 5000},
            headers=SAME_ORIGIN,
        )

    assert res.status_code == 413
    assert "set-cookie" not in res.headers


def _continue_request(
    *, body: bytes = b"", headers: dict[str, str] | None = None, client: tuple[str, int] | None
) -> Any:
    from fastapi import Request

    sent = False

    async def receive() -> dict[str, Any]:
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    merged = {"sec-fetch-site": "same-origin", **(headers or {})}
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/relay/notice/continue",
            "query_string": b"",
            "headers": [(k.encode(), v.encode()) for k, v in merged.items()],
            "scheme": "https",
            "server": ("relay.test", 443),
            "client": client,
        },
        receive,
    )


@pytest.mark.asyncio
async def test_continue_caps_a_streamed_body_that_declares_no_length(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)

    async def chunks() -> Any:
        for _ in range(6):
            yield b"pad=" + b"x" * 1000 + b"&"

    async with client(app) as http:
        res = await http.post(
            "/api/relay/notice/continue",
            content=chunks(),
            headers={**SAME_ORIGIN, "content-type": "application/x-www-form-urlencoded"},
        )

    assert "content-length" not in res.request.headers
    assert res.status_code == 413
    assert res.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_continue_answers_a_client_that_hangs_up_mid_body_with_400() -> None:
    from podcast_relay.notice import continue_response

    request = _continue_request(
        body=b"",
        headers={"content-type": "application/x-www-form-urlencoded", "content-length": "100"},
        client=("203.0.113.9", 1),
    )
    # The first receive() yields an empty body chunk flagged as more to come, then a disconnect.
    calls = iter(
        [
            {"type": "http.request", "body": b"nex", "more_body": True},
            {"type": "http.disconnect"},
        ]
    )

    async def receive() -> dict[str, Any]:
        return next(calls)

    request = type(request)(request.scope, receive)
    res = await continue_response(request)

    assert res.status_code == 400
    assert res.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_continue_without_a_client_address_shares_one_unknown_bucket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from podcast_relay.notice import continue_response

    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "1")
    monkeypatch.setenv("PODCAST_RELAY_NOTICE_CONTINUE_BURST", "1")
    headers = {"content-type": "application/x-www-form-urlencoded"}
    first = await continue_response(
        _continue_request(body=b"next=%2Fr%2Ftok%2F", headers=headers, client=None)
    )
    second = await continue_response(
        _continue_request(body=b"next=%2Fr%2Ftok%2F", headers=headers, client=None)
    )

    assert (first.status_code, second.status_code) == (303, 429)


@pytest.mark.asyncio
async def test_an_old_page_post_with_no_content_type_is_refused_with_415(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    async with client(app) as http:
        res = await http.post("/api/relay/notice/continue?next=%2Fr%2Ftok%2F", headers=SAME_ORIGIN)

    assert res.status_code == 415
    assert res.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_every_continue_refusal_is_not_cacheable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    form = {"content-type": "application/x-www-form-urlencoded"}
    async with client(app) as http:
        forbidden = await http.post("/api/relay/notice/continue", data={"next": "/r/x/"})
        missing = await http.post(
            "/api/relay/notice/continue", data={"next": "/other"}, headers=SAME_ORIGIN
        )
        blank = await http.post(
            "/api/relay/notice/continue?next=%2Fr%2Ftok%2F",
            content=b"next=",
            headers={**SAME_ORIGIN, **form},
        )

    assert (forbidden.status_code, missing.status_code, blank.status_code) == (403, 404, 404)
    for res in (forbidden, missing, blank):
        assert res.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_continue_takes_the_first_next_value_of_the_body(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    async with client(app) as http:
        res = await http.post(
            "/api/relay/notice/continue",
            content=b"next=%2Fr%2Ffirst%2F&next=https%3A%2F%2Fevil.test%2F",
            headers={**SAME_ORIGIN, "content-type": "application/x-www-form-urlencoded"},
        )

    assert res.headers["location"] == "/r/first/"


@pytest.mark.asyncio
async def test_continue_is_rate_limited_per_client_ip_after_the_same_origin_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(
        monkeypatch,
        tmp_path,
        PODCAST_RELAY_NOTICE_CONTINUE_BURST="2",
        PODCAST_RELAY_NOTICE_CONTINUE_RPM="0.01",
        PODCAST_RELAY_RATE_LIMIT="1",
    )
    form = {"next": "/r/tok/"}

    def from_ip(ip: str) -> AsyncClient:
        return AsyncClient(
            transport=ASGITransport(app=app, client=(ip, 1234)), base_url="https://relay.test"
        )

    async with from_ip("203.0.113.7") as http:
        for _ in range(2):
            assert (
                await http.post("/api/relay/notice/continue", data=form, headers=SAME_ORIGIN)
            ).status_code == 303
        # A cross-site POST is refused before the limiter, so it spends no token.
        cross = await http.post(
            "/api/relay/notice/continue", data=form, headers={"sec-fetch-site": "cross-site"}
        )
        refused = await http.post("/api/relay/notice/continue", data=form, headers=SAME_ORIGIN)
        bad_form_is_refused_before_parsing = await http.post(
            "/api/relay/notice/continue",
            content=b"{}",
            headers={**SAME_ORIGIN, "content-type": "application/json"},
        )
    async with from_ip("203.0.113.8") as other:
        elsewhere = await other.post("/api/relay/notice/continue", data=form, headers=SAME_ORIGIN)

    assert cross.status_code == 403
    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) >= 1
    assert refused.headers["cache-control"] == "no-store"
    assert "text/html" in refused.headers["content-type"]
    assert "Too many attempts" in refused.text
    assert "few seconds" in refused.text and "minute" not in refused.text
    assert "set-cookie" not in refused.headers
    assert bad_form_is_refused_before_parsing.status_code == 429
    assert elsewhere.status_code == 303


@pytest.mark.asyncio
async def test_the_continue_limit_follows_the_relay_rate_limit_switch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(
        monkeypatch,
        tmp_path,
        PODCAST_RELAY_NOTICE_CONTINUE_BURST="1",
        PODCAST_RELAY_RATE_LIMIT="0",
    )
    async with client(app) as http:
        statuses = [
            (
                await http.post(
                    "/api/relay/notice/continue", data={"next": "/r/tok/"}, headers=SAME_ORIGIN
                )
            ).status_code
            for _ in range(3)
        ]

    assert statuses == [303, 303, 303]


def test_the_notice_form_posts_next_in_a_hidden_field_not_the_query() -> None:
    from fastapi import Request

    from podcast_relay.notice import notice_response

    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/r/tok/",
            "query_string": b"t=12&a=%22x",
            "headers": [],
            "scheme": "https",
            "server": ("relay.test", 443),
        }
    )
    text = bytes(notice_response(request).body).decode()

    assert 'action="/api/relay/notice/continue"' in text
    assert '<input type="hidden" name="next" value="/r/tok/?t=12&amp;a=%22x">' in text


def test_the_notice_form_escapes_a_quote_in_the_path_so_it_cannot_leave_the_attribute() -> None:
    from fastapi import Request

    from podcast_relay.notice import notice_response

    # ASGI hands the app the percent-decoded path, so a quote arrives raw.
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": '/r/a"onfocus=alert(1) autofocus x="/',
            "query_string": b"",
            "headers": [],
            "scheme": "https",
            "server": ("relay.test", 443),
        }
    )
    text = bytes(notice_response(request).body).decode()

    assert 'value="/r/a&quot;onfocus=alert(1) autofocus x=&quot;/"' in text
    assert 'a"onfocus' not in text


def test_the_relay_form_path_needs_no_multipart_package() -> None:
    import podcast_relay.notice as notice
    import podcast_relay.routes.proxy as proxy

    for module in (notice, proxy):
        source = Path(module.__file__ or "").read_text(encoding="utf-8")
        assert "multipart" not in source
        assert "request.form" not in source


@pytest.mark.asyncio
async def test_a_relay_with_no_signing_key_has_no_continue_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PODCAST_RELAY_SIGNING_KEY", raising=False)
    monkeypatch.setenv("PODCAST_RELAY_HOST_TOKENS", LEGACY_SECRET)
    async with client(create_relay_app()) as http:
        res = await http.post(
            "/api/relay/notice/continue", data={"next": "/r/x"}, headers=SAME_ORIGIN
        )

    assert res.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers",
    [
        {"sec-fetch-site": "cross-site"},
        {"sec-fetch-site": "same-site"},
        {"sec-fetch-site": "none"},
        {"origin": "https://evil.test"},
        {"origin": "null"},
        {},
    ],
)
async def test_another_site_cannot_post_the_continue_cookie_onto_a_visitor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, headers: dict[str, str]
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    async with client(app) as http:
        res = await http.post(
            "/api/relay/notice/continue", data={"next": "/r/tok/"}, headers=headers
        )

    assert res.status_code == 403
    assert "set-cookie" not in res.headers


@pytest.mark.asyncio
async def test_a_browser_that_sends_only_origin_may_continue_from_the_same_origin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    async with client(app) as http:
        res = await http.post(
            "/api/relay/notice/continue",
            data={"next": "/r/tok/"},
            headers={"origin": "https://relay.test"},
        )

    assert res.status_code == 303


def test_the_notice_page_follows_the_brand_page_and_the_copy_rules() -> None:
    from fastapi import Request

    from podcast_relay.notice import notice_response

    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/r/tok/",
            "query_string": b"",
            "headers": [],
            "scheme": "https",
            "server": ("relay.test", 443),
        }
    )
    text = bytes(notice_response(request).body).decode()

    assert "var(--color-accent-solid)" in text and "--color-bg-canvas" in text
    assert '<html lang="en">' in text
    assert '<meta name="viewport" content="width=device-width, initial-scale=1"/>' in text
    assert "min-block-size: var(--tap-comfortable)" in text
    assert "--tap-comfortable: 2.75rem" in text
    assert not any(word in visible_text(text) for word in ("tunnel", "relay", "lease", "token"))
    assert "\u2014" not in visible_text(text)


@contextlib.contextmanager
def _live_legacy_tunnel(base: str, token: str) -> Iterator[ClientConnection]:
    """A legacy-tier host on a live relay, advertising one view share."""
    with ws_connect(f"{base}/tunnel", open_timeout=5, close_timeout=5) as tunnel:
        tunnel.send(json.dumps({"type": "hello", "host_token": LEGACY_SECRET, "host_id": "old"}))
        assert json.loads(tunnel.recv(timeout=5))["ok"] is True
        shares = attach_share_claims(
            [{"token": token, "capabilities": ["view"]}], host_id="old", secret=LEGACY_SECRET
        )
        tunnel.send(json.dumps({"type": "register", "shares": shares}))
        assert json.loads(tunnel.recv(timeout=5))["ok"] is True
        yield tunnel


def test_a_guest_socket_with_no_traffic_is_closed_at_the_idle_time(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path, PODCAST_RELAY_IDLE_SEC="0.3")
    with live_relay(monkeypatch, host_token=LEGACY_SECRET, app=app) as base:
        with (
            _live_legacy_tunnel(base, "gtok") as tunnel,
            ws_connect(f"{base}/api/review/gtok/daw/ws", open_timeout=5) as guest,
        ):
            opened = json.loads(tunnel.recv(timeout=5))
            assert opened["type"] == "ws_open"
            started = time.monotonic()
            with pytest.raises(ConnectionClosed) as closed:
                guest.recv(timeout=5)

    assert closed.value.rcvd is not None
    assert (closed.value.rcvd.code, closed.value.rcvd.reason) == (1001, "idle")
    assert time.monotonic() - started < 3


def test_a_guest_socket_counts_both_directions_and_closes_when_the_month_is_used(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path, PODCAST_RELAY_LEGACY_MONTHLY_BYTES="50")
    with live_relay(monkeypatch, host_token=LEGACY_SECRET, app=app) as base:
        with _live_legacy_tunnel(base, "gtok") as tunnel:
            with ws_connect(f"{base}/api/review/gtok/daw/ws", open_timeout=5) as guest:
                stream_id = json.loads(tunnel.recv(timeout=5))["id"]
                tunnel.send(json.dumps({"type": "ws_data", "id": stream_id, "text": "h" * 30}))
                assert guest.recv(timeout=5) == "h" * 30
                guest.send("g" * 30)
                assert json.loads(tunnel.recv(timeout=5))["type"] in ("ws_data", "limit")
                with pytest.raises(ConnectionClosed) as closed:
                    guest.recv(timeout=5)
            assert closed.value.rcvd is not None and closed.value.rcvd.code == 1013

            with pytest.raises(ConnectionClosed) as refused:
                with ws_connect(f"{base}/api/review/gtok/daw/ws", open_timeout=5) as again:
                    again.recv(timeout=5)

    assert refused.value.rcvd is not None
    assert (refused.value.rcvd.code, refused.value.rcvd.reason) == (1013, "sharing paused")


def _register(ws, host_id: str, secret: str, *tokens: str) -> dict[str, Any]:
    rows = attach_share_claims(
        [{"token": t, "capabilities": ["view", "play"]} for t in tokens],
        host_id=host_id,
        secret=secret,
    )
    ws.send(json.dumps({"type": "register", "shares": rows}))
    return json.loads(ws.recv(timeout=5))


def _hello(ws, **hello: str) -> None:
    ws.send(json.dumps({"type": "hello", **hello}))
    assert json.loads(ws.recv(timeout=5))["ok"] is True


def _answer(ws, *frames: bytes, status: int = 200, headers: dict[str, str] | None = None) -> None:
    """Answer the next ``http`` request on this tunnel with *frames*."""
    while (request := json.loads(ws.recv(timeout=5)))["type"] != "http":
        pass
    for index, frame in enumerate(frames):
        ws.send(
            json.dumps(
                {
                    "type": "http_response",
                    "id": request["id"],
                    "status": status,
                    "headers": headers or {},
                    "body_b64": base64.b64encode(frame).decode(),
                    "eof": index == len(frames) - 1,
                }
            )
        )


@pytest.mark.parametrize(
    ("status", "headers"),
    [
        (206, {"content-range": "bytes 0-2999/3000", "content-length": "3000"}),
        (200, {"content-length": "3000"}),
        (200, {}),
    ],
    ids=["partial", "with-length", "no-length"],
)
def test_a_response_ended_by_the_monthly_cap_is_incomplete_and_logs_one_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, status: int, headers: dict[str, str]
) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    enable_enrollment(
        monkeypatch,
        tmp_path,
        PODCAST_RELAY_HOST_TOKENS=LEGACY_SECRET,
        PODCAST_RELAY_LEGACY_MONTHLY_BYTES="1500",
        PODCAST_RELAY_HOST="127.0.0.1",
        PODCAST_RELAY_PORT=str(port),
    )

    def healthy() -> bool:
        with contextlib.suppress(httpx.TransportError):
            return httpx.get(f"http://127.0.0.1:{port}/healthz").status_code == 200
        return False

    token = "fake-share-token"
    log_path = tmp_path / "relay.log"
    with log_path.open("w") as log_file:
        relay = subprocess.Popen(
            [sys.executable, "-m", "podcast_relay.app"], stdout=log_file, stderr=subprocess.STDOUT
        )
    try:
        assert wait_for(healthy, timeout=30), log_path.read_text()
        with ws_connect(f"ws://127.0.0.1:{port}/tunnel") as host, ThreadPoolExecutor(1) as guest:
            _hello(host, host_id="h1", host_token=LEGACY_SECRET)
            _register(host, "h1", LEGACY_SECRET, token)
            reply = guest.submit(httpx.get, f"http://127.0.0.1:{port}/r/{token}/audio", timeout=10)
            _answer(host, *[b"x" * 1000] * 3, status=status, headers=headers)

            with pytest.raises(httpx.RemoteProtocolError):
                reply.result(timeout=10)
    finally:
        relay.terminate()
        relay.wait(timeout=10)
    log_text = log_path.read_text()
    assert token not in log_text
    assert "Traceback" not in log_text and "Exception in ASGI" not in log_text, log_text
    assert [line for line in log_text.splitlines() if line.startswith(("WARNING", "ERROR"))] == [
        "WARNING:  relay byte cap reached; response ended early"
    ], log_text


def test_an_enrolled_host_and_a_host_token_host_with_one_host_id_route_separately(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from tests.relay_enroll import enroll_body

    app = signing_relay(monkeypatch, tmp_path)
    with live_relay(monkeypatch, host_token=LEGACY_SECRET, app=app) as base:
        http = f"http{base[2:]}"
        grant = httpx.post(f"{http}/api/relay/enroll", json=enroll_body()).json()
        host_id = grant["install_id"]
        with ws_connect(f"{base}/tunnel") as other, ThreadPoolExecutor(1) as guest:

            def served_by(ws, token: str) -> str:
                reply = guest.submit(httpx.get, f"{http}/r/{token}/x", timeout=10)
                _answer(ws, token.encode())
                return reply.result(timeout=10).text

            with ws_connect(f"{base}/tunnel") as enrolled:
                _hello(enrolled, host_id=host_id, lease=grant["lease"])
                _register(enrolled, host_id, grant["claim_key"], "tok")
                _hello(other, host_id=host_id, host_token=LEGACY_SECRET)
                ack = _register(other, host_id, LEGACY_SECRET, "tok", "own")

                assert ack["share_count"] == 1
                assert served_by(enrolled, "tok") == "tok"
                assert served_by(other, "own") == "own"

            assert wait_for(lambda: httpx.get(f"{http}/healthz").json()["tunnels"] == 1)
            assert _register(other, host_id, LEGACY_SECRET, "tok", "own")["share_count"] == 1
            assert httpx.get(f"{http}/r/tok/x").status_code == 503
            assert served_by(other, "own") == "own"


def test_a_host_token_tunnel_that_disconnects_leaves_no_route(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    with live_relay(monkeypatch, host_token=LEGACY_SECRET, app=app) as base:
        http = f"http{base[2:]}"
        with ws_connect(f"{base}/tunnel") as host:
            _hello(host, host_id="h1", host_token=LEGACY_SECRET)
            _register(host, "h1", LEGACY_SECRET, "tok")
            assert httpx.get(f"{http}/healthz").json()["tunnels"] == 1

        assert wait_for(lambda: httpx.get(f"{http}/healthz").json()["tunnels"] == 0)
