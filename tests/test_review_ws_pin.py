"""What ``/api/review/{token}/daw/ws`` sends, closes with, and releases (#6492)."""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.routes import review_share
from podcast_mcp.gui.routes.guest_errors import GUEST_INTERNAL_ERROR
from podcast_mcp.gui.routes.guest_ws_common import GUEST_MALFORMED_LIMIT, GuestWsConnection
from podcast_mcp.gui.routes.review_ws_guest import GuestResources
from podcast_mcp.gui.routes.ws_quiescence import WsQuiesceParticipant
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace, WorkspaceQuiescingError, quiesce_workspace
from podcast_mcp.services.collaboration import (
    ReviewService,
    ShareService,
    guest_progress_hub,
    lookup_share,
    share_id_of,
)
from podcast_mcp.services.document_sync import document_hub_key
from podcast_mcp.services.remote_mcp.limits import get_host_limiters, reset_host_limiters_for_tests
from podcast_mcp.services.session_sync import SessionSyncService, get_hub
from podcast_mcp.util.coded_error import guest_message_for_code

pytestmark = pytest.mark.usefixtures("live_review_view")


@pytest.fixture
def workspace(minimal_project, sample_wav, monkeypatch):
    monkeypatch.setenv("PODCAST_GUEST_WS_CONCURRENT", "1")
    reset_host_limiters_for_tests()
    project = load_project(minimal_project)
    artifacts = Path(project.workspace_dir) / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(project, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def _share(workspace, capabilities=("play", "view")) -> str:
    version = ReviewService(workspace).publish(label="Pin")
    return ShareService(workspace).create(
        review_version_id=version["id"], capabilities=list(capabilities)
    )["token"]


class _Wire:
    """The ASGI app with every message the server sends recorded per socket."""

    def __init__(self) -> None:
        self.app = create_app()
        self.sent: list[dict] = []
        self.finished = threading.Event()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "websocket":
            await self.app(scope, receive, send)
            return

        async def recorded(message):
            self.sent.append(message)
            await send(message)

        try:
            await self.app(scope, receive, recorded)
        finally:
            self.finished.set()

    def closes(self) -> list[tuple[int, str]]:
        return [(m["code"], m["reason"]) for m in self.sent if m["type"] == "websocket.close"]


@contextmanager
def _connect(token: str, query: str = "", **kwargs):
    wire = _Wire()
    with TestClient(wire) as client:
        with client.websocket_connect(f"/api/review/{token}/daw/ws{query}", **kwargs) as socket:
            yield socket, wire


def _closed(socket) -> tuple[int, str]:
    for _ in range(40):
        message = socket.receive()
        if message["type"] == "websocket.close":
            return message["code"], message.get("reason", "")
    raise AssertionError("socket was not closed")


def _refusal(token: str, **kwargs) -> tuple[list[str], tuple[int, str]]:
    with _connect(token, **kwargs) as (socket, wire):
        close = _closed(socket)
        assert wire.finished.wait(5)
    return [m["type"] for m in wire.sent], close


def _hello(socket) -> tuple[dict, dict]:
    session, document = socket.receive_json(), socket.receive_json()
    assert (session["plane"], session["type"]) == ("session", "Snapshot")
    assert (document["plane"], document["type"]) == ("document", "Snapshot")
    return session, document


def _roster(socket) -> dict:
    socket.send_json({"type": "RosterRequest"})
    for _ in range(40):
        frame = socket.receive_json()
        if frame.get("type") == "Presence" and "clients" in frame:
            return frame
    raise AssertionError("no roster reply")


def _keys(workspace) -> list[str]:
    return [str(workspace.project.workspace_path()), document_hub_key(workspace.project)]


def _clients(workspace) -> list[str]:
    return [row["client_id"] for row in SessionSyncService(workspace.project).snapshot()["clients"]]


def _assert_released(workspace, token: str) -> None:
    assert [get_hub().listener_count(key) for key in _keys(workspace)] == [0, 0]
    assert token not in guest_progress_hub()._subs
    limiter = get_host_limiters().guest_ws_concurrent
    assert limiter.try_enter(token).allowed
    limiter.exit(token)


ACCEPT_THEN_CLOSE = ["websocket.accept", "websocket.close"]


def test_unknown_and_revoked_tokens_are_refused_after_accept(workspace):
    token = _share(workspace)
    ShareService(workspace).revoke(token)
    for bad in ("no-such-token", token):
        assert _refusal(bad) == (ACCEPT_THEN_CLOSE, (4403, "invalid or revoked share token"))


def test_a_link_without_view_is_refused(workspace):
    token = _share(workspace, ("play", "comment"))
    types, (code, _reason) = _refusal(token)
    assert (types, code) == (ACCEPT_THEN_CLOSE, 4403)
    _assert_released(workspace, token)


@pytest.mark.parametrize(
    ("origin", "close"),
    [
        ("https://elsewhere.example", (4403, "authz_denied")),
        ("http://localhost", (4401, "authentication_required")),
    ],
)
def test_a_restricted_link_refuses_a_foreign_origin_or_an_unsigned_guest(
    workspace, monkeypatch, origin, close
):
    token = _share(workspace)
    monkeypatch.setattr(review_share, "access_required", lambda _row: True)
    refusal = _refusal(token, headers={"origin": origin})
    assert refusal == (ACCEPT_THEN_CLOSE, (close[0], guest_message_for_code(close[1])))
    _assert_released(workspace, token)


def test_a_full_concurrency_gate_refuses_and_takes_no_slot(workspace):
    token = _share(workspace)
    limiter = get_host_limiters().guest_ws_concurrent
    assert limiter.try_enter(token).allowed
    try:
        assert _refusal(token) == (ACCEPT_THEN_CLOSE, (4429, "guest ws concurrency limit"))
    finally:
        limiter.exit(token)
    _assert_released(workspace, token)


def test_a_refused_quiescence_registration_closes_busy_and_frees_the_slot(workspace, monkeypatch):
    token = _share(workspace)

    def refuse(self, _workspace):
        raise WorkspaceQuiescingError()

    monkeypatch.setattr(WsQuiesceParticipant, "register", refuse)
    assert _refusal(token) == (ACCEPT_THEN_CLOSE, (1013, "workspace busy"))
    _assert_released(workspace, token)


def test_hello_is_two_snapshots_for_one_seat_and_leaving_releases_everything(workspace):
    token = _share(workspace)
    seat = f"guest-{share_id_of(lookup_share(token))}-abc123xyzabc1234"
    with _connect(token, "?client_id=abc+123/xyz..abc12345678&name=Pat") as (socket, wire):
        session, document = _hello(socket)
        assert session["client_id"] == seat
        assert [row["client_id"] for row in session["snapshot"]["clients"]] == [seat]
        assert session["snapshot"]["clients"][0]["label"] == "Pat"
        assert session["snapshot"]["clients"][0]["role"] == "viewer"
        assert document["snapshot"]["project"]["project_path"] == ""
        assert [get_hub().listener_count(key) for key in _keys(workspace)] == [1, 1]
        assert not get_host_limiters().guest_ws_concurrent.try_enter(token).allowed
    assert wire.finished.wait(5)
    assert wire.closes() == []
    assert _clients(workspace) == []
    _assert_released(workspace, token)


def test_an_event_published_while_the_snapshot_is_built_follows_the_hello(workspace, monkeypatch):
    token = _share(workspace)
    build = review_share.snapshot_for_share
    session_key, document_key = _keys(workspace)

    def build_during_writes(*args):
        get_hub().publish(session_key, {"type": "Applied", "client_id": "other", "mark": 1})
        get_hub().publish(document_key, {"type": "Applied", "plane": "document", "mark": 2})
        guest_progress_hub().publish(token, {"plane": "progress", "mark": 3})
        return build(*args)

    monkeypatch.setattr(review_share, "snapshot_for_share", build_during_writes)
    with _connect(token) as (socket, _wire):
        _hello(socket)
        marks = set()
        for _ in range(10):
            frame = socket.receive_json()
            marks.add(frame.get("mark"))
            if {1, 2, 3} <= marks:
                break
        assert {1, 2, 3} <= marks


def test_own_presence_is_not_echoed_back(workspace):
    token = _share(workspace)
    with _connect(token, "?client_id=me") as (socket, _wire):
        session, _document = _hello(socket)
        seat = session["client_id"]
        key = _keys(workspace)[0]
        own = {"type": "PresenceDelta", "author_client_id": seat, "changes": {}, "mark": "own"}
        get_hub().publish(key, own)
        get_hub().publish(key, {"type": "Applied", "client_id": "other", "mark": "other"})
        seen = []
        while "other" not in seen:
            seen.append(socket.receive_json().get("mark"))
        assert "own" not in seen


def test_the_twenty_first_malformed_frame_closes(workspace):
    token = _share(workspace)
    bad = ["not json", "[1]", json.dumps({"type": "Command"}), "x" * 100_000]
    with _connect(token) as (socket, wire):
        session, _document = _hello(socket)
        for index in range(GUEST_MALFORMED_LIMIT):
            socket.send_text(bad[index % len(bad)])
        roster = _roster(socket)
        assert [row["client_id"] for row in roster["clients"]] == [session["client_id"]]
        assert wire.closes() == []
        assert not wire.finished.is_set()
        socket.send_text("{")
        assert _closed(socket) == (4400, "too many malformed frames")
        assert wire.finished.wait(5)
    assert wire.closes() == [(4400, "too many malformed frames")]
    _assert_released(workspace, token)


def test_a_binary_frame_closes_as_an_internal_error(workspace):
    token = _share(workspace)
    with _connect(token) as (socket, wire):
        _hello(socket)
        socket.send_bytes(b"{}")
        assert _closed(socket) == (1011, GUEST_INTERNAL_ERROR)
        assert wire.finished.wait(5)
    assert _clients(workspace) == []
    _assert_released(workspace, token)


def test_a_link_revoked_mid_socket_closes_on_the_next_frame(workspace, monkeypatch):
    token = _share(workspace)
    monkeypatch.setattr("podcast_mcp.gui.routes.guest_ws_common.GUEST_SHARE_RECHECK_ON_FRAME_S", 0)
    with _connect(token) as (socket, wire):
        _hello(socket)
        ShareService(workspace).revoke(token)
        socket.send_json({"type": "RosterRequest"})
        close = _closed(socket)
        assert wire.finished.wait(5)
    assert close == (4403, "share revoked or expired")
    _assert_released(workspace, token)


@pytest.mark.parametrize(
    ("plane", "reason"),
    [("session", "presence pump failed"), ("progress", "progress pump failed")],
)
def test_a_failed_pump_closes_the_socket(workspace, plane, reason):
    token = _share(workspace)
    with _connect(token) as (socket, wire):
        _hello(socket)
        if plane == "session":
            event = {"type": "Applied", "client_id": "other", "bad": object()}
            get_hub().publish(_keys(workspace)[0], event)
        else:
            guest_progress_hub().publish(token, {"plane": "progress", "bad": object()})
        assert _closed(socket) == (1011, reason)
    assert wire.finished.wait(5)
    _assert_released(workspace, token)


def test_setup_and_teardown_run_in_order(workspace, monkeypatch):
    token = _share(workspace)
    session_key, document_key = _keys(workspace)
    names = {session_key: "session", document_key: "document"}
    steps: list[str] = []

    def record(owner, attr, label):
        real = getattr(owner, attr)

        def call(*args, **kwargs):
            steps.append(label(args))
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, attr, call)

    hub = get_hub()
    record(hub, "subscribe", lambda args: f"subscribe {names.get(args[0], args[0])}")
    record(hub, "unsubscribe", lambda args: f"unsubscribe {names.get(args[0], args[0])}")
    record(type(guest_progress_hub()), "subscribe", lambda _args: "subscribe progress")
    record(type(guest_progress_hub()), "unsubscribe", lambda _args: "unsubscribe progress")
    record(review_share, "snapshot_for_share", lambda _args: "snapshot_for_share")
    record(SessionSyncService, "claim_client", lambda _args: "claim")
    record(SessionSyncService, "submit", lambda args: args[1].type)
    record(SessionSyncService, "remove_client", lambda _args: "remove_client")
    record(GuestWsConnection, "release", lambda _args: "release")
    record(WsQuiesceParticipant, "mark_drained", lambda _args: "mark_drained")
    with _connect(token) as (socket, wire):
        _hello(socket)
    assert wire.finished.wait(5)
    assert steps == [
        "subscribe session",
        "subscribe document",
        "subscribe progress",
        "snapshot_for_share",
        "claim",
        "PresenceHeartbeat",
        "unsubscribe session",
        "unsubscribe document",
        "unsubscribe progress",
        "remove_client",
        "release",
        "mark_drained",
    ]


