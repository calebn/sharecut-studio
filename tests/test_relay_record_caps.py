"""A guest's recording reaches the host whatever the relay's usage caps say."""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from tests.polling import wait_for
from tests.relay_enroll import enable_enrollment, enroll_body
from tests.relay_live import live_relay
from tests.test_relay_caps import PAGE, client, host_session, signing_relay
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import ClientConnection
from websockets.sync.client import connect as ws_connect

from podcast_mcp.config.runtime import RelayConfig
from podcast_mcp.gui.server import create_app
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import CAP_JOIN, CAP_MONITOR, CAP_RECOVER, ShareService
from podcast_mcp.services.collaboration.enrollment import Enrollment, LeaseStore
from podcast_mcp.services.collaboration.tunnel import TunnelClient
from podcast_mcp.services.record import (
    RecordCommand,
    RecordSessionService,
    leave_grace,
)
from podcast_mcp.services.record.service import (
    next_record_client_seq,
    reset_record_runtime_for_tests,
)
from podcast_mcp.services.record.upload_params import sha256_hex
from podcast_mcp.util.relay_protocol.share_claims import attach_share_claims
from podcast_mcp.util.wav import pcm_wav_header
from podcast_relay.app import create_relay_app
from podcast_relay.limits import reset_relay_limiters_for_tests
from podcast_relay.recording import can_record
from podcast_relay.state import TunnelSession

CAP = 1000
# Before conftest runs every reconnect hold inline.
_REAL_SCHEDULE_LEAVE = leave_grace._schedule_leave


@contextlib.contextmanager
def _live_gui() -> Iterator[str]:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        wait_for(lambda: server.started)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)


@contextlib.contextmanager
def _tunnel(client: TunnelClient) -> Iterator[None]:
    stop = threading.Event()

    async def run_until_stopped() -> None:
        running = asyncio.create_task(client.run())
        await asyncio.to_thread(stop.wait)
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)

    thread = threading.Thread(target=asyncio.run, args=(run_until_stopped(),), daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=10)


def _host_command(service: RecordSessionService, command: str, now: int) -> None:
    service.submit(
        RecordCommand.parse(
            command_type=command,
            payload={},
            client_id="host",
            role="host",
            participant_id="p_host",
            client_seq=next_record_client_seq(),
        ),
        now_wall_ms=now,
    )


def _guest_command(socket_, command: str, payload: dict[str, object], seq: int) -> None:
    socket_.send(
        json.dumps(
            {"type": "Record", "command_type": command, "payload": payload, "client_seq": seq}
        )
    )


def _until_frame(socket_, wanted) -> dict:
    for _ in range(40):
        frame = json.loads(socket_.recv(timeout=10))
        if wanted(frame):
            return frame
    raise AssertionError("expected frame not received")


def test_a_take_recorded_past_the_monthly_cap_lands_on_the_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, minimal_project: Path
) -> None:
    reset_record_runtime_for_tests()
    enable_enrollment(monkeypatch, tmp_path, PODCAST_RELAY_INSTALL_MONTHLY_BYTES=str(CAP))
    app = create_relay_app()
    workspace = ProjectWorkspace.open(minimal_project)
    room = ShareService(workspace).create_record_room()
    token = room["guest"]["token"]
    ledger = app.state.relay.meter.ledger

    with live_relay(monkeypatch, app=app) as ws_base, _live_gui() as gui:
        public = ws_base.replace("ws://", "http://")
        config = RelayConfig(
            relay_url=f"{ws_base}/tunnel",
            host_token="",
            public_base_url=public,
            host_id="local-host-id",
            local_gui_url=gui,
        )
        enrollment = Enrollment(config, store=LeaseStore(tmp_path / "lease.json"), build="0.1.6")
        client = TunnelClient(config, minimal_project, enrollment=enrollment)
        with _tunnel(client), httpx.Client(base_url=public, timeout=15) as http:
            wait_for(lambda: app.state.relay.tunnel_for_token(token) is not None)
            key = app.state.relay.tunnel_for_token(token).meter.budgets[0][0]
            ledger.add(key, CAP)

            page = http.get(f"/rec/{token}")
            assert "paused for now" not in page.text
            assert http.get(f"/api/rec/{token}/bootstrap").status_code == 200

            service = RecordSessionService(workspace.project, session_id=room["session_id"])
            service.join(role="host", display_name="Host", client_id="host", connection_id="h1")
            with ws_connect(f"{ws_base}/api/rec/{token}/ws?client_id=ava") as guest:
                _guest_command(guest, "Join", {"display_name": "Ava"}, 1)
                joined = _until_frame(guest, lambda f: "lease" in f)
                participant, lease = joined["participant_id"], joined["lease"]
                _guest_command(guest, "Consent", {"accepted": True, "display_name": "Ava"}, 2)
                assert wait_for(
                    lambda: any(
                        p["participant_id"] == participant and p.get("consented") is True
                        for p in service.snapshot()["participants"]
                    )
                )
                _host_command(service, "Start", 1000)
                _host_command(service, "Stop", 2000)

                pcm = bytes(range(256)) * 1024
                headers = {"X-Record-Participant": participant, "X-Record-Lease": lease}
                before = ledger.used(key)
                sent = http.post(
                    f"/api/rec/{token}/upload",
                    params={
                        "take_index": 0,
                        "segment_index": 0,
                        "part_seq": 0,
                        "sha256": sha256_hex(pcm),
                        "file_sha256": sha256_hex(pcm_wav_header(len(pcm)) + pcm),
                        "final": True,
                        "expected_parts": 1,
                    },
                    headers=headers,
                    content=pcm,
                )
                assert sent.status_code == 200, sent.text
                assert sent.json()["file_ack"] is True
                status = http.get(f"/api/rec/{token}/upload", headers=headers)
                assert status.json()["segments"][0]["file_ack"] is True
                assert ledger.used(key) - before < len(pcm) // 10


