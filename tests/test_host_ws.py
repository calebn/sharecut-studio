from __future__ import annotations

import asyncio
import json
import threading
import time
from contextlib import asynccontextmanager
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocket, WebSocketDisconnect

from podcast_mcp.gui.routes import host
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import EpisodeProject, load_project, save_project
from podcast_mcp.services.document import cross_process_bridge
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.service import document_hub_key
from podcast_mcp.services.record import RecordSessionService
from podcast_mcp.services.session_sync.authz import AuthzDecision
from podcast_mcp.services.session_sync.hub import get_hub
from podcast_mcp.services.session_sync.service import SessionSyncService
from sync_helpers import receive_host_plane


def _url(path, **extra):
    return "/api/host/ws?" + urlencode(
        {
            "path": str(path),
            "client_id": "presence-owner",
            "document_client_id": "document-owner",
            **extra,
        }
    )


def _hello(socket):
    first, second = socket.receive_json(), socket.receive_json()
    assert (first["plane"], first["type"]) == ("session", "Snapshot")
    assert (second["plane"], second["type"]) == ("document", "Snapshot")
    return first, second


@pytest.mark.parametrize("path", ["/api/session/ws", "/api/document/ws"])
def test_old_host_socket_routes_are_removed(path, minimal_project):
    with pytest.raises(WebSocketDisconnect) as closed:
        with TestClient(create_app()).websocket_connect(
            path + "?" + _url(minimal_project).split("?", 1)[1]
        ):
            pass
    assert closed.value.code == 1000


def test_both_identities_are_authorized_before_accept(minimal_project, monkeypatch):
    identities = []

    def authorize(**kwargs):
        identities.append(kwargs["client_id"])
        return AuthzDecision(kwargs["client_id"] != "document-owner", "document denied")

    monkeypatch.setattr(host, "authorize_client", authorize)
    with pytest.raises(WebSocketDisconnect) as closed:
        with TestClient(create_app()).websocket_connect(_url(minimal_project)):
            pass
    assert identities == ["presence-owner", "document-owner"]
    assert closed.value.code == 4403


def test_strict_remote_requires_host_token(minimal_project, monkeypatch):
    monkeypatch.setenv("PODCAST_SESSION_AUTHZ", "strict")
    monkeypatch.setenv("PODCAST_SESSION_TOKEN", "owner-secret")
    client = TestClient(create_app())
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect(_url(minimal_project, token="wrong")):
            pass
    assert closed.value.code == 4403
    with client.websocket_connect(_url(minimal_project, token="owner-secret")) as socket:
        _hello(socket)


def test_snapshot_barriers_author_ids_and_host_privacy(minimal_project, monkeypatch):
    original = DocumentSyncService.document_snapshot
    published = False
    project = load_project(minimal_project)
    hub = get_hub()
    session_key = str(project.workspace_path())
    document_key = document_hub_key(project)

    def racing_snapshot(self, *args, **kwargs):
        nonlocal published
        snapshot = original(self, *args, **kwargs)
        if not published:
            published = True
            hub.publish(
                session_key,
                {
                    "type": "PresenceDelta",
                    "author_client_id": "peer-session",
                    "roster_version": 99,
                    "changes": {},
                },
            )
            hub.publish(
                document_key,
                {
                    "type": "Applied",
                    "command": {"client_id": "peer-document"},
                    "snapshot": {"server_seq": 99},
                    "_guest_snapshot": {"private": "internal"},
                },
            )
        return snapshot

    monkeypatch.setattr(DocumentSyncService, "document_snapshot", racing_snapshot)
    with TestClient(create_app()).websocket_connect(_url(minimal_project)) as socket:
        session_hello, document_hello = _hello(socket)
        assert "client_id" not in session_hello
        assert "client_id" not in document_hello
        assert {row["client_id"] for row in session_hello["snapshot"]["clients"]} == {
            "presence-owner"
        }
        by_plane = {}
        for _ in range(8):
            frame = socket.receive_json()
            if frame.get("client_id") in {"peer-session", "peer-document"}:
                by_plane[frame["plane"]] = frame
            if len(by_plane) == 2:
                break
        assert by_plane["session"]["client_id"] == "peer-session"
        assert by_plane["session"]["author_client_id"] == "peer-session"
        assert by_plane["document"]["client_id"] == "peer-document"
        assert "_guest_snapshot" not in by_plane["document"]
    assert hub.listener_count(session_key) == hub.listener_count(document_key) == 0
    assert not cross_process_bridge().watching(session_key)