@pytest.mark.parametrize(
    ("error", "close"),
    [(RuntimeError("boom"), (1011, GUEST_INTERNAL_ERROR)), (WorkspaceQuiescingError(), None)],
)
def test_a_failed_heartbeat_releases_the_claim(workspace, monkeypatch, error, close):
    token = _share(workspace)

    def fail(self, command):
        raise error

    monkeypatch.setattr(SessionSyncService, "submit", fail)
    wire = _Wire()
    with TestClient(wire) as client:
        with client.websocket_connect(f"/api/review/{token}/daw/ws"):
            assert wire.finished.wait(5)
    assert wire.closes() == ([] if close is None else [close])
    assert [m["type"] for m in wire.sent][:1] == ["websocket.accept"]
    assert _clients(workspace) == []
    _assert_released(workspace, token)


def test_a_relocation_drain_closes_1001_and_leaves_the_presence_row(workspace):
    token = _share(workspace)
    with _connect(token) as (socket, wire):
        session, _document = _hello(socket)
        with quiesce_workspace(workspace.project.workspace_path(), timeout_sec=5.0) as quiesced:
            assert _closed(socket) == (1001, "workspace relocating")
            assert wire.finished.wait(5)
            quiesced.resume_original()
    assert _clients(workspace) == [session["client_id"]]
    _assert_released(workspace, token)