def test_a_guests_leave_over_the_relay_skips_the_hosts_reconnect_hold(
    monkeypatch: pytest.MonkeyPatch, minimal_project: Path
) -> None:
    reset_record_runtime_for_tests()
    monkeypatch.setattr(leave_grace, "_schedule_leave", _REAL_SCHEDULE_LEAVE)
    workspace = ProjectWorkspace.open(minimal_project)
    room = ShareService(workspace).create_record_room()
    token = room["guest"]["token"]
    monkeypatch.setenv("PODCAST_RELAY_HOST_TOKENS", "secret")
    app = create_relay_app()

    with live_relay(monkeypatch, app=app) as ws_base, _live_gui() as gui:
        config = RelayConfig(
            relay_url=f"{ws_base}/tunnel",
            host_token="secret",
            public_base_url=ws_base.replace("ws://", "http://"),
            host_id="local-host-id",
            local_gui_url=gui,
        )
        with _tunnel(TunnelClient(config, minimal_project)):
            assert wait_for(lambda: app.state.relay.tunnel_for_token(token) is not None)
            service = RecordSessionService(workspace.project, session_id=room["session_id"])
            service.join(role="host", display_name="Host", client_id="host", connection_id="h1")

            def person(participant: str) -> dict:
                people = service.snapshot()["participants"]
                return next(p for p in people if p["participant_id"] == participant)

            with ws_connect(f"{ws_base}/api/rec/{token}/ws?client_id=ava") as guest:
                _guest_command(guest, "Join", {"display_name": "Ava"}, 1)
                participant = _until_frame(guest, lambda f: "lease" in f)["participant_id"]
                _guest_command(guest, "Consent", {"accepted": True, "display_name": "Ava"}, 2)
                assert wait_for(lambda: person(participant).get("consented") is True)
                guest.close(code=4100)
            # Without the close code the host holds a consented guest for 30 seconds.
            assert wait_for(lambda: person(participant)["connected"] is False, timeout=10)


@contextlib.contextmanager
def _raw_host(ws_base: str, capabilities: list[str]) -> Iterator[tuple[ClientConnection, str]]:
    """An enrolled tunnel that advertises ``tok`` with *capabilities* and reads what arrives."""
    grant = httpx.post(
        ws_base.replace("ws://", "http://") + "/api/relay/enroll", json=enroll_body()
    ).json()
    rows = attach_share_claims(
        [{"token": "tok", "capabilities": capabilities}],
        host_id=grant["install_id"],
        secret=grant["claim_key"],
    )
    with ws_connect(f"{ws_base}/tunnel") as host:
        host.send(
            json.dumps({"type": "hello", "host_id": grant["install_id"], "lease": grant["lease"]})
        )
        host.recv(timeout=10)
        host.send(json.dumps({"type": "register", "shares": rows}))
        host.recv(timeout=10)
        yield host, grant["install_id"]


GUEST_CAPS = ["join", "monitor", "comment"]
SPENT_PAGE = 503