def test_session_work_is_off_loop_and_inbound_commands_stay_ordered(minimal_project, monkeypatch):
    calls = []
    for name in ("submit", "snapshot", "remove_client"):
        original = getattr(SessionSyncService, name)

        def spy(self, *args, _name=name, _original=original, **kwargs):
            try:
                asyncio.get_running_loop()
                on_loop = True
            except RuntimeError:
                on_loop = False
            calls.append((_name, on_loop))
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(SessionSyncService, name, spy)
    with TestClient(create_app()).websocket_connect(_url(minimal_project)) as socket:
        _hello(socket)
        for index, value in enumerate((2.0, 7.0), start=10):
            socket.send_json(
                {
                    "plane": "session",
                    "type": "Command",
                    "command_type": "SetPlayhead",
                    "payload": {"playhead_sec": value},
                    "client_seq": index,
                }
            )
        echoes = []
        while len(echoes) < 2:
            event = receive_host_plane(socket, "session")
            if event["type"] == "Echo":
                echoes.append(event)
        assert [frame["snapshot"]["playhead_sec"] for frame in echoes] == [2.0, 7.0]
        assert all(frame["client_id"] == "presence-owner" for frame in echoes)
    assert {name for name, _ in calls} == {"submit", "snapshot", "remove_client"}
    assert not any(on_loop for _, on_loop in calls)
    assert SessionSyncService(load_project(minimal_project)).snapshot()["playhead_sec"] == 7.0


def test_session_echo_transport_disconnect_cleans_up_and_reconnects(tmp_path):
    project = EpisodeProject.create("echo_disconnect", str(tmp_path))
    project.ensure_dirs()
    project_path = save_project(project)
    app = create_app()
    finished = threading.Event()
    failed_echoes = []
    closes = []

    async def disconnect_on_echo(scope, receive, send):
        async def transport_send(message):
            if message["type"] == "websocket.send":
                frame = json.loads(message["text"])
                if frame.get("type") == "Echo" and not failed_echoes:
                    failed_echoes.append(frame)
                    raise OSError("connection is closing")
            if message["type"] == "websocket.close":
                closes.append(message)
            await send(message)

        try:
            await app(scope, receive, transport_send)
        finally:
            finished.set()

    client = TestClient(disconnect_on_echo)
    with client.websocket_connect(_url(project_path)) as socket:
        _hello(socket)
        socket.send_json(
            {
                "plane": "session",
                "type": "Command",
                "command_type": "SetPlayhead",
                "payload": {"playhead_sec": 7.0},
                "client_seq": 10,
            }
        )
        assert finished.wait(2)
    assert len(failed_echoes) == 1
    assert failed_echoes[0]["snapshot"]["playhead_sec"] == 7.0
    assert closes == []
    project = load_project(project_path)
    session_key = str(project.workspace_path())
    assert get_hub().listener_count(session_key) == 0
    assert get_hub().listener_count(document_hub_key(project)) == 0
    assert not cross_process_bridge().watching(session_key)
    assert SessionSyncService(project).snapshot()["clients"] == []

    with client.websocket_connect(_url(project_path)) as socket:
        session_hello, _ = _hello(socket)
        assert session_hello["snapshot"]["playhead_sec"] == 7.0
        socket.send_json(
            {
                "plane": "session",
                "type": "Command",
                "command_type": "SetPlayhead",
                "payload": {"playhead_sec": 12.0},
                "client_seq": 11,
            }
        )
        while True:
            echo = receive_host_plane(socket, "session")
            if echo["type"] == "Echo":
                break
        assert echo["snapshot"]["playhead_sec"] == 12.0
        assert echo["client_id"] == "presence-owner"
    assert SessionSyncService(project).snapshot()["playhead_sec"] == 12.0


def test_document_frames_cannot_mutate_and_http_fans_out(minimal_project):
    client = TestClient(create_app())
    with client.websocket_connect(_url(minimal_project)) as socket:
        _hello(socket)
        socket.send_json(
            {
                "plane": "document",
                "type": "Command",
                "command_type": "SetPlayhead",
                "payload": {"playhead_sec": 90},
                "client_seq": 10,
            }
        )
        response = client.post(
            "/api/document/command",
            params={"path": str(minimal_project)},
            json={
                "type": "AddComment",
                "payload": {"body": "HTTP lane", "author": "Owner", "timeline_start": 1},
                "client_id": "document-owner",
                "role": "viewer",
                "client_seq": 1,
            },
        )
        assert response.status_code == 200
        result = response.json()
        frame = receive_host_plane(socket, "document")
        assert frame["type"] == "Applied"
        assert frame["client_id"] == "document-owner"
        assert frame["server_seq"] == result["server_seq"]
        socket.send_json({"type": "ViewerState", "snapshot": {"playhead_sec": 3}})
        while True:
            event = receive_host_plane(socket, "session")
            if event["type"] == "Echo":
                break
        assert event["snapshot"]["playhead_sec"] == 3
    assert len(load_project(minimal_project).comments) == 1