def test_pre_lease_snapshot_failure_runs_outer_release(workspace, monkeypatch):
    token = _share(workspace)
    calls: list[tuple[str, bool]] = []
    real_resources_release = GuestResources.release
    real_conn_release = GuestWsConnection.release
    real_mark_drained = WsQuiesceParticipant.mark_drained

    def boom(*_args, **_kwargs):
        raise RuntimeError("boom")

    async def spy_resources_release(self, guard):
        calls.append(("resources.release", guard is not None))
        await real_resources_release(self, guard)

    def spy_conn_release(self):
        calls.append(("conn.release", True))
        real_conn_release(self)

    def spy_mark_drained(self):
        calls.append(("mark_drained", True))
        real_mark_drained(self)

    monkeypatch.setattr(review_share, "snapshot_for_share", boom)
    monkeypatch.setattr(GuestResources, "release", spy_resources_release)
    monkeypatch.setattr(GuestWsConnection, "release", spy_conn_release)
    monkeypatch.setattr(WsQuiesceParticipant, "mark_drained", spy_mark_drained)

    with _connect(token) as (socket, wire):
        assert _closed(socket) == (1011, GUEST_INTERNAL_ERROR)
        assert wire.finished.wait(5)
    assert wire.closes() == [(1011, GUEST_INTERNAL_ERROR)]
    assert calls == [
        ("resources.release", True),
        ("conn.release", True),
        ("mark_drained", True),
    ]
    assert _clients(workspace) == []
    _assert_released(workspace, token)