async def _spent_relay(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    links: dict[str, list[str]],
    *,
    install_id: str = "i1",
    **env: str,
):
    """A signing relay whose host shares *links* and has spent its whole month."""
    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "0")
    app = signing_relay(monkeypatch, tmp_path, PODCAST_RELAY_INSTALL_MONTHLY_BYTES="1", **env)
    session = await host_session(app, install_id=install_id, tokens=())
    state = app.state.relay
    rows = attach_share_claims(
        [{"token": t, "capabilities": caps} for t, caps in links.items()],
        host_id=session.host_id,
        secret=state.policy.claim_key(install_id),
    )
    await state.update_shares(state.route_key(session), rows, expected_session=session)
    state.meter.ledger.add(f"install:{install_id}", 1)
    return app, session


SEND_ROUTES = [
    ("GET", "/rec/{t}"),
    ("HEAD", "/rec/{t}"),
    ("GET", "/rec/{t}/assets/index.js"),
    ("GET", "/api/rec/{t}/bootstrap"),
    ("GET", "/api/rec/{t}/upload"),
    ("POST", "/api/rec/{t}/upload"),
    ("DELETE", "/api/rec/{t}/upload"),
    ("POST", "/api/rec/{t}/upload/presign"),
    ("POST", "/api/rec/{t}/upload/commit"),
    ("POST", "/api/rec/{t}/upload/exclude"),
    ("GET", "/api/rec/{t}/video/segments"),
    ("POST", "/api/rec/{t}/video/segments/presign"),
    ("POST", "/api/rec/{t}/video/segments/complete"),
]
PAUSED_ROUTES = [
    ("POST", "/rec/{t}"),
    ("POST", "/rec/{t}/assets/index.js"),
    ("GET", "/rec/{t}/other"),
    ("GET", "/api/rec/{t}/ice-servers"),
    ("GET", "/api/rec/{t}/features"),
    ("PUT", "/api/rec/{t}/upload"),
    ("POST", "/api/rec/{t}/bootstrap"),
    ("GET", "/api/rec/{t}/upload/more"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("capabilities", [GUEST_CAPS, ["recover"]])
async def test_a_spent_month_still_serves_every_route_a_send_needs_and_no_other(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capabilities: list[str]
) -> None:
    app, _session = await _spent_relay(monkeypatch, tmp_path, {"tok": capabilities})
    async with client(app) as http:
        for method, path in SEND_ROUTES:
            response = await http.request(method, path.format(t="tok"))
            assert response.status_code == 200, (method, path)
        # The relay has no POST route outside the API, so those answer 405.
        for method, path in PAUSED_ROUTES:
            response = await http.request(method, path.format(t="tok"))
            assert response.status_code in (SPENT_PAGE, 405), (method, path)


@pytest.mark.asyncio
@pytest.mark.parametrize("capabilities", [["monitor", "comment"], ["view", "play"]])
async def test_a_link_that_cannot_record_stays_paused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capabilities: list[str]
) -> None:
    app, _session = await _spent_relay(monkeypatch, tmp_path, {"tok": capabilities})
    async with client(app) as http:
        for method, path in SEND_ROUTES:
            response = await http.request(method, path.format(t="tok"))
            assert response.status_code in (SPENT_PAGE, 405), (method, path)


@pytest.mark.asyncio
async def test_recording_links_take_no_share_slot_and_serve_only_recording_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    links = {
        "guest": [*GUEST_CAPS, "view", "mcp"],
        "review": ["view", "play"],
        "second": ["view", "play"],
        "later": ["recover"],
    }
    app, session = await _spent_relay(
        monkeypatch, tmp_path, links, PODCAST_RELAY_INSTALL_MAX_SHARES="1"
    )

    assert session.share_tokens == {"review", "guest", "later"}
    assert session.refused_shares == 1
    async with client(app) as http:
        for path in ("/r/guest", "/api/review/guest/state", "/mcp/guest"):
            assert (await http.get(path)).status_code == 403, path


@pytest.mark.asyncio
async def test_a_take_is_paced_but_not_counted_and_other_sends_are_counted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app, session = await _spent_relay(
        monkeypatch,
        tmp_path,
        {"tok": GUEST_CAPS},
        PODCAST_RELAY_SESSION_BYTES_PER_SEC="1048576",
    )
    ledger = app.state.relay.meter.ledger
    waits: list[float] = []

    async def no_wait(seconds: float) -> None:
        waits.append(seconds)

    assert session.meter is not None
    session.meter.sleep = no_wait
    async with client(app) as http:
        before = ledger.used("install:i1")
        await http.post("/api/rec/tok/upload", content=b"a" * 3_000_000)
        taken = ledger.used("install:i1") - before
        await http.post("/api/rec/tok/upload/commit", content=b"{}")

    assert taken == len(PAGE)
    assert ledger.used("install:i1") - before == 2 * len(PAGE) + 2
    assert waits and waits[0] > 1.0


@pytest.mark.asyncio
async def test_an_upload_on_a_link_that_cannot_record_is_counted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "0")
    app = signing_relay(monkeypatch, tmp_path)
    await host_session(app, install_id="i1")
    ledger = app.state.relay.meter.ledger
    async with client(app) as http:
        before = ledger.used("install:i1")
        response = await http.post("/api/rec/tok/upload", content=b"a" * 100)

    assert response.status_code == 200
    assert ledger.used("install:i1") - before == 100 + len(PAGE)