def test_failed_lease_acquisition_releases_both_subscriptions(minimal_project, monkeypatch):
    @asynccontextmanager
    async def unavailable(_workspace):
        raise RuntimeError("watcher unavailable")
        yield

    monkeypatch.setattr(host, "cross_process_lease", unavailable)
    with pytest.raises(RuntimeError, match="watcher unavailable"):
        with TestClient(create_app()).websocket_connect(_url(minimal_project)) as socket:
            socket.receive_json()
    project = load_project(minimal_project)
    assert get_hub().listener_count(str(project.workspace_path())) == 0
    assert get_hub().listener_count(document_hub_key(project)) == 0


def test_malformed_input_is_bounded(minimal_project):
    with TestClient(create_app()).websocket_connect(_url(minimal_project)) as socket:
        _hello(socket)
        for _ in range(21):
            socket.send_text("not JSON")
        with pytest.raises(WebSocketDisconnect) as closed:
            for _ in range(8):
                socket.receive_json()
        assert closed.value.code == 4400


def test_host_hello_reuses_one_certified_project_load(minimal_project, monkeypatch):
    from podcast_mcp.project.store import ProjectStore

    original = ProjectStore.load
    reads = []

    def count(self, *args, **kwargs):
        reads.append(True)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(ProjectStore, "load", count)
    with TestClient(create_app()).websocket_connect(_url(minimal_project)) as socket:
        _hello(socket)
        assert len(reads) == 1


@pytest.mark.parametrize("attempt", range(3))
def test_client_shutdown_finishes_cleanup_through_repeated_cancel_checkpoints(
    minimal_project, monkeypatch, attempt
):
    import anyio

    from podcast_mcp.gui.routes.guest_ws_common import WsTaskSet

    stopped = []
    removed = []
    original_stop = WsTaskSet.stop
    original_remove = SessionSyncService.remove_client

    async def checkpoints(self):
        await original_stop(self)
        for _ in range(8):
            await anyio.lowlevel.checkpoint()
        stopped.append(True)

    def remove(self, *args, **kwargs):
        original_remove(self, *args, **kwargs)
        removed.append(True)

    monkeypatch.setattr(WsTaskSet, "stop", checkpoints)
    monkeypatch.setattr(SessionSyncService, "remove_client", remove)
    with TestClient(create_app()).websocket_connect(
        _url(minimal_project, client_id=f"close-{attempt}")
    ) as socket:
        _hello(socket)
    assert len(stopped) == 2
    assert removed == [True]
    project = load_project(minimal_project)
    assert SessionSyncService(project).snapshot()["clients"] == []
    assert get_hub().listener_count(str(project.workspace_path())) == 0
    assert get_hub().listener_count(document_hub_key(project)) == 0
    assert not cross_process_bridge().watching(str(project.workspace_path()))


def test_retired_host_connection_cannot_remove_replacement_presence(minimal_project):
    service = SessionSyncService(load_project(minimal_project))
    with TestClient(create_app()) as client:
        retired = client.websocket_connect(_url(minimal_project))
        old_socket = retired.__enter__()
        exited = False
        try:
            _hello(old_socket)
            with client.websocket_connect(_url(minimal_project)) as replacement:
                _hello(replacement)
                retired.__exit__(None, None, None)
                exited = True
                assert any(
                    row["client_id"] == "presence-owner" for row in service.store.list_clients()
                )
        finally:
            if not exited:
                retired.__exit__(None, None, None)
        assert not any(row["client_id"] == "presence-owner" for row in service.store.list_clients())


def test_failed_host_presence_claim_does_not_remove_live_connection(minimal_project, monkeypatch):
    service = SessionSyncService(load_project(minimal_project))
    with TestClient(create_app()) as client:
        with client.websocket_connect(_url(minimal_project)) as live:
            _hello(live)

            def unavailable(self, client_id):
                raise RuntimeError("presence claim unavailable")

            monkeypatch.setattr(SessionSyncService, "claim_client", unavailable)
            with pytest.raises(RuntimeError, match="presence claim unavailable"):
                with client.websocket_connect(_url(minimal_project)) as failed:
                    failed.receive_json()
            assert any(row["client_id"] == "presence-owner" for row in service.store.list_clients())