@pytest.mark.asyncio
async def test_a_send_cancelled_while_paced_gives_back_its_concurrency_slot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app, session = await _spent_relay(
        monkeypatch,
        tmp_path,
        {"tok": GUEST_CAPS},
        PODCAST_RELAY_SESSION_BYTES_PER_SEC="1048576",
        PODCAST_RELAY_TOKEN_CONCURRENT="1",
    )
    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "1")
    reset_relay_limiters_for_tests()

    async def cancelled(_seconds: float) -> None:
        raise asyncio.CancelledError

    assert session.meter is not None
    session.meter.sleep = cancelled
    async with client(app) as http:
        with pytest.raises(asyncio.CancelledError):
            await http.post("/api/rec/tok/upload", content=b"a" * 3_000_000)
        session.meter.sleep = asyncio.sleep
        assert (await http.get("/api/rec/tok/bootstrap")).status_code == 200


REVIEW_SOCKET = "/api/review/tok/daw/ws"


def test_a_metered_relay_refuses_a_recording_link_any_other_socket(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    with live_relay(monkeypatch, app=app) as ws_base:
        with _raw_host(ws_base, [*GUEST_CAPS, "view"]):
            with ws_connect(f"{ws_base}{REVIEW_SOCKET}") as guest:
                with pytest.raises(ConnectionClosed) as closed:
                    guest.recv(timeout=10)
                assert closed.value.rcvd is not None
                assert closed.value.rcvd.reason == "share is for recording only"


@pytest.mark.asyncio
async def test_an_unmetered_relay_leaves_a_recording_link_unrestricted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PODCAST_RELAY_HOST_TOKENS", "secret")
    app = create_relay_app()
    assert app.state.relay.meter is None
    with live_relay(monkeypatch, app=app) as ws_base:
        with ws_connect(f"{ws_base}/tunnel") as host:
            host.send(json.dumps({"type": "hello", "host_id": "h1", "host_token": "secret"}))
            host.recv(timeout=10)
            rows = attach_share_claims(
                [{"token": "tok", "capabilities": [*GUEST_CAPS, "view"]}],
                host_id="h1",
                secret="secret",
            )
            host.send(json.dumps({"type": "register", "shares": rows}))
            host.recv(timeout=10)
            with ws_connect(f"{ws_base}{REVIEW_SOCKET}"):
                _until_frame(host, lambda f: f["type"] == "ws_open")
            with ThreadPoolExecutor() as pool:
                page = pool.submit(httpx.get, ws_base.replace("ws://", "http://") + "/r/tok")
                asked = _until_frame(host, lambda f: f["type"] == "http")
                host.send(json.dumps({"type": "http_response", "id": asked["id"], "status": 200}))
                assert page.result(timeout=10).status_code == 200


@pytest.mark.parametrize(
    ("capabilities", "open_past_cap"),
    [(["join", "monitor"], True), (["monitor"], False)],
)
def test_the_room_socket_stays_open_past_the_cap_only_for_a_link_that_records(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capabilities: list[str],
    open_past_cap: bool,
) -> None:
    app = signing_relay(monkeypatch, tmp_path, PODCAST_RELAY_INSTALL_MONTHLY_BYTES="1000")
    ledger = app.state.relay.meter.ledger
    with live_relay(monkeypatch, app=app) as ws_base:
        with _raw_host(ws_base, capabilities) as (host, install_id):
            with ws_connect(f"{ws_base}/api/rec/tok/ws") as guest:
                _until_frame(host, lambda f: f["type"] == "ws_open")
                ledger.add(f"install:{install_id}", 1000)
                guest.send("sent after the month ran out")
                if open_past_cap:
                    _until_frame(host, lambda f: f["type"] == "ws_data")
                else:
                    with pytest.raises(ConnectionClosed) as closed:
                        guest.recv(timeout=10)
                    assert closed.value.rcvd is not None
                    assert closed.value.rcvd.reason == "sharing paused"
            with ws_connect(f"{ws_base}/api/rec/tok/ws") as again:
                if open_past_cap:
                    _until_frame(host, lambda f: f["type"] == "ws_open")
                else:
                    with pytest.raises(ConnectionClosed):
                        again.recv(timeout=10)


def test_the_relay_names_the_capabilities_and_routes_the_host_has() -> None:
    assert can_record([CAP_JOIN]) and can_record([CAP_RECOVER])
    assert not can_record([CAP_MONITOR])
    hosted = {
        (method, path.removeprefix("/api/rec/{token}/"))
        for path, operations in create_app().openapi()["paths"].items()
        if path.startswith("/api/rec/{token}/")
        for method in (name.upper() for name in operations)
    }
    for method, path in SEND_ROUTES:
        if path.startswith("/api/rec/"):
            assert (method, path.removeprefix("/api/rec/{t}/")) in hosted, (method, path)


async def _advertise(
    app: FastAPI, session: TunnelSession, *rows: tuple[str, str], install_id: str = "i1"
) -> None:
    state = app.state.relay
    signed = attach_share_claims(
        [{"token": token, "capabilities": [cap]} for token, cap in rows],
        host_id="h1",
        secret=state.policy.claim_key(install_id),
    )
    await state.update_shares("h1", signed, expected_session=session)


@pytest.mark.asyncio
async def test_a_thousand_recording_links_route_and_the_next_one_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    session = await host_session(app, install_id="i1", tokens=())
    links = tuple((f"rec{n}", CAP_RECOVER) for n in range(1000))

    await _advertise(app, session, *links)
    assert len(session.share_tokens) == 1000
    assert app.state.relay.limit_kind(session) == ""

    await _advertise(app, session, *links, ("rec1000", CAP_RECOVER))
    assert len(session.share_tokens) == 1000
    assert app.state.relay.limit_kind(session) == "shares"
    assert app.state.relay.tunnel_for_token("rec1000") is not None
    assert app.state.relay.tunnel_for_token("rec0") is None


@pytest.mark.asyncio
async def test_over_the_recording_limit_the_room_and_the_newest_links_are_kept(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path, PODCAST_RELAY_INSTALL_MAX_RECORDING_LINKS="3")
    session = await host_session(app, install_id="i1", tokens=())
    first = (("old", CAP_RECOVER), ("room", CAP_JOIN), ("mid", CAP_RECOVER))
    await _advertise(app, session, *first)

    await _advertise(app, session, *first, ("new", CAP_RECOVER), ("review", "view"))

    assert session.share_tokens == {"room", "mid", "new", "review"}
    assert session.refused_shares == 1


@pytest.mark.asyncio
async def test_a_link_a_guest_is_connected_on_is_kept_over_newer_ones(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path, PODCAST_RELAY_INSTALL_MAX_RECORDING_LINKS="1")
    session = await host_session(app, install_id="i1", tokens=())
    await _advertise(app, session, ("busy", CAP_RECOVER))
    session.ws_stream_tokens["stream"] = "busy"

    await _advertise(app, session, ("busy", CAP_RECOVER), ("room", CAP_JOIN))

    assert session.share_tokens == {"busy"}


@pytest.mark.asyncio
async def test_a_link_dropped_while_the_host_was_away_is_no_longer_held_for_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = signing_relay(monkeypatch, tmp_path)
    state = app.state.relay
    session = await host_session(app, install_id="i1", tokens=())
    await _advertise(app, session, ("gone", CAP_RECOVER), ("stays", CAP_RECOVER))
    await state.unregister_tunnel("h1", expected_session=session)

    again = await host_session(app, install_id="i1", tokens=())
    await _advertise(app, again, ("stays", CAP_RECOVER))

    assert set(state.token_bindings) == {"stays"}


def test_the_host_advertises_its_links_oldest_first(minimal_project: Path) -> None:
    workspace = ProjectWorkspace.open(minimal_project)
    shares = ShareService(workspace)
    session_id = shares.create_record_room()["session_id"]
    minted = [
        shares.create_record_token(role="guest", session_id=session_id)["token"] for _ in range(3)
    ]
    client = TunnelClient(
        RelayConfig(
            relay_url="ws://relay.test/tunnel",
            host_token="secret",
            public_base_url="http://relay.test",
            host_id="h1",
            local_gui_url="http://127.0.0.1:1",
        ),
        minimal_project,
    )

    advertised = [row["token"] for row in client._load_shares()]

    assert [token for token in advertised if token in minted] == minted