@pytest.mark.parametrize(
    ("cause", "code", "reason"),
    [("revocation", 4403, "authorization revoked"), ("pump", 1011, "document pump failed")],
)
def test_background_close_finishes_before_startup_teardown(
    minimal_project, monkeypatch, cause, code, reason
):
    close_started = threading.Event()
    close_delivered = threading.Event()
    cleanup_started = threading.Event()
    release_close = asyncio.Event()
    revoked = threading.Event()
    original_close = WebSocket.close
    hub = get_hub()
    original_unsubscribe = hub.unsubscribe
    document_key = document_hub_key(load_project(minimal_project))

    async def delayed_close(self, code=1000, reason=None):
        close_started.set()
        await release_close.wait()
        await original_close(self, code=code, reason=reason)
        close_delivered.set()

    def active_session(project):
        assert close_started.wait(2)
        return None

    def unsubscribe(key, queue):
        original_unsubscribe(key, queue)
        if key == document_key:
            cleanup_started.set()

    monkeypatch.setattr(hub, "unsubscribe", unsubscribe)
    monkeypatch.setattr(WebSocket, "close", delayed_close)
    monkeypatch.setattr(RecordSessionService, "active_session_id", active_session)
    monkeypatch.setattr(
        host, "authorize_client", lambda **kwargs: AuthzDecision(not revoked.is_set(), "revoked")
    )
    monkeypatch.setattr(host, "HOST_WS_AUTHZ_RECHECK_S", 0.01)
    with TestClient(create_app()).websocket_connect(_url(minimal_project)) as socket:
        _hello(socket)
        if cause == "revocation":
            revoked.set()
        else:
            get_hub().publish(
                document_hub_key(load_project(minimal_project)),
                {"type": "Applied", "plane": "document", "unserializable": object()},
            )
        assert cleanup_started.wait(2)
        socket.portal.call(release_close.set)
        assert close_delivered.wait(2), "startup teardown cancelled the pending close frame"
        with pytest.raises(WebSocketDisconnect) as closed:
            receive_host_plane(socket, "document")
    assert (closed.value.code, closed.value.reason) == (code, reason)


def test_undeliverable_background_close_bounds_host_teardown(minimal_project, monkeypatch):
    from functools import partial

    from podcast_mcp.gui.routes import guest_ws_common
    from podcast_mcp.util.ws_delivery import SerializedWsWriter

    close_started = threading.Event()
    close_stopped = threading.Event()
    removed = threading.Event()
    revoked = threading.Event()
    elapsed = []
    original_remove = SessionSyncService.remove_client

    async def blocked_close(self, code=1000, reason=None):
        started = time.monotonic()
        close_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            elapsed.append(time.monotonic() - started)
            close_stopped.set()

    def active_session(project):
        assert close_started.wait(2)
        return None

    def remove(self, *args, **kwargs):
        result = original_remove(self, *args, **kwargs)
        removed.set()
        return result

    monkeypatch.setattr(WebSocket, "close", blocked_close)
    monkeypatch.setattr(RecordSessionService, "active_session_id", active_session)
    monkeypatch.setattr(SessionSyncService, "remove_client", remove)
    monkeypatch.setattr(
        guest_ws_common, "SerializedWsWriter", partial(SerializedWsWriter, timeout=0.05)
    )
    monkeypatch.setattr(
        host, "authorize_client", lambda **kwargs: AuthzDecision(not revoked.is_set(), "revoked")
    )
    monkeypatch.setattr(host, "HOST_WS_AUTHZ_RECHECK_S", 0.01)
    with TestClient(create_app()).websocket_connect(_url(minimal_project)) as socket:
        _hello(socket)
        revoked.set()
        assert close_stopped.wait(2)
        assert removed.wait(2)
    assert 0.04 <= elapsed[0] < 1


def test_host_ws_subscribes_document_as_host_and_skips_guest_sanitization(
    minimal_project, monkeypatch
):
    from podcast_mcp.services import collaboration
    from podcast_mcp.services.collaboration import share as collaboration_share

    hub = get_hub()
    hub.clear_for_tests()
    document_key = document_hub_key(load_project(minimal_project))
    calls: list[bool] = []
    real_sanitize = collaboration_share.sanitize_guest_document_event

    def spy_sanitize(*args, **kwargs):
        calls.append(True)
        return real_sanitize(*args, **kwargs)

    monkeypatch.setattr(collaboration, "sanitize_guest_document_event", spy_sanitize)
    monkeypatch.setattr(collaboration_share, "sanitize_guest_document_event", spy_sanitize)

    client = TestClient(create_app())
    with client.websocket_connect(_url(minimal_project)) as socket:
        _hello(socket)
        assert hub.listener_count(document_key) == 1
        assert hub.has_guest_listeners(document_key) is False
        response = client.post(
            "/api/document/command",
            params={"path": str(minimal_project)},
            json={
                "type": "AddComment",
                "payload": {"body": "Host only", "author": "Owner", "timeline_start": 1},
                "client_id": "document-owner",
                "role": "viewer",
                "client_seq": 1,
            },
        )
        assert response.status_code == 200
        frame = receive_host_plane(socket, "document")
        assert frame["type"] == "Applied"
        assert frame["snapshot"]["delta"]["audience"] == "host"
        assert "_guest_snapshot" not in frame
        assert "_frozen_snapshot" not in frame
        assert calls == []
    assert hub.listener_count(document_key) == 0
