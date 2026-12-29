"""Record WebSocket + host HTTP twins."""

from __future__ import annotations

import queue
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from podcast_mcp.gui.server import create_app
from podcast_mcp.models import Clip, SourceRecording, Track, TrackRole, load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_access import lookup_share
from podcast_mcp.services.collaboration.share_record_mint import RecordStaleLinksError
from podcast_mcp.services.record.commands import (
    CLIENT_VISIBLE_AUTHZ_CODES,
    RecordAuthzError,
    RecordCommand,
)
from podcast_mcp.services.record.control import RecordControlService
from podcast_mcp.services.record.reducer import RecordStateError
from podcast_mcp.services.record.service import (
    InviteClosure,
    RecordSessionService,
    apply_record_ws_message,
    reset_record_runtime_for_tests,
    route_record_ws_message,
)
from podcast_mcp.util.coded_error import GENERIC_GUEST_MESSAGE


def _isolate() -> None:
    reset_record_runtime_for_tests()


def _seed_premix(minimal_project, sample_wav):
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def _room(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _isolate()
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    return ws, room, TestClient(create_app())


def _join(wsock, *, name: str, participant_id=None, lease=None, seq: int = 1):
    payload = {"display_name": name}
    if participant_id:
        payload["participant_id"] = participant_id
        payload["lease"] = lease
    wsock.send_json(
        {
            "type": "Record",
            "command_type": "Join",
            "payload": payload,
            "client_seq": seq,
        }
    )


def _drain_until(wsock, predicate, *, n: int = 20):
    for _ in range(n):
        msg = wsock.receive_json()
        if predicate(msg):
            return msg
    raise AssertionError("expected message not received")


def test_guest_join_echo_and_snapshot(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws?name=Ava") as sock:
        _join(sock, name="Ava")
        echo = _drain_until(sock, lambda m: m.get("type") == "Echo")
        assert echo["plane"] == "record"
        assert echo["participant_id"].startswith("p_")
        assert echo["lease"]
        snap = _drain_until(sock, lambda m: m.get("type") == "Snapshot")
        people = snap["snapshot"]["participants"]
        assert any(p["display_name"] == "Ava" for p in people)
        blob = str(snap)
        assert "lease" not in blob.lower() or "lease_hash" not in blob.lower()
        for person in people:
            assert "lease" not in person


def test_producer_consent_and_guest_start_forbidden(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    with client.websocket_connect(f"/api/rec/{room['producer']['token']}/ws") as prod:
        _join(prod, name="Pat")
        _drain_until(prod, lambda m: m.get("type") == "Snapshot")
        prod.send_json(
            {
                "type": "Record",
                "command_type": "Consent",
                "payload": {"accepted": True},
                "client_seq": 2,
            }
        )
        err = _drain_until(prod, lambda m: m.get("type") == "Error")
        assert err["code"] == "forbidden"
    with client.websocket_connect(f"/api/rec/{room['guest']['token']}/ws") as guest:
        _join(guest, name="Ava")
        _drain_until(guest, lambda m: m.get("type") == "Snapshot")
        guest.send_json(
            {
                "type": "Record",
                "command_type": "Start",
                "payload": {},
                "client_seq": 2,
            }
        )
        err = _drain_until(guest, lambda m: m.get("type") == "Error")
        assert err["code"] == "forbidden"


def test_host_start_blocked_until_consent(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    pre_join = client.post(
        "/api/record/command",
        json={"path": str(ws.path), "command_type": "Start", "payload": {}},
    )
    assert pre_join.status_code == 400
    with client.websocket_connect(f"/api/rec/{token}/ws") as guest:
        _join(guest, name="Ava")
        _drain_until(guest, lambda m: m.get("type") == "Snapshot")
        blocked = client.post(
            "/api/record/command",
            json={"path": str(ws.path), "command_type": "Start", "payload": {}},
        )
        assert blocked.status_code == 400
        guest.send_json(
            {
                "type": "Record",
                "command_type": "Consent",
                "payload": {"accepted": True},
                "client_seq": 2,
            }
        )
        _drain_until(
            guest,
            lambda m: any(
                p.get("role") == "guest" and p.get("consented") is True
                for p in (m.get("snapshot") or {}).get("participants") or []
            ),
        )
        ok = client.post(
            "/api/record/command",
            json={"path": str(ws.path), "command_type": "Start", "payload": {}},
        )
        assert ok.status_code == 200, ok.text
        applied = _drain_until(
            guest,
            lambda m: (
                m.get("type") == "Applied" and (m.get("snapshot") or {}).get("state") == "recording"
            ),
        )
        assert applied["plane"] == "record"
        assert "lease" not in str(applied.get("snapshot"))
        assert applied["snapshot"].get("start_blockers") == []


def test_guest_consent_seq_not_collapsed_by_host_cli_seq(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    """A refused host CLI command burns a global seq; guest Join must still use frame seq 1."""
    ws, room, _client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    ctrl = RecordControlService(ws)
    with pytest.raises(RecordStateError, match=r"^cannot pause unless recording$"):
        ctrl.pause()
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    echo, _snap = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Ava",
        client_id="rec-guest",
        connection_id="c1",
        capabilities=["join", "monitor"],
        client_seq=1,
    )
    apply_record_ws_message(
        svc,
        {
            "type": "Record",
            "command_type": "Consent",
            "payload": {"accepted": True},
            "client_seq": 2,
        },
        client_id="rec-guest",
        role="guest",
        participant_id=echo["participant_id"],
        seq=2,
        capabilities=["join", "monitor"],
        connection_id="c1",
    )
    out = ctrl.start()
    assert out["state"] == "recording"
    assert out["start_blockers"] == []


def test_second_tab_lease_in_use(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws") as first:
        _join(first, name="Ava")
        echo = _drain_until(first, lambda m: m.get("type") == "Echo")
        pid, lease = echo["participant_id"], echo["lease"]
        with client.websocket_connect(f"/api/rec/{token}/ws") as second:
            _join(second, name="Ava", participant_id=pid, lease=lease)
            err = _drain_until(second, lambda m: m.get("type") == "Error")
            assert err["code"] == "lease_in_use"


@pytest.mark.parametrize("command_type", ["Signal", "Heartbeat", "Comment"])
def test_removed_guest_ws_closes_without_closing_other_guest(
    command_type, minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws") as removed:
        _join(removed, name="Ava")
        echo = _drain_until(removed, lambda m: m.get("type") == "Echo")
        _drain_until(removed, lambda m: m.get("type") == "Snapshot")
        with client.websocket_connect(f"/api/rec/{token}/ws") as other:
            _join(other, name="Bea")
            _drain_until(other, lambda m: m.get("type") == "Snapshot")
            response = client.post(
                "/api/record/command",
                json={
                    "path": str(ws.path),
                    "command_type": "RemoveParticipant",
                    "payload": {"participant_id": echo["participant_id"]},
                },
            )
            assert response.status_code == 200, response.text
            removed.send_json(
                {
                    "type": "Record",
                    "command_type": command_type,
                    "payload": {"body": "removed comment"} if command_type == "Comment" else {},
                    "client_seq": 2,
                }
            )
            with pytest.raises(WebSocketDisconnect) as closed:
                _drain_until(removed, lambda m: m.get("type") == "Echo")
            assert closed.value.code == 4403
            _drain_until(
                other,
                lambda m: (
                    m.get("type") == "Applied"
                    and m.get("command", {}).get("type") == "RemoveParticipant"
                ),
            )
            other.send_json(
                {"type": "Record", "command_type": "Heartbeat", "payload": {}, "client_seq": 2}
            )
            _drain_until(other, lambda m: m.get("command_type") == "Heartbeat")


def test_removed_guest_signal_dispatch_rejected(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, _client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    echo, _snap = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Ava",
        client_id="rec-ava",
        connection_id="ava-socket",
        capabilities=["join", "monitor"],
        client_seq=1,
    )
    RecordControlService(ws).submit_host(
        "RemoveParticipant", payload={"participant_id": echo["participant_id"]}
    )
    with pytest.raises(RecordStateError, match="participant removed"):
        route_record_ws_message(
            svc,
            {"type": "Record", "command_type": "Signal", "payload": {}, "client_seq": 2},
            client_id="rec-ava",
            role="guest",
            participant_id=echo["participant_id"],
            seq=2,
            capabilities=["join", "monitor"],
            connection_id="ava-socket",
        )
    before = svc._store.commands_after(0)
    for command_type in ("Heartbeat", "Comment"):
        with pytest.raises(RecordStateError, match="participant removed"):
            apply_record_ws_message(
                svc,
                {
                    "type": "Record",
                    "command_type": command_type,
                    "payload": {"id": "live-rejected", "body": "should not land"}
                    if command_type == "Comment"
                    else {},
                    "client_seq": 2,
                },
                client_id="rec-ava",
                role="guest",
                participant_id=echo["participant_id"],
                seq=2,
                capabilities=["join", "monitor", "comment"],
                connection_id="ava-socket",
            )
    assert svc._store.commands_after(0) == before
    assert svc.snapshot()["comments"] == []


def test_signal_and_removal_share_one_room_decision(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, Thread, current_thread

    from podcast_mcp.services.record.signal import fanout_record_signal

    ws, room, _client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    share_id = room["guest"]["id"]
    ava, _ = svc.join(
        share_id=share_id,
        role="guest",
        display_name="Ava",
        client_id="ava",
        connection_id="ava-socket",
        capabilities=["join", "monitor"],
        client_seq=1,
    )
    bea, _ = svc.join(
        share_id=share_id,
        role="guest",
        display_name="Bea",
        client_id="bea",
        connection_id="bea-socket",
        capabilities=["join", "monitor"],
        client_seq=1,
    )
    entered = Event()
    release = Event()
    remove_started = Event()
    signal_thread: Thread | None = None
    real_model = svc._model

    def paused_model():
        if current_thread() is signal_thread:
            entered.set()
            assert release.wait(3)
        return real_model()

    monkeypatch.setattr(svc, "_model", paused_model)
    sent: list[str] = []

    def fanout(*args, **kwargs):
        sent.append(kwargs["from_id"])
        return fanout_record_signal(*args, **kwargs)

    def signal():
        nonlocal signal_thread
        signal_thread = current_thread()
        return svc.signal(
            participant_id=ava["participant_id"],
            connection_id="ava-socket",
            payload={"to": bea["participant_id"], "candidate": {"candidate": "candidate"}},
            role="guest",
            capabilities=["monitor"],
            fanout=fanout,
        )

    def remove():
        remove_started.set()
        return RecordControlService(ws).submit_host(
            "RemoveParticipant", payload={"participant_id": ava["participant_id"]}
        )

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="signal-review") as pool:
        signal_future = pool.submit(signal)
        assert entered.wait(3)
        remove_future = pool.submit(remove)
        assert remove_started.wait(3)
        assert not remove_future.done()
        release.set()
        assert signal_future.result(timeout=3)["type"] == "Echo"
        remove_future.result(timeout=3)
    with pytest.raises(RecordStateError, match="participant removed"):
        signal()
    assert sent == [ava["participant_id"]]
    with pytest.raises(ValueError, match="unknown_peer"):
        svc.signal(
            participant_id=bea["participant_id"],
            connection_id="bea-socket",
            payload={"to": ava["participant_id"], "candidate": {"candidate": "candidate"}},
            role="guest",
            capabilities=["monitor"],
            fanout=fanout_record_signal,
        )


def test_removed_guest_ws_closes_on_room_event_without_inbound_frame(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws") as removed:
        _join(removed, name="Ava")
        echo = _drain_until(removed, lambda m: m.get("type") == "Echo")
        _drain_until(removed, lambda m: m.get("type") == "Snapshot")
        with client.websocket_connect(f"/api/rec/{token}/ws") as other:
            _join(other, name="Bea")
            _drain_until(other, lambda m: m.get("type") == "Snapshot")
            response = client.post(
                "/api/record/command",
                json={
                    "path": str(ws.path),
                    "command_type": "RemoveParticipant",
                    "payload": {"participant_id": echo["participant_id"]},
                },
            )
            assert response.status_code == 200, response.text
            with pytest.raises(WebSocketDisconnect) as closed:
                _drain_until(removed, lambda m: m.get("type") == "Echo")
            assert closed.value.code == 4403
            _drain_until(
                other,
                lambda m: (
                    m.get("type") == "Applied"
                    and m.get("command", {}).get("type") == "RemoveParticipant"
                ),
            )


def test_removed_guest_ws_closes_when_idle_without_room_event(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import asyncio

    from podcast_mcp.gui.routes import record_share

    class QuietHub:
        def subscribe(self, _key, _loop):
            return asyncio.Queue()

        def unsubscribe(self, _key, _queue):
            return None

    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    monkeypatch.setattr(record_share, "get_hub", lambda: QuietHub())
    monkeypatch.setattr("podcast_mcp.gui.routes.guest_ws_common.GUEST_SHARE_RECHECK_S", 0.01)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws") as removed:
        _join(removed, name="Ava")
        echo = _drain_until(removed, lambda m: m.get("type") == "Echo")
        _drain_until(removed, lambda m: m.get("type") == "Snapshot")
        with client.websocket_connect(f"/api/rec/{token}/ws") as other:
            _join(other, name="Bea")
            _drain_until(other, lambda m: m.get("type") == "Snapshot")
            response = client.post(
                "/api/record/command",
                json={
                    "path": str(ws.path),
                    "command_type": "RemoveParticipant",
                    "payload": {"participant_id": echo["participant_id"]},
                },
            )
            assert response.status_code == 200, response.text
            assert removed.receive_json()["code"] == "participant_removed"
            with pytest.raises(WebSocketDisconnect) as closed:
                removed.receive_json()
            assert closed.value.code == 4403
            other.send_json(
                {"type": "Record", "command_type": "Heartbeat", "payload": {}, "client_seq": 2}
            )
            _drain_until(other, lambda m: m.get("command_type") == "Heartbeat")


@pytest.mark.parametrize("on", ["their_frame", "room_event"])
@pytest.mark.parametrize("headers", [{}, {"x-sharecut-relayed": "1"}], ids=["direct", "relayed"])
def test_a_removed_guests_socket_hears_the_removal_before_it_closes(
    headers, on, minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws", headers=headers) as removed:
        _join(removed, name="Ava")
        echo = _drain_until(removed, lambda m: m.get("type") == "Echo")
        _drain_until(removed, lambda m: m.get("type") == "Snapshot")
        response = client.post(
            "/api/record/command",
            json={
                "path": str(ws.path),
                "command_type": "RemoveParticipant",
                "payload": {"participant_id": echo["participant_id"]},
            },
        )
        assert response.status_code == 200, response.text
        if on == "their_frame":
            removed.send_json(
                {"type": "Record", "command_type": "Heartbeat", "payload": {}, "client_seq": 2}
            )
        frames = []
        with pytest.raises(WebSocketDisconnect) as closed:
            for _ in range(20):
                frames.append(removed.receive_json())
        assert closed.value.code == 4403
        assert frames[-1] == {"plane": "record", "type": "Error", "code": "participant_removed"}
        assert [f["type"] for f in frames].count("Error") == 1


def test_review_token_on_record_ws_rejected(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed_premix(minimal_project, sample_wav)
    from podcast_mcp.services.collaboration.review import ReviewService

    ver = ReviewService(ws).publish(label="x")
    share = ShareService(ws).create(review_version_id=ver["id"], capabilities=["play", "view"])
    client = TestClient(create_app())
    try:
        with client.websocket_connect(f"/api/rec/{share['token']}/ws") as sock:
            sock.receive_json()
            raise AssertionError("expected close")
    except Exception:
        pass


def test_oversize_and_revoked_token(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws") as sock:
        sock.send_text("x" * 5000)
        _join(sock, name="Ava")
        echo = _drain_until(sock, lambda m: m.get("type") == "Echo")
        assert echo["participant_id"]
    ShareService(ws).revoke_room(room["session_id"])
    try:
        with client.websocket_connect(f"/api/rec/{token}/ws") as sock:
            sock.receive_json()
            raise AssertionError("expected close")
    except Exception:
        pass


def test_record_state_204_without_room(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _isolate()
    ws = _seed_premix(minimal_project, sample_wav)
    client = TestClient(create_app())
    res = client.get("/api/record/state", params={"path": str(ws.path)})
    assert res.status_code == 204
    assert res.content == b""
    posted = client.post(
        "/api/record/command",
        json={"path": str(ws.path), "command_type": "Start", "payload": {}},
    )
    assert posted.status_code == 404
    assert posted.headers["X-Sharecut-Error-Code"] == "record_room_not_found"


def test_host_ws_attaches_record_plane_after_room_mint(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from urllib.parse import quote

    _isolate()
    ws = _seed_premix(minimal_project, sample_wav)
    client = TestClient(create_app())
    url = f"/api/host/ws?document_client_id=doc-test&path={quote(str(ws.path))}&client_id=host-a&role=viewer&label=Host"
    with client.websocket_connect(url) as host:
        first = host.receive_json()
        assert first["type"] == "Snapshot"
        ShareService(ws).create_record_room()
        host.send_json({"type": "Presence", "playhead_sec": 0, "client_seq": 2, "meta": {}})
        rec = _drain_until(
            host, lambda m: m.get("plane") == "record" and m.get("snapshot") is not None, n=40
        )
        assert rec["type"] in {"Echo", "Snapshot", "Applied"}
        assert rec["snapshot"]["state"] == "lobby"


def test_host_ws_joins_a_room_minted_after_it_opened_without_a_frame(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from urllib.parse import quote

    from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID

    _isolate()
    monkeypatch.setattr("podcast_mcp.gui.routes.host.HOST_RECORD_ATTACH_POLL_S", 0.05)
    ws = _seed_premix(minimal_project, sample_wav)
    client = TestClient(create_app())
    url = f"/api/host/ws?document_client_id=doc-test&path={quote(str(ws.path))}&client_id=host-a&role=viewer&label=Host"
    with client.websocket_connect(url) as host:
        assert host.receive_json()["type"] == "Snapshot"
        created = ShareService(ws).create_record_room()
        svc = RecordSessionService(ws.project, session_id=created["session_id"])

        def host_on_roster(message):
            if message.get("plane") != "record" or message.get("snapshot") is None:
                return False
            return any(
                person["participant_id"] == HOST_PARTICIPANT_ID
                for person in svc.snapshot()["participants"]
            )

        rec = _drain_until(host, host_on_roster, n=60)
        assert rec["snapshot"]["state"] == "lobby"
        roster = {p["participant_id"]: p for p in svc.snapshot()["participants"]}
        assert roster[HOST_PARTICIPANT_ID]["display_name"] == "Host"
        assert roster[HOST_PARTICIPANT_ID]["connected"] is True


def test_host_ws_joins_again_when_a_room_reset_clears_its_claim(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import threading
    from urllib.parse import quote

    from podcast_mcp.services.record.service import (
        begin_record_session,
        connection_holds,
        record_hub_key,
    )
    from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID

    _isolate()
    monkeypatch.setattr("podcast_mcp.gui.routes.host.HOST_RECORD_ATTACH_POLL_S", 0.05)
    real_join = RecordSessionService.join
    joins: list[str] = []
    armed = threading.Event()
    rejoined = threading.Event()

    def counting_join(self, *args, **kwargs):
        result = real_join(self, *args, **kwargs)
        if kwargs.get("role") == "host":
            joins.append(kwargs["connection_id"])
            if armed.is_set() and connection_holds(
                record_hub_key(self.project), HOST_PARTICIPANT_ID, kwargs["connection_id"]
            ):
                rejoined.set()
        return result

    monkeypatch.setattr(RecordSessionService, "join", counting_join)
    ws = _seed_premix(minimal_project, sample_wav)
    client = TestClient(create_app())
    url = f"/api/host/ws?document_client_id=doc-test&path={quote(str(ws.path))}&client_id=host-a&role=viewer&label=Host"
    with client.websocket_connect(url) as host:
        assert host.receive_json()["type"] == "Snapshot"
        created = ShareService(ws).create_record_room()
        _drain_until(host, lambda m: m.get("plane") == "record" and m.get("type") == "Echo", n=40)
        begin_record_session(ws.project, created["session_id"])
        armed.set()
        hub = record_hub_key(ws.project)
        if not connection_holds(hub, HOST_PARTICIPANT_ID, joins[-1]):
            assert rejoined.wait(10)
        svc = RecordSessionService(ws.project, session_id=created["session_id"])
        roster = {p["participant_id"]: p for p in svc.snapshot()["participants"]}
        assert HOST_PARTICIPANT_ID in roster
        assert connection_holds(hub, HOST_PARTICIPANT_ID, joins[-1])


def test_host_record_watcher_survives_a_failed_poll(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import threading
    from urllib.parse import quote

    from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID

    _isolate()
    monkeypatch.setattr("podcast_mcp.gui.routes.host.HOST_RECORD_ATTACH_POLL_S", 0.05)
    real = RecordSessionService.active_session_id
    looked = threading.Event()
    room_ready = threading.Event()
    raised = threading.Event()

    def flaky(project):
        sid = real(project)
        if not threading.current_thread().name.startswith("AnyIO worker"):
            return sid
        if not room_ready.is_set():
            looked.set()
            return None
        if sid and not raised.is_set():
            raised.set()
            raise OSError("share store unavailable")
        return sid

    monkeypatch.setattr(RecordSessionService, "active_session_id", staticmethod(flaky))
    ws = _seed_premix(minimal_project, sample_wav)
    client = TestClient(create_app())
    url = f"/api/host/ws?document_client_id=doc-test&path={quote(str(ws.path))}&client_id=host-a&role=viewer&label=Host"
    with client.websocket_connect(url) as host:
        assert host.receive_json()["type"] == "Snapshot"
        assert looked.wait(10)
        created = ShareService(ws).create_record_room()
        room_ready.set()
        rec = _drain_until(
            host,
            lambda m: (
                m.get("plane") == "record"
                and m.get("type") == "Echo"
                and m.get("participant_id") == HOST_PARTICIPANT_ID
            ),
            n=40,
        )
        assert raised.is_set()
        snapshot = rec["snapshot"]
        assert snapshot["session_id"] == created["session_id"]
        assert snapshot["state"] == "lobby"
        roster = {p["participant_id"]: p for p in snapshot["participants"]}
        assert roster[HOST_PARTICIPANT_ID]["connected"] is True


def test_host_waits_for_the_record_room_to_start(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import threading
    from urllib.parse import quote

    from podcast_mcp.services.record import invalidate_record_session_cache
    from podcast_mcp.services.record.service import begin_record_session
    from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID

    _isolate()
    monkeypatch.setattr("podcast_mcp.gui.routes.host.HOST_RECORD_ATTACH_POLL_S", 0.05)
    ws = _seed_premix(minimal_project, sample_wav)
    client = TestClient(create_app())
    url = f"/api/host/ws?document_client_id=doc-test&path={quote(str(ws.path))}&client_id=host-a&role=viewer&label=Host"
    session_id = "0123456789ab"
    polls = 0
    polled = threading.Event()
    room_links = RecordSessionService.active_session_id

    def observe_poll(project):
        nonlocal polls
        sid = room_links(project)
        if sid == session_id:
            polls += 1
            if polls >= 3:
                polled.set()
        return sid

    monkeypatch.setattr(RecordSessionService, "active_session_id", staticmethod(observe_poll))

    with client.websocket_connect(url) as host:
        assert host.receive_json()["type"] == "Snapshot"
        ShareService(ws).create_record_token(
            role="guest", session_id=session_id, require_room=False
        )
        invalidate_record_session_cache(ws.project)
        assert polled.wait(10)
        svc = RecordSessionService(ws.project, session_id=session_id)
        assert svc.snapshot()["participants"] == []

        begin_record_session(ws.project, session_id)

        joined = _drain_until(
            host, lambda m: m.get("plane") == "record" and m.get("type") == "Echo", n=40
        )
        assert joined["participant_id"] == HOST_PARTICIPANT_ID
        assert joined["snapshot"]["session_id"] == session_id
        assert joined["snapshot"]["state"] == "lobby"
        roster = {p["participant_id"]: p for p in svc.snapshot()["participants"]}
        assert roster[HOST_PARTICIPANT_ID]["connected"] is True


def test_host_record_watcher_gives_up_on_a_room_whose_join_keeps_failing(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import threading
    from urllib.parse import quote

    _isolate()
    monkeypatch.setattr("podcast_mcp.gui.routes.host.HOST_RECORD_ATTACH_POLL_S", 0.05)
    joins: list[int] = []
    first = threading.Event()
    looked = threading.Event()
    settled = threading.Event()
    polls: list[int] = []
    real = RecordSessionService.active_session_id

    def spy(project):
        sid = real(project)
        if threading.current_thread().name.startswith("AnyIO worker"):
            looked.set()
            if first.is_set():
                polls.append(1)
                if len(polls) >= 6:
                    settled.set()
        return sid

    monkeypatch.setattr(RecordSessionService, "active_session_id", staticmethod(spy))

    def broken_join(self, **kwargs):
        joins.append(1)
        first.set()
        raise OSError("share store unavailable")

    monkeypatch.setattr(RecordSessionService, "join", broken_join)
    ws = _seed_premix(minimal_project, sample_wav)
    client = TestClient(create_app())
    url = f"/api/host/ws?document_client_id=doc-test&path={quote(str(ws.path))}&client_id=host-a&role=viewer&label=Host"
    with client.websocket_connect(url) as host:
        assert host.receive_json()["type"] == "Snapshot"
        assert looked.wait(10)
        ShareService(ws).create_record_room()
        assert first.wait(10)
        assert settled.wait(10)
        assert len(joins) == 1


def test_host_record_watcher_detaches_when_the_room_closes(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import threading
    from urllib.parse import quote

    from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID

    _isolate()
    monkeypatch.setattr("podcast_mcp.gui.routes.host.HOST_RECORD_ATTACH_POLL_S", 0.05)
    real = RecordSessionService.disconnect
    left = threading.Event()

    def spy(self, participant_id, *, connection_id=None):
        if participant_id == HOST_PARTICIPANT_ID:
            left.set()
        return real(self, participant_id, connection_id=connection_id)

    monkeypatch.setattr(RecordSessionService, "disconnect", spy)
    ws = _seed_premix(minimal_project, sample_wav)
    client = TestClient(create_app())
    url = f"/api/host/ws?document_client_id=doc-test&path={quote(str(ws.path))}&client_id=host-a&role=viewer&label=Host"
    with client.websocket_connect(url) as host:
        assert host.receive_json()["type"] == "Snapshot"
        created = ShareService(ws).create_record_room()
        _drain_until(
            host, lambda m: m.get("plane") == "record" and m.get("snapshot") is not None, n=40
        )
        assert not left.is_set()
        ShareService(ws).revoke_room(created["session_id"])
        assert left.wait(5.0)


def test_two_host_session_sockets_survive_record_attach(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from urllib.parse import quote

    ws, _created, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    path = quote(str(ws.path))
    url_a = f"/api/host/ws?document_client_id=doc-test&path={path}&client_id=host-a&role=viewer&label=HostA"
    url_b = f"/api/host/ws?document_client_id=doc-test&path={path}&client_id=host-b&role=viewer&label=HostB"
    with client.websocket_connect(url_a) as host_a:
        assert host_a.receive_json()["type"] == "Snapshot"
        _drain_until(host_a, lambda m: m.get("plane") == "record" and m.get("snapshot") is not None)
        with client.websocket_connect(url_b) as host_b:
            assert host_b.receive_json()["type"] == "Snapshot"
            rec_b = _drain_until(
                host_b, lambda m: m.get("plane") == "record" and m.get("snapshot") is not None
            )
            assert rec_b["snapshot"]["state"] == "lobby"
            host_b.send_json({"type": "Presence", "playhead_sec": 0, "client_seq": 2, "meta": {}})
            echo = host_b.receive_json()
            assert echo.get("type") in {"Echo", "Applied", "Snapshot", "Presence"}


def test_closing_one_host_tab_keeps_p_host_connected(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from urllib.parse import quote

    from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID

    ws, _created, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    path = quote(str(ws.path))
    url_a = f"/api/host/ws?document_client_id=doc-test&path={path}&client_id=host-a&role=viewer&label=HostA"
    url_b = f"/api/host/ws?document_client_id=doc-test&path={path}&client_id=host-b&role=viewer&label=HostB"
    with client.websocket_connect(url_a) as host_a:
        assert host_a.receive_json()["type"] == "Snapshot"
        _drain_until(host_a, lambda m: m.get("plane") == "record" and m.get("snapshot") is not None)
        with client.websocket_connect(url_b) as host_b:
            assert host_b.receive_json()["type"] == "Snapshot"
            _drain_until(
                host_b, lambda m: m.get("plane") == "record" and m.get("snapshot") is not None
            )
        svc = RecordSessionService(ws.project, session_id=_created["session_id"])
        host = next(
            p for p in svc.snapshot()["participants"] if p["participant_id"] == HOST_PARTICIPANT_ID
        )
        assert host["connected"] is True
        host_a.send_json({"type": "Presence", "playhead_sec": 1, "client_seq": 2, "meta": {}})
        echo = host_a.receive_json()
        assert echo.get("type") in {"Echo", "Applied", "Snapshot", "Presence"}


def test_host_ws_start_after_attach_is_not_join_idempotent(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from urllib.parse import quote

    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    url = f"/api/host/ws?document_client_id=doc-test&path={quote(str(ws.path))}&client_id=host-a&role=viewer&label=Host"
    with client.websocket_connect(url) as host:
        _drain_until(host, lambda m: m.get("plane") == "record" and m.get("snapshot") is not None)
        token = room["guest"]["token"]
        with client.websocket_connect(f"/api/rec/{token}/ws") as guest:
            _join(guest, name="Ava")
            _drain_until(guest, lambda m: m.get("type") == "Snapshot")
            guest.send_json(
                {
                    "type": "Record",
                    "command_type": "Consent",
                    "payload": {"accepted": True},
                    "client_seq": 2,
                }
            )
            _drain_until(
                guest,
                lambda m: any(
                    p.get("role") == "guest" and p.get("consented") is True
                    for p in (m.get("snapshot") or {}).get("participants") or []
                ),
            )
            host.send_json(
                {
                    "type": "Record",
                    "command_type": "Start",
                    "payload": {},
                    "client_seq": 1,
                }
            )
            started = _drain_until(
                host,
                lambda m: (m.get("snapshot") or {}).get("state") == "recording",
                n=40,
            )
            assert started["plane"] == "record"
            assert started["snapshot"].get("start_blockers") == []
            host.send_json(
                {
                    "type": "Record",
                    "command_type": "Start",
                    "payload": {},
                    "client_seq": 2,
                }
            )
            err = _drain_until(host, lambda m: m.get("type") == "Error", n=40)
            assert err["code"] == "invalid_state"


def test_second_record_room_starts_in_lobby(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, _client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    echo, _snap = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Ava",
        client_id="rec-guest",
        connection_id="c1",
        capabilities=["join", "monitor"],
        client_seq=1,
    )
    apply_record_ws_message(
        svc,
        {
            "type": "Record",
            "command_type": "Consent",
            "payload": {"accepted": True},
            "client_seq": 2,
        },
        client_id="rec-guest",
        role="guest",
        participant_id=echo["participant_id"],
        seq=2,
        capabilities=["join", "monitor"],
        connection_id="c1",
    )
    RecordControlService(ws).start()
    assert svc.snapshot()["state"] == "recording"
    with pytest.raises(RecordStateError, match="A take is open"):
        ShareService(ws).create_record_room()
    RecordControlService(ws).stop()
    second = ShareService(ws).create_record_room()
    fresh = RecordSessionService(ws.project, session_id=second["session_id"])
    assert fresh.snapshot()["state"] == "lobby"
    assert fresh.snapshot()["participants"] == []
    assert fresh.snapshot()["session_id"] == second["session_id"]


def test_stale_disconnect_does_not_leave_rejoined_guest(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.services.record.service import record_hub_key, release_connection

    ws, room, _client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    echo, _snap = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Ava",
        client_id="rec-guest",
        connection_id="c1",
        capabilities=["join", "monitor"],
        client_seq=1,
    )
    pid = echo["participant_id"]
    lease = echo["lease"]
    release_connection(pid, "c1", hub_key=record_hub_key(ws.project))
    svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Ava",
        participant_id=pid,
        lease=lease,
        client_id="rec-guest-2",
        connection_id="c2",
        capabilities=["join", "monitor"],
        client_seq=1,
    )
    svc.disconnect(pid, connection_id="c1")
    person = next(p for p in svc.snapshot()["participants"] if p["participant_id"] == pid)
    assert person["connected"] is True


def test_rejoin_after_leave_same_client_seq_reconnects(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws?client_id=viewer-same") as sock:
        _join(sock, name="Ava", seq=1)
        echo = _drain_until(sock, lambda m: m.get("type") == "Echo")
        pid, lease = echo["participant_id"], echo["lease"]
        sock.send_json(
            {
                "type": "Record",
                "command_type": "Consent",
                "payload": {"accepted": True},
                "client_seq": 2,
            }
        )
        _drain_until(sock, lambda m: m.get("command_type") == "Consent")
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    left = next(p for p in svc.snapshot()["participants"] if p["participant_id"] == pid)
    assert left["connected"] is False
    with client.websocket_connect(f"/api/rec/{token}/ws?client_id=viewer-same") as sock:
        _join(sock, name="Ava", participant_id=pid, lease=lease, seq=1)
        echo = _drain_until(sock, lambda m: m.get("type") == "Echo")
        assert echo["participant_id"] == pid
        snap = _drain_until(sock, lambda m: m.get("type") == "Snapshot")
        person = next(p for p in snap["snapshot"]["participants"] if p["participant_id"] == pid)
        assert person["connected"] is True
        assert person["consented"] is None


@pytest.mark.usefixtures("raising_stop_tasks")
def test_record_ws_cleanup_runs_when_stop_tasks_raises(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import contextlib

    from podcast_mcp.services.remote_mcp.limits import (
        get_host_limiters,
        reset_host_limiters_for_tests,
    )

    monkeypatch.setenv("PODCAST_GUEST_WS_CONCURRENT", "1")
    reset_host_limiters_for_tests()
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    with contextlib.suppress(RuntimeError):
        with client.websocket_connect(f"/api/rec/{token}/ws?name=Ava") as sock:
            _join(sock, name="Ava")
            echo = _drain_until(sock, lambda m: m.get("type") == "Echo")
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    ava = next(
        p for p in svc.snapshot()["participants"] if p["participant_id"] == echo["participant_id"]
    )
    assert ava["connected"] is False
    lim = get_host_limiters()
    assert lim.guest_ws_concurrent.try_enter(token).allowed  # slot was released
    lim.guest_ws_concurrent.exit(token)


def test_record_http_state_and_command_errors(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, _created, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    ok = client.get("/api/record/state", params={"path": str(ws.path)})
    assert ok.status_code == 200
    assert ok.json()["state"] == "lobby"
    from podcast_mcp.services.record.commands import RecordAuthzError

    def _forbid(self, command_type, payload=None):
        raise RecordAuthzError("host only")

    monkeypatch.setattr(
        "podcast_mcp.gui.routes.record_host.RecordControlService.submit_host",
        _forbid,
    )
    forbidden = client.post(
        "/api/record/command",
        json={"path": str(ws.path), "command_type": "Start", "payload": {}},
    )
    assert forbidden.status_code == 403


def test_guest_ws_join_first_malformed_heartbeat_and_rejoin(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws") as sock:
        sock.send_json({"type": "Presence"})
        err = _drain_until(sock, lambda m: m.get("code") == "join_first")
        assert err["type"] == "Error"
        sock.send_json(
            {
                "type": "Record",
                "command_type": "Consent",
                "payload": {"accepted": True},
                "client_seq": 1,
            }
        )
        err = _drain_until(sock, lambda m: m.get("code") == "join_first")
        assert err["plane"] == "record"
        sock.send_text("not-json{")
        _join(sock, name="Ava")
        echo = _drain_until(sock, lambda m: m.get("type") == "Echo")
        pid, lease = echo["participant_id"], echo["lease"]
        sock.send_json(
            {
                "type": "Record",
                "command_type": "Heartbeat",
                "payload": {},
                "client_seq": 2,
            }
        )
        beat = _drain_until(sock, lambda m: m.get("command_type") == "Heartbeat")
        assert beat["type"] == "Echo"
    with client.websocket_connect(f"/api/rec/{token}/ws") as sock:
        _join(sock, name="Ava", participant_id=pid, lease=lease)
        echo = _drain_until(sock, lambda m: m.get("type") == "Echo")
        assert echo["participant_id"] == pid
        sock.send_json(
            {
                "type": "Record",
                "command_type": "UpdateName",
                "payload": {"display_name": "   "},
                "client_seq": 2,
            }
        )
        bad = _drain_until(sock, lambda m: m.get("type") == "Error")
        assert bad["code"] == "invalid_state"


def test_guest_ws_invalid_lease_and_room_full(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    share_id = room["guest"]["id"]
    with client.websocket_connect(f"/api/rec/{token}/ws") as sock:
        _join(sock, name="Ava", participant_id="p_nope", lease="not-a-lease")
        err = _drain_until(sock, lambda m: m.get("type") == "Error")
        assert err["code"] == "invalid_lease"
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    for i in range(3):
        svc.join(
            share_id=share_id,
            role="guest",
            display_name=f"G{i}",
            client_id=f"fill-{i}",
            connection_id=f"fill-conn-{i}",
            capabilities=["join", "monitor"],
        )
    with client.websocket_connect(f"/api/rec/{token}/ws") as fifth:
        _join(fifth, name="G3")
        err = _drain_until(fifth, lambda m: m.get("type") == "Error")
        assert err["code"] == "room_full"
    echo, _snap = svc.join(
        role="host",
        display_name="Host",
        client_id="host-after-guests",
        connection_id="host-conn",
        capabilities=["join", "monitor"],
    )
    assert echo["participant_id"] == "p_host"
    people = svc.snapshot()["participants"]
    assert any(p["participant_id"] == "p_host" and p["connected"] for p in people)


def test_record_ws_reject_paths(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    from podcast_mcp.gui.routes import guest_ws_common as gwc
    from podcast_mcp.gui.routes import record_share as rec_mod
    from podcast_mcp.services.collaboration.share_access import lookup_share
    from podcast_mcp.services.collaboration.share_registry import SHARE_KIND_RECORD

    row = lookup_share(token, kind=SHARE_KIND_RECORD)

    def _patch_lookup(fn):
        monkeypatch.setattr(rec_mod, "lookup_share", fn)
        monkeypatch.setattr(gwc, "lookup_share", fn)

    def _no_monitor(tok, kind=None):
        out = dict(row)
        out["capabilities"] = ["join"]
        return out

    _patch_lookup(_no_monitor)
    try:
        with client.websocket_connect(f"/api/rec/{token}/ws") as sock:
            sock.receive_json()
            raise AssertionError("expected close")
    except Exception:
        pass
    _patch_lookup(lambda tok, kind=None: {**row, "role": "host"})
    try:
        with client.websocket_connect(f"/api/rec/{token}/ws") as sock:
            sock.receive_json()
            raise AssertionError("expected close")
    except Exception:
        pass
    _patch_lookup(lambda tok, kind=None: {**row, "session_id": ""})
    try:
        with client.websocket_connect(f"/api/rec/{token}/ws") as sock:
            sock.receive_json()
            raise AssertionError("expected close")
    except Exception:
        pass
    _patch_lookup(lambda tok, kind=None: row)

    def _gone(*_a, **_k):
        raise FileNotFoundError("gone")

    monkeypatch.setattr(rec_mod, "open_share_workspace", _gone)
    try:
        with client.websocket_connect(f"/api/rec/{token}/ws") as sock:
            sock.receive_json()
            raise AssertionError("expected close")
    except Exception:
        pass
    from podcast_mcp.gui.routes.record_share import _record_still_valid

    _patch_lookup(lookup_share)
    assert _record_still_valid(token) is True
    ShareService(ws).revoke_room(room["session_id"])
    assert _record_still_valid(token) is False
    assert _record_still_valid("missing-token") is False


def test_record_ws_rate_limit_skips_frames(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    from podcast_mcp.gui.routes import guest_ws_common as gwc
    from podcast_mcp.services.record import guest_frames, guest_turns

    class _Dec:
        def __init__(self, allowed: bool) -> None:
            self.allowed = allowed

    class _Gate:
        def try_enter(self, _token: str) -> _Dec:
            return _Dec(False)

        def exit(self, _token: str) -> None:
            return None

    class _Lim:
        def allow(self, _key: str, _n: float = 1.0) -> _Dec:
            return _Dec(False)

    class _Limiters:
        guest_ws_record_concurrent = _Gate()
        guest_ws_record = _Lim()
        guest_ws_record_token = _Lim()

    _ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    monkeypatch.setattr(guest_turns, "host_rate_limit_enabled", lambda: True)
    monkeypatch.setattr(guest_frames, "get_host_limiters", lambda: _Limiters())
    monkeypatch.setattr(gwc, "host_rate_limit_enabled", lambda: True)
    monkeypatch.setattr(gwc, "get_host_limiters", lambda: _Limiters())
    try:
        with client.websocket_connect(f"/api/rec/{token}/ws") as sock:
            sock.receive_json()
            raise AssertionError("expected 4429 close")
    except Exception:
        pass

    class _AllowThenDeny:
        def __init__(self) -> None:
            self.n = 0

        def allow(self, _key: str, _n: float = 1.0) -> _Dec:
            self.n += 1
            return _Dec(self.n > 1)

        def refund(self, _key: str, _n: float = 1.0) -> None:
            return None

    class _Always:
        def allow(self, _key: str, _n: float = 1.0) -> _Dec:
            return _Dec(True)

        def refund(self, _key: str, _n: float = 1.0) -> None:
            return None

    class _Open:
        def try_enter(self, _token: str) -> _Dec:
            return _Dec(True)

        def exit(self, _token: str) -> None:
            return None

    class _SkipFirst:
        guest_ws_record_concurrent = _Open()
        guest_ws_record = _AllowThenDeny()
        guest_ws_record_token = _Always()

    monkeypatch.setattr(guest_frames, "get_host_limiters", lambda: _SkipFirst())
    monkeypatch.setattr(gwc, "get_host_limiters", lambda: _SkipFirst())
    with client.websocket_connect(f"/api/rec/{token}/ws") as sock:
        _join(sock, name="Skip")
        _join(sock, name="Ava")
        echo = _drain_until(sock, lambda m: m.get("type") == "Echo")
        assert echo["participant_id"]


def test_record_service_helpers(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    import time

    from podcast_mcp.services.record.service import (
        claim_connection,
        filter_record_event_for_guest,
        record_hub_key,
        release_connection,
    )

    ws, room, _client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    hub = record_hub_key(ws.project)
    with pytest.raises(ValueError, match="join_first"):
        apply_record_ws_message(
            svc,
            {"type": "Nope"},
            client_id="c",
            role="guest",
            participant_id="p",
            seq=1,
        )
    svc.disconnect("p_missing", connection_id="c-missing")
    stripped = filter_record_event_for_guest(
        {"lease": "secret", "keep": 1, "nested": [{"lease_hash": "h"}, "ok"]},
        participant_id="p",
        role="guest",
    )
    assert stripped == {"keep": 1, "nested": [{}, "ok"]}
    event = {"type": "Applied", "snapshot": {"state": "lobby", "target": {"kind": "end"}}}
    for role in ("host", "producer"):
        kept = filter_record_event_for_guest(event, participant_id="p", role=role)
        assert kept is not None and kept["snapshot"]["target"] == {"kind": "end"}
    hidden = filter_record_event_for_guest(event, participant_id="p", role="guest")
    assert hidden is not None and "target" not in hidden["snapshot"]
    claim_connection("p_grace", "c1", hub_key=hub)
    now = time.monotonic()
    monkeypatch.setattr(
        "podcast_mcp.services.record.service.time.monotonic",
        lambda: now + 20,
    )
    claim_connection("p_grace", "c2", hub_key=hub)
    release_connection("p_grace", "c2", hub_key=hub)
    with pytest.raises(RecordAuthzError, match="invalid_lease"):
        svc.join(
            share_id=room["guest"]["id"],
            role="guest",
            display_name="Ava",
            participant_id="p_nope",
            lease="bad-lease",
            client_id="c",
            connection_id="cx",
            capabilities=["join", "monitor"],
        )


def test_rejected_join_distinguishes_expired_lease_from_removed_participant(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws") as first:
        _join(first, name="Ava")
        echo = _drain_until(first, lambda m: m.get("type") == "Echo")
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    svc._participants.revoke(echo["participant_id"], session_id=room["session_id"])
    with client.websocket_connect(f"/api/rec/{token}/ws") as expired:
        _join(expired, name="Ava", participant_id=echo["participant_id"], lease=echo["lease"])
        err = _drain_until(expired, lambda m: m.get("type") == "Error")
        assert err["code"] == "invalid_lease"
        _join(expired, name="Ava")
        fresh = _drain_until(expired, lambda m: m.get("type") == "Echo")
        assert fresh["participant_id"] != echo["participant_id"]
    svc.submit(
        RecordCommand.parse(
            command_type="RemoveParticipant",
            payload={"participant_id": echo["participant_id"]},
            client_id="host",
            role="host",
            participant_id="host",
            client_seq=1,
        )
    )
    with client.websocket_connect(f"/api/rec/{token}/ws") as removed:
        _join(removed, name="Ava", participant_id=echo["participant_id"], lease=echo["lease"])
        err = _drain_until(removed, lambda m: m.get("type") == "Error")
        assert err["code"] == "participant_removed"


def test_join_lease_validation_and_removal_share_one_room_decision(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    ws, room, _client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    share_id = room["guest"]["id"]
    echo, _snap = svc.join(
        share_id=share_id,
        role="guest",
        display_name="Ava",
        client_id="first",
        connection_id="first-socket",
        capabilities=["join", "monitor"],
        client_seq=1,
    )
    svc.disconnect(echo["participant_id"], connection_id="first-socket")
    entered = Event()
    release = Event()
    removal_started = Event()
    real_verify = svc.verify_lease

    def paused_verify(participant_id, lease, *, share_id):
        entered.set()
        assert release.wait(3)
        return real_verify(participant_id, lease, share_id=share_id)

    monkeypatch.setattr(svc, "verify_lease", paused_verify)

    def rejoin():
        return svc.join(
            share_id=share_id,
            role="guest",
            display_name="Ava",
            participant_id=echo["participant_id"],
            lease=echo["lease"],
            client_id="second",
            connection_id="second-socket",
            capabilities=["join", "monitor"],
            client_seq=1,
        )

    def remove():
        removal_started.set()
        return RecordControlService(ws).submit_host(
            "RemoveParticipant", payload={"participant_id": echo["participant_id"]}
        )

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="join-review") as pool:
        join_future = pool.submit(rejoin)
        assert entered.wait(3)
        remove_future = pool.submit(remove)
        assert removal_started.wait(3)
        assert not remove_future.done()
        release.set()
        rejoined, _snap = join_future.result(timeout=3)
        assert rejoined["participant_id"] == echo["participant_id"]
        remove_future.result(timeout=3)
    with pytest.raises(RecordAuthzError, match="participant_removed"):
        rejoin()


@pytest.mark.asyncio
async def test_guest_ws_guard_recheck_and_malformed():
    from podcast_mcp.gui.routes.guest_ws_common import GuestWsGuard, guest_ws_reject

    class _Ws:
        def __init__(self) -> None:
            self.closed: list[tuple[int, str]] = []
            self.sent: list[dict] = []

        async def accept(self) -> None:
            return None

        async def close(self, code: int, reason: str) -> None:
            self.closed.append((code, reason))

        async def send_json(self, payload: dict) -> None:
            self.sent.append(payload)

    ws = _Ws()
    await guest_ws_reject(ws, 4403, "invalid or revoked share token")
    assert ws.closed[0][0] == 4403
    guard = GuestWsGuard(ws, lambda: False, interval=0.01, on_frame=0.0, malformed_limit=2)
    assert await guard.share_ok_on_frame() is False
    assert guard.note_malformed() is False
    assert guard.note_malformed() is False
    assert guard.note_malformed() is True
    await guard.send_json({"ok": True})
    await guard.recheck_loop()
    assert any(code == 4403 for code, _reason in ws.closed)
    assert (4403, "share revoked or expired") in ws.closed
    assert guard.closed is True
    await guard.close(4403, "already closed")
    await guard.send_json({"ignored": True})
    assert len(ws.closed) == 2
    assert ws.sent == [{"ok": True}]

    allowed = True
    gated = GuestWsGuard(ws, lambda: True, send_gate=lambda: allowed)
    await gated.send_json({"before": True})
    allowed = False
    await gated.send_json({"after": True})
    assert gated.closed is True
    assert ws.sent == [{"ok": True}, {"before": True}]
    assert ws.closed[-1][0] == 4403


def test_host_refcount_touch_stale_connection_and_sid_cache(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.services.record.commands import RecordCommand
    from podcast_mcp.services.record.reducer import RecordStateError
    from podcast_mcp.services.record.service import (
        claim_connection,
        connection_holds,
        record_hub_key,
        release_connection,
        touch_connection,
    )
    from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID
    from podcast_mcp.services.session_sync.store_cache import drop_cached_stores_for_tests

    ws, room, _client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    hub = record_hub_key(ws.project)
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    first = RecordSessionService.active_session_id(ws.project)
    again = RecordSessionService.active_session_id(ws.project)
    assert first == again == room["session_id"]

    echo, _snap = svc.join(
        role="host",
        display_name="Host",
        client_id="host-ref",
        connection_id="h1",
        capabilities=["join", "monitor"],
    )
    assert echo["participant_id"] == HOST_PARTICIPANT_ID
    claim_connection(HOST_PARTICIPANT_ID, "h2", hub_key=hub)
    touch_connection(HOST_PARTICIPANT_ID, "h1", hub_key=hub)
    touch_connection(HOST_PARTICIPANT_ID, "missing", hub_key=hub)
    assert release_connection(HOST_PARTICIPANT_ID, "h1", hub_key=hub) is False
    assert connection_holds(hub, HOST_PARTICIPANT_ID, "h2")
    leave = RecordCommand.parse(
        command_type="Leave",
        payload={},
        client_id="leave-while-live",
        role="host",
        participant_id=HOST_PARTICIPANT_ID,
        client_seq=50,
    )
    still = svc.submit(leave, capabilities=["join", "monitor"], connection_id="h1")
    host = next(p for p in still["participants"] if p["participant_id"] == HOST_PARTICIPANT_ID)
    assert host["connected"] is True
    svc.disconnect(HOST_PARTICIPANT_ID, connection_id="h1")
    host = next(
        p for p in svc.snapshot()["participants"] if p["participant_id"] == HOST_PARTICIPANT_ID
    )
    assert host["connected"] is True
    svc.disconnect(HOST_PARTICIPANT_ID, connection_id="h2")
    host = next(
        p for p in svc.snapshot()["participants"] if p["participant_id"] == HOST_PARTICIPANT_ID
    )
    assert host["connected"] is False
    svc.disconnect(HOST_PARTICIPANT_ID)
    assert release_connection(HOST_PARTICIPANT_ID, "ghost", hub_key="no-hub") is True

    guest, _ = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Ava",
        client_id="g-ref",
        connection_id="g1",
        capabilities=["join", "monitor"],
    )
    pid = guest["participant_id"]
    touch_connection(pid, "g1", hub_key=hub)
    touch_connection(pid, "nope", hub_key=hub)
    assert release_connection(pid, "other", hub_key=hub) is False
    with pytest.raises(RecordStateError, match="stale_connection"):
        apply_record_ws_message(
            svc,
            {"type": "Record", "command_type": "Heartbeat", "payload": {}, "client_seq": 2},
            client_id="g-ref",
            role="guest",
            participant_id=pid,
            seq=2,
            capabilities=["join", "monitor"],
            connection_id="other",
        )
    echo, _seq = apply_record_ws_message(
        svc,
        {"type": "Record", "command_type": "Heartbeat", "payload": {}, "client_seq": 2},
        client_id="g-ref",
        role="guest",
        participant_id=pid,
        seq=2,
        capabilities=["join", "monitor"],
        connection_id="g1",
    )
    assert echo["command_type"] == "Heartbeat"
    echo2, _seq = apply_record_ws_message(
        svc,
        {"type": "Record", "command_type": "Heartbeat", "payload": {}, "client_seq": 2},
        client_id="g-ref",
        role="guest",
        participant_id=pid,
        seq=2,
        capabilities=["join", "monitor"],
        connection_id="g1",
    )
    assert echo2["command_type"] == "Heartbeat"
    svc.disconnect(pid, connection_id="g1")
    svc.disconnect(pid, connection_id="g1")
    drop_cached_stores_for_tests(kind="sync", variant="record_")


def test_share_common_token_and_manifest(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    from fastapi import HTTPException

    from podcast_mcp.gui.routes.share_common import (
        check_share_token,
        rate_limit_share,
        share_features_manifest,
    )
    from podcast_mcp.services.collaboration.share import ShareService
    from podcast_mcp.services.collaboration.share_registry import SHARE_KIND_RECORD
    from podcast_mcp.util.coded_error import AccessDeniedError, UnknownShareError
    from podcast_mcp.util.rate_limit import RateLimitDecision

    _isolate()
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    token = room["guest"]["token"]

    class _App:
        state = type("S", (), {})()

    class _Req:
        app = _App()

    manifest = share_features_manifest(_Req())
    assert "features" in manifest
    with pytest.raises(UnknownShareError) as missing:
        check_share_token("not-a-token")
    assert missing.value.code == "share_not_found"
    row = check_share_token(token, kind=SHARE_KIND_RECORD)
    assert row.get("session_id") == room["session_id"]
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.share_common.authorize_share_token",
        lambda **_k: type("D", (), {"allowed": False, "reason": "nope"})(),
    )
    with pytest.raises(AccessDeniedError) as denied:
        check_share_token(token, kind=SHARE_KIND_RECORD)
    assert str(denied.value) == "nope"
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.share_common.check_host_bucket",
        lambda *_a, **_k: RateLimitDecision(allowed=False, bucket="host_read", retry_after_sec=1.5),
    )
    with pytest.raises(HTTPException) as limited:
        rate_limit_share(token, "read")
    assert limited.value.status_code == 429


def test_host_ws_record_attach_error_and_fail_until(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from urllib.parse import quote

    ws, _created, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)

    attempts = []

    def boom(*_a, **_k):
        attempts.append(True)
        raise RecordStateError("boom")

    monkeypatch.setattr(
        "podcast_mcp.services.record.RecordSessionService.join",
        boom,
    )
    url = f"/api/host/ws?document_client_id=doc-test&path={quote(str(ws.path))}&client_id=host-fail&role=viewer&label=Host"
    with client.websocket_connect(url) as host:
        assert host.receive_json()["type"] == "Snapshot"
        err = _drain_until(host, lambda m: m.get("code") == "record_attach_failed")
        assert err["plane"] == "record"
        host.send_json({"type": "ViewerState", "snapshot": {"playhead_sec": 0}})
        msg = _drain_until(host, lambda m: m.get("type") == "Echo")
        assert msg["plane"] == "session"
        assert len(attempts) == 1


def _host_url(ws, client_id: str) -> str:
    from urllib.parse import quote

    return f"/api/host/ws?document_client_id=doc-test&path={quote(str(ws.path))}&client_id={client_id}&role=viewer&label=Host"


def _record_failed(message) -> bool:
    return message.get("plane") == "record" and message.get("code") == "record_attach_failed"


def test_host_ws_sends_a_no_room_record_frame_once(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed_premix(minimal_project, sample_wav)
    client = TestClient(create_app())
    monkeypatch.setattr("podcast_mcp.gui.routes.host.HOST_RECORD_ATTACH_POLL_S", 0.001)
    with client.websocket_connect(_host_url(ws, "host-none")) as host:
        none = _drain_until(
            host, lambda m: m.get("plane") == "record" and m.get("type") == "Snapshot"
        )
        assert none["snapshot"] is None
        extra = []
        for _ in range(40):
            host.send_json({"type": "ViewerState", "snapshot": {"playhead_sec": 0}})
            while True:
                msg = host.receive_json()
                if msg.get("type") == "Echo":
                    assert msg["plane"] == "session"
                    break
                extra.append(msg)
        # Forty round trips span many watch polls: no second record-plane frame of any kind.
        assert [m for m in extra if m.get("plane") == "record"] == []


def test_host_ws_watch_reports_an_unexpected_attach_error(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed_premix(minimal_project, sample_wav)
    client = TestClient(create_app())
    monkeypatch.setattr("podcast_mcp.gui.routes.host.HOST_RECORD_ATTACH_POLL_S", 0.05)

    def boom(*_a, **_k):
        raise RuntimeError("store exploded")

    monkeypatch.setattr("podcast_mcp.services.record.RecordSessionService.join", boom)
    with client.websocket_connect(_host_url(ws, "host-watch-boom")) as host:
        _drain_until(host, lambda m: m.get("plane") == "record" and m.get("snapshot", 1) is None)
        ShareService(ws).create_record_room()
        err = _drain_until(host, _record_failed, n=60)
        assert err["detail"] == "store exploded"


def test_host_ws_watch_reports_a_failed_session_lookup(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed_premix(minimal_project, sample_wav)
    client = TestClient(create_app())
    monkeypatch.setattr("podcast_mcp.gui.routes.host.HOST_RECORD_ATTACH_POLL_S", 0.05)
    with client.websocket_connect(_host_url(ws, "host-lookup-boom")) as host:
        _drain_until(host, lambda m: m.get("plane") == "record" and m.get("snapshot", 1) is None)

        def boom(*_a, **_k):
            raise RuntimeError("lookup exploded")

        monkeypatch.setattr(
            "podcast_mcp.services.record.RecordSessionService.started_session_id",
            staticmethod(boom),
        )
        err = _drain_until(host, _record_failed, n=60)
        assert err["detail"] == "lookup exploded"


def test_host_ws_reattaches_when_record_session_changes(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from urllib.parse import quote

    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    monkeypatch.setattr("podcast_mcp.gui.routes.host.HOST_RECORD_ATTACH_POLL_S", 0.05)
    url = f"/api/host/ws?document_client_id=doc-test&path={quote(str(ws.path))}&client_id=host-flip&role=viewer&label=Host"

    def record_echo(message):
        return message.get("plane") == "record" and message.get("type") == "Echo"

    with client.websocket_connect(url) as host:
        before = _drain_until(host, record_echo)
        assert before["snapshot"]["session_id"] == room["session_id"]

        new_room = ShareService(ws).create_record_room()

        after = _drain_until(host, record_echo, n=40)
        assert after["snapshot"]["session_id"] == new_room["session_id"]
        assert after["snapshot"]["state"] == "lobby"


def test_host_ws_teardown_survives_record_disconnect_error(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, removed_session_clients
):
    import contextlib
    from urllib.parse import quote

    from podcast_mcp.gui.routes import host as session_routes
    from podcast_mcp.gui.routes.guest_ws_common import WsTaskSet
    from podcast_mcp.services.record.service import record_hub_key
    from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID
    from podcast_mcp.services.session_sync.hub import get_hub

    ws, _created, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    spawned = []

    class _SpyTaskSet(WsTaskSet):
        def spawn(self, coro):
            task = super().spawn(coro)
            spawned.append(task)
            return task

    monkeypatch.setattr(session_routes, "WsTaskSet", _SpyTaskSet)
    disconnects = []

    def _locked(self, participant_id, *, connection_id=None):
        disconnects.append(participant_id)
        raise RuntimeError("database is locked")

    monkeypatch.setattr(RecordSessionService, "disconnect", _locked)
    url = f"/api/host/ws?document_client_id=doc-test&path={quote(str(ws.path))}&client_id=host-lock&role=viewer&label=Host"
    with contextlib.suppress(RuntimeError):
        with client.websocket_connect(url) as host:
            assert host.receive_json()["type"] == "Snapshot"
            _drain_until(
                host, lambda m: m.get("plane") == "record" and m.get("snapshot") is not None
            )
    hub = get_hub()
    assert disconnects == [HOST_PARTICIPANT_ID]
    # remove_client runs in the inner finally even though disconnect raised.
    assert removed_session_clients == ["host-lock"]
    assert len(spawned) >= 2  # session hub pump + record pump
    assert all(task.done() for task in spawned)
    assert hub.listener_count(str(ws.project.workspace_path())) == 0
    assert hub.listener_count(record_hub_key(ws.project)) == 0


def _remove(client, ws, pid: str) -> None:
    response = client.post(
        "/api/record/command",
        json={
            "path": str(ws.path),
            "command_type": "RemoveParticipant",
            "payload": {"participant_id": pid},
        },
    )
    assert response.status_code == 200, response.text


def _join_two(client, token: str):
    """Join Ava and Bea on one token; return (ava_echo, bea_echo)."""
    with client.websocket_connect(f"/api/rec/{token}/ws") as ava:
        _join(ava, name="Ava")
        a = _drain_until(ava, lambda m: m.get("type") == "Echo")
    with client.websocket_connect(f"/api/rec/{token}/ws") as bea:
        _join(bea, name="Bea")
        b = _drain_until(bea, lambda m: m.get("type") == "Echo")
    return a, b


def test_removed_invite_refuses_new_identity_while_other_guest_continues(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws") as ava:
        _join(ava, name="Ava")
        a = _drain_until(ava, lambda m: m.get("type") == "Echo")
        with client.websocket_connect(f"/api/rec/{token}/ws") as bea:
            _join(bea, name="Bea")
            b = _drain_until(bea, lambda m: m.get("type") == "Echo")
            _remove(client, ws, a["participant_id"])
            with client.websocket_connect(f"/api/rec/{token}/ws") as fresh:
                _join(fresh, name="Cy")
                err = _drain_until(fresh, lambda m: m.get("type") == "Error")
                assert err["code"] == "invite_closed"
            bea.send_json(
                {"type": "Record", "command_type": "Heartbeat", "payload": {}, "client_seq": 2}
            )
            _drain_until(bea, lambda m: m.get("command_type") == "Heartbeat")
    with client.websocket_connect(f"/api/rec/{token}/ws") as again:
        _join(again, name="Bea", participant_id=b["participant_id"], lease=b["lease"])
        echo = _drain_until(again, lambda m: m.get("type") == "Echo")
        assert echo["participant_id"] == b["participant_id"]


def test_removed_invite_omitting_lease_is_refused_over_relay(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    a, _b = _join_two(client, token)
    _remove(client, ws, a["participant_id"])
    relay = {"x-sharecut-relayed": "1"}
    with client.websocket_connect(f"/api/rec/{token}/ws", headers=relay) as fresh:
        _join(fresh, name="Cy")
        err = _drain_until(fresh, lambda m: m.get("type") == "Error")
        assert err["code"] == "invite_closed"
    with client.websocket_connect(f"/api/rec/{token}/ws", headers=relay) as old:
        _join(old, name="Ava", participant_id=a["participant_id"], lease=a["lease"])
        err = _drain_until(old, lambda m: m.get("type") == "Error")
        assert err["code"] == "participant_removed"


def test_invite_closure_survives_runtime_reset(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    a, b = _join_two(client, token)
    _remove(client, ws, a["participant_id"])
    reset_record_runtime_for_tests()
    client = TestClient(create_app())
    with client.websocket_connect(f"/api/rec/{token}/ws") as fresh:
        _join(fresh, name="Cy")
        err = _drain_until(fresh, lambda m: m.get("type") == "Error")
        assert err["code"] == "invite_closed"
    with client.websocket_connect(f"/api/rec/{token}/ws") as again:
        _join(again, name="Bea", participant_id=b["participant_id"], lease=b["lease"])
        echo = _drain_until(again, lambda m: m.get("type") == "Echo")
        assert echo["participant_id"] == b["participant_id"]


def test_invite_closure_is_scoped_to_the_removed_participants_token(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    a, _b = _join_two(client, token)
    _remove(client, ws, a["participant_id"])
    new = ShareService(ws).create_record_token(role="guest", session_id=room["session_id"])
    for tok in (new["token"], room["producer"]["token"]):
        with client.websocket_connect(f"/api/rec/{tok}/ws") as sock:
            _join(sock, name="Dee")
            echo = _drain_until(sock, lambda m: m.get("type") == "Echo")
            assert echo["participant_id"]


def test_expired_lease_on_closed_invite_cannot_mint(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    a, b = _join_two(client, token)
    _remove(client, ws, a["participant_id"])
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    svc._participants.revoke(b["participant_id"], session_id=room["session_id"])
    with client.websocket_connect(f"/api/rec/{token}/ws") as sock:
        _join(sock, name="Bea", participant_id=b["participant_id"], lease=b["lease"])
        err = _drain_until(sock, lambda m: m.get("type") == "Error")
        assert err["code"] == "invalid_lease"
        _join(sock, name="Bea", seq=2)
        err = _drain_until(sock, lambda m: m.get("type") == "Error")
        assert err["code"] == "invite_closed"


def test_unaffected_guest_keeper_status_after_invite_closed(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    a, b = _join_two(client, token)
    _remove(client, ws, a["participant_id"])
    ok = client.get(
        f"/api/rec/{token}/upload",
        headers={"X-Record-Participant": b["participant_id"], "X-Record-Lease": b["lease"]},
    )
    assert ok.status_code == 200, ok.text
    gone = client.get(
        f"/api/rec/{token}/upload",
        headers={"X-Record-Participant": a["participant_id"], "X-Record-Lease": a["lease"]},
    )
    assert gone.status_code == 403


def test_client_visible_authz_codes_cover_join_refusals():
    assert {"participant_removed", "invalid_lease", "invite_closed"} == CLIENT_VISIBLE_AUTHZ_CODES


def test_invite_closed_closes_the_socket_with_4403(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    a, _b = _join_two(client, token)
    _remove(client, ws, a["participant_id"])
    with client.websocket_connect(f"/api/rec/{token}/ws") as fresh:
        _join(fresh, name="Cy")
        err = _drain_until(fresh, lambda m: m.get("type") == "Error")
        assert err["code"] == "invite_closed"
        with pytest.raises(WebSocketDisconnect) as closed:
            fresh.receive_json()
        assert closed.value.code == 4403


def test_join_mint_raises_invite_closed(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    share_id = room["guest"]["id"]
    a, _b = _join_two(client, token)
    _remove(client, ws, a["participant_id"])
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    assert svc.invite_closed(share_id) is InviteClosure.REMOVED
    assert svc.invite_closed(room["producer"]["id"]) is None
    with pytest.raises(RecordAuthzError, match="invite_closed"):
        svc.join(
            share_id=share_id,
            role="guest",
            display_name="Cy",
            client_id="c1",
            connection_id="conn1",
        )


def test_host_mux_record_io_is_off_loop_and_all_frames_use_guard(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import asyncio
    from contextvars import ContextVar
    from urllib.parse import quote

    from fastapi import WebSocket

    from podcast_mcp.gui.routes.guest_ws_common import GuestWsGuard
    from podcast_mcp.services.record import host_attach

    ws, _room_info, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    calls = []
    for name in ("join", "disconnect"):
        original = getattr(RecordSessionService, name)

        def spy(self, *args, _name=name, _original=original, **kwargs):
            try:
                asyncio.get_running_loop()
                on_loop = True
            except RuntimeError:
                on_loop = False
            calls.append((_name, on_loop))
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(RecordSessionService, name, spy)
    route = host_attach.route_record_ws_message

    def dispatch(*args, **kwargs):
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        calls.append(("dispatch", False))
        return route(*args, **kwargs)

    monkeypatch.setattr(host_attach, "route_record_ws_message", dispatch)
    guarded = ContextVar("guarded", default=False)
    original_guard_send = GuestWsGuard.send_json
    original_send = WebSocket.send_json
    frames = []

    async def through_guard(self, payload):
        mark = guarded.set(True)
        try:
            await original_guard_send(self, payload)
        finally:
            guarded.reset(mark)

    async def checked_send(self, payload, *args, **kwargs):
        assert guarded.get()
        assert payload["plane"] in {"session", "document", "record"}
        frames.append(payload)
        await original_send(self, payload, *args, **kwargs)

    monkeypatch.setattr(GuestWsGuard, "send_json", through_guard)
    monkeypatch.setattr(WebSocket, "send_json", checked_send)
    url = f"/api/host/ws?path={quote(str(ws.path))}&client_id=owner&document_client_id=doc-owner"
    with client.websocket_connect(url) as socket:
        _drain_until(
            socket, lambda frame: frame.get("plane") == "record" and frame.get("type") == "Snapshot"
        )
        socket.send_json(
            {"type": "Record", "command_type": "Heartbeat", "payload": {}, "client_seq": 10}
        )
        echo = _drain_until(
            socket,
            lambda frame: frame.get("command_type") == "Heartbeat" and frame.get("type") == "Echo",
        )
        assert echo["client_id"] == "owner"
    assert {name for name, _ in calls} == {"join", "dispatch", "disconnect"}
    assert not any(on_loop for _, on_loop in calls)
    record_frames = [frame for frame in frames if frame["plane"] == "record"]
    assert [frame["type"] for frame in record_frames[:2]] == ["Echo", "Snapshot"]


@pytest.mark.parametrize("stage", ["constructor", "snapshot"])
def test_guest_record_setup_crash_is_private_and_releases_admission(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, caplog, stage
):
    from podcast_mcp.gui.routes import record_share
    from podcast_mcp.services.record.state import RecordSnapshot
    from podcast_mcp.services.remote_mcp.limits import (
        get_host_limiters,
        reset_host_limiters_for_tests,
    )

    monkeypatch.setenv("PODCAST_GUEST_WS_CONCURRENT", "1")
    reset_host_limiters_for_tests()
    _ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    diagnostic = "secret phrase /private/host/a"

    def fail(*_args, **_kwargs):
        if stage == "snapshot":
            return RecordSnapshot.model_validate({"state": diagnostic})
        raise ValueError(diagnostic)

    if stage == "constructor":
        monkeypatch.setattr(record_share, "RecordSessionService", fail)
    else:
        monkeypatch.setattr(RecordSessionService, "snapshot", fail)
    with pytest.raises(WebSocketDisconnect) as failure:
        with client.websocket_connect(f"/api/rec/{token}/ws") as socket:
            if stage == "snapshot":
                _join(socket, name="Ava")
            socket.receive_json()
    from podcast_mcp.gui.routes.guest_errors import GUEST_INTERNAL_ERROR

    assert failure.value.code == 1011
    assert failure.value.reason == GUEST_INTERNAL_ERROR
    assert diagnostic in str([r.exc_info[1] for r in caplog.records if r.exc_info])
    limiter = get_host_limiters().guest_ws_concurrent
    assert limiter.try_enter(token).allowed
    limiter.exit(token)


@pytest.mark.parametrize("error_type", [ValueError, PermissionError, RuntimeError])
def test_guest_record_command_crash_closes_safely_and_disconnects(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, caplog, error_type
):
    from podcast_mcp.services.record import guest_attach, record_hub_key
    from podcast_mcp.services.session_sync import get_hub

    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    diagnostic = "private secret phrase /private/host/record.sqlite"

    def fail(*_args, **_kwargs):
        raise error_type(diagnostic)

    monkeypatch.setattr(guest_attach, "route_record_ws_message", fail)
    with pytest.raises(WebSocketDisconnect) as failure:
        with client.websocket_connect(f"/api/rec/{token}/ws") as socket:
            _join(socket, name="Ava")
            echo = _drain_until(socket, lambda msg: msg.get("type") == "Echo")
            _drain_until(socket, lambda msg: msg.get("type") == "Snapshot")
            socket.send_json({"type": "Record", "command_type": "Heartbeat", "client_seq": 2})
            for _ in range(20):
                frame = socket.receive_json()
                assert diagnostic not in str(frame)
    from podcast_mcp.gui.routes.guest_errors import GUEST_INTERNAL_ERROR

    assert failure.value.code == 1011
    assert failure.value.reason == GUEST_INTERNAL_ERROR
    assert diagnostic in str([r.exc_info[1] for r in caplog.records if r.exc_info])
    people = RecordSessionService(ws.project, session_id=room["session_id"]).snapshot()[
        "participants"
    ]
    assert (
        next(p for p in people if p["participant_id"] == echo["participant_id"])["connected"]
        is False
    )
    assert get_hub().listener_count(record_hub_key(ws.project)) == 0


def test_guest_record_state_refusal_redacts_paths_and_keeps_socket_usable(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.services.record import guest_attach

    _ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    original = guest_attach.route_record_ws_message
    refuse = True

    def dispatch(*args, **kwargs):
        nonlocal refuse
        if refuse:
            refuse = False
            raise RecordStateError("not ready /private/host/project.json")
        return original(*args, **kwargs)

    monkeypatch.setattr(guest_attach, "route_record_ws_message", dispatch)
    with client.websocket_connect(f"/api/rec/{room['guest']['token']}/ws") as socket:
        _join(socket, name="Ava")
        _drain_until(socket, lambda msg: msg.get("type") == "Snapshot")
        command = {"type": "Record", "command_type": "Heartbeat", "client_seq": 2}
        socket.send_json(command)
        frame = _drain_until(socket, lambda msg: msg.get("type") == "Error")
        assert frame == {
            "plane": "record",
            "type": "Error",
            "code": "invalid_state",
            "detail": GENERIC_GUEST_MESSAGE,
            "error_code": "record_state_refused",
        }
        socket.send_json(command)
        assert (
            _drain_until(socket, lambda msg: msg.get("command_type") == "Heartbeat")["type"]
            == "Echo"
        )


def test_guest_record_input_refusal_hides_payload_and_keeps_socket_usable(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    with client.websocket_connect(f"/api/rec/{room['guest']['token']}/ws") as socket:
        _join(socket, name="Ava")
        _drain_until(socket, lambda msg: msg.get("type") == "Snapshot")
        socket.send_json(
            {
                "type": "Record",
                "command_type": "Heartbeat",
                "client_seq": "private secret phrase /private/host/project.json",
            }
        )
        frame = _drain_until(socket, lambda msg: msg.get("type") == "Error")
        assert frame == {
            "plane": "record",
            "type": "Error",
            "code": "invalid_state",
            "detail": GENERIC_GUEST_MESSAGE,
            "error_code": "invalid_record_request",
        }
        socket.send_json({"type": "Record", "command_type": "Heartbeat", "client_seq": 2})
        assert (
            _drain_until(socket, lambda msg: msg.get("command_type") == "Heartbeat")["type"]
            == "Echo"
        )


@pytest.mark.parametrize("busy_type", ["sqlite", "timeout"])
def test_guest_record_busy_command_keeps_socket_usable(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, busy_type
):
    import sqlite3

    from filelock import Timeout

    from podcast_mcp.services.record import guest_attach

    _ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    original = guest_attach.route_record_ws_message
    refuse = True

    def dispatch(*args, **kwargs):
        nonlocal refuse
        if refuse:
            refuse = False
            raise (
                sqlite3.OperationalError("database is locked")
                if busy_type == "sqlite"
                else Timeout("/private/host/record.lock")
            )
        return original(*args, **kwargs)

    monkeypatch.setattr(guest_attach, "route_record_ws_message", dispatch)
    with client.websocket_connect(f"/api/rec/{room['guest']['token']}/ws") as socket:
        _join(socket, name="Ava")
        _drain_until(socket, lambda msg: msg.get("type") == "Snapshot")
        command = {"type": "Record", "command_type": "Heartbeat", "client_seq": 2}
        socket.send_json(command)
        frame = _drain_until(socket, lambda msg: msg.get("type") == "Error")
        assert frame == {
            "plane": "record",
            "type": "Error",
            "code": "invalid_state",
            "detail": "This project is busy; try again.",
            "error_code": "project_busy",
        }
        socket.send_json(command)
        assert (
            _drain_until(socket, lambda msg: msg.get("command_type") == "Heartbeat")["type"]
            == "Echo"
        )


def test_open_old_guest_socket_closes_after_remint(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.gui.routes import guest_ws_common

    monkeypatch.setattr(guest_ws_common, "GUEST_SHARE_RECHECK_S", 0.2)
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws") as sock:
        _join(sock, name="Ava")
        _drain_until(sock, lambda m: m.get("type") == "Echo")
        ShareService(ws).create_record_room()
        with pytest.raises(WebSocketDisconnect) as closed:
            for _ in range(200):
                sock.receive_json()
        assert closed.value.code == 4403


def test_room_tone_round_reaches_guests_and_guests_cannot_request_it(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    with client.websocket_connect(f"/api/rec/{room['guest']['token']}/ws") as guest:
        _join(guest, name="Ava")
        _drain_until(guest, lambda m: m.get("type") == "Snapshot")
        guest.send_json(
            {
                "type": "Record",
                "command_type": "RoomToneCountdown",
                "payload": {},
                "client_seq": 2,
            }
        )
        err = _drain_until(guest, lambda m: m.get("type") == "Error")
        assert err["code"] == "forbidden"
        posted = client.post(
            "/api/record/command",
            json={"path": str(ws.path), "command_type": "RoomToneCountdown", "payload": {}},
        )
        assert posted.status_code == 200, posted.text
        applied = _drain_until(
            guest,
            lambda m: (
                m.get("type") == "Applied"
                and (m.get("snapshot") or {}).get("room_tone") is not None
            ),
        )
        snap = applied["snapshot"]
        assert snap["room_tone"]["round"] == 1
        assert snap["room_tone"]["duration_ms"] == 60_000
        assert 0 < snap["countdown_left_ms"] <= 60_000
        assert snap["state"] == "lobby"


def test_target_is_host_only_and_hidden_from_guests(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    with client.websocket_connect(f"/api/rec/{room['guest']['token']}/ws") as guest:
        _join(guest, name="Ava")
        joined = _drain_until(guest, lambda m: m.get("type") == "Snapshot")
        assert "target" not in joined["snapshot"]
        guest.send_json(
            {
                "type": "Record",
                "command_type": "SetTarget",
                "payload": {"target": {"kind": "end"}},
                "client_seq": 2,
            }
        )
        err = _drain_until(guest, lambda m: m.get("type") == "Error")
        assert err["code"] == "forbidden"
        posted = client.post(
            "/api/record/command",
            json={
                "path": str(ws.path),
                "command_type": "SetTarget",
                "payload": {"target": {"kind": "end"}},
            },
        )
        assert posted.status_code == 200, posted.text
        assert posted.json()["target"] == {"kind": "end"}
        applied = _drain_until(
            guest,
            lambda m: m.get("type") == "Applied" and m["command"]["type"] == "SetTarget",
        )
        assert "target" not in applied["snapshot"]
        started = client.post(
            "/api/record/command",
            json={
                "path": str(ws.path),
                "command_type": "SetTarget",
                "payload": {"target": {"kind": "start"}},
            },
        )
        assert started.status_code == 200, started.text


def test_http_set_target_refusals_name_the_field(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, _, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)

    def build(project):
        project.tracks.append(Track(id="host", label="Host", role=TrackRole.DIALOGUE))
        project.sources.append(
            SourceRecording(id="src-base", path="raw/base.wav", duration_sec=10.0)
        )
        project.clips.append(
            Clip(
                id="base",
                track_id="host",
                source_id="src-base",
                source_start=0.0,
                source_end=10.0,
                timeline_start=0.0,
            )
        )

    ws.mutate("seed", "seeded", build)
    cases = [
        ({"kind": "insert", "at_sec": -1}, "at_sec"),
        ({"kind": "replace", "from_sec": 1, "to_sec": 2, "track_ids": ["ghost"]}, "track_ids"),
        ({"kind": "replace", "from_sec": 8, "to_sec": 12, "track_ids": ["host"]}, "to_sec"),
        ({"kind": "replace", "from_sec": 5, "to_sec": 2, "track_ids": ["host"]}, "to_sec"),
    ]
    for target, field in cases:
        refused = client.post(
            "/api/record/command",
            json={"path": str(ws.path), "command_type": "SetTarget", "payload": {"target": target}},
        )
        assert refused.status_code == 400, refused.text
        assert field in refused.text
        assert "invalid record payload" not in refused.text
    for payload in ({}, {"target": None}, {"target": 3}):
        refused = client.post(
            "/api/record/command",
            json={"path": str(ws.path), "command_type": "SetTarget", "payload": payload},
        )
        assert refused.status_code == 400, refused.text
        assert "target:" in refused.text
    for bare in ("insert", "replace", "middle", "End", '{"kind": "insert", "at_sec": 5}'):
        refused = client.post(
            "/api/record/command",
            json={"path": str(ws.path), "command_type": "SetTarget", "payload": {"target": bare}},
        )
        assert refused.status_code == 400, refused.text
        assert "target: pass" in refused.text and "start" in refused.text
    for bare in ("start", "end"):
        bare_ok = client.post(
            "/api/record/command",
            json={"path": str(ws.path), "command_type": "SetTarget", "payload": {"target": bare}},
        )
        assert bare_ok.status_code == 200, bare_ok.text
        assert bare_ok.json()["target"] == {"kind": bare}
    far = {"kind": "insert", "at_sec": 500.0}
    ok = client.post(
        "/api/record/command",
        json={"path": str(ws.path), "command_type": "SetTarget", "payload": {"target": far}},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["target"] == far


def test_a_failed_record_pump_and_the_task_label_name_the_share_not_the_token(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, caplog
):
    from podcast_mcp.services.record import guest_attach

    monkeypatch.setenv(
        "PODCAST_SHARE_IDENTITY", str(tmp_workspace.parent / "share_identity.sqlite")
    )
    monkeypatch.setenv(
        "PODCAST_SHARE_REGISTRY", str(tmp_workspace.parent / "share_registry.sqlite")
    )
    _ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]

    real = guest_attach.filter_record_event_for_guest

    def fail_after_join(event, **kwargs):
        if event.get("type") == "Snapshot":
            return real(event, **kwargs)
        raise RuntimeError("pump broke")

    monkeypatch.setattr(guest_attach, "filter_record_event_for_guest", fail_after_join)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/api/rec/{token}/ws") as socket:
            _join(socket, name="Ava")
            _drain_until(socket, lambda msg: msg.get("type") == "Snapshot")
            socket.send_json(
                {
                    "type": "Record",
                    "command_type": "Consent",
                    "payload": {"accepted": True},
                    "client_seq": 2,
                }
            )
            for _ in range(20):
                socket.receive_json()

    pump = [r for r in caplog.records if r.getMessage().startswith("record pump failed")]
    assert pump
    assert all(token not in r.getMessage() and "share=" in r.getMessage() for r in pump)
    assert token[:8] not in caplog.text


def _refusal(sock) -> dict:
    """The server's answer to a Join: the Error that refuses it, or the Echo that admitted it."""
    answer = _drain_until(sock, lambda m: m.get("type") in ("Error", "Echo"))
    assert answer["type"] == "Error", f"the join was admitted: {answer}"
    return answer


def _forget_binding(ws, room, participant_id: str) -> None:
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    with svc._participants._lock:
        svc._participants._conn.execute(
            "DELETE FROM record_participant_leases WHERE participant_id = ?", (participant_id,)
        )


def test_a_removal_with_no_known_link_closes_every_invite(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    host_client = TestClient(create_app(served_project=Path(ws.path)))
    token = room["guest"]["token"]
    a, b = _join_two(client, token)
    _remove(client, ws, a["participant_id"])
    _forget_binding(ws, room, a["participant_id"])

    with client.websocket_connect(f"/api/rec/{token}/ws") as old:
        _join(old, name="Ava", participant_id=a["participant_id"], lease=a["lease"])
        err = _refusal(old)
        assert err["code"] == "participant_removed"
    for tok in (token, room["producer"]["token"]):
        with client.websocket_connect(f"/api/rec/{tok}/ws") as fresh:
            _join(fresh, name="Cy")
            err = _refusal(fresh)
            assert err["code"] == "invite_closed"
            with pytest.raises(WebSocketDisconnect) as closed:
                fresh.receive_json()
            assert closed.value.code == 4403

    listed = host_client.get("/api/shares", params={"path": str(ws.path)}).json()["shares"]
    record_rows = [row for row in listed if row["kind"] == "record"]
    assert len(record_rows) == 2
    assert all(row["invite_closed"] is True for row in record_rows)

    before = {row["token"] for row in record_rows}
    refused = host_client.post(f"/api/shares/record/{token}/replace", json={"path": str(ws.path)})
    assert refused.status_code == 409
    assert "Start a new room" in refused.text
    after = host_client.get("/api/shares", params={"path": str(ws.path)}).json()["shares"]
    assert {row["token"] for row in after if row["kind"] == "record"} == before

    fresh_room = ShareService(ws).create_record_room()
    with client.websocket_connect(f"/api/rec/{fresh_room['guest']['token']}/ws") as sock:
        _join(sock, name="Dee")
        echo = _drain_until(sock, lambda m: m.get("type") == "Echo")
        assert echo["participant_id"]
    assert b["participant_id"] != echo["participant_id"]


def test_the_host_is_never_the_unknown_removal(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    svc.join(role="host", display_name="Host", client_id="host", connection_id="h1")
    refused = client.post(
        "/api/record/command",
        json={
            "path": str(ws.path),
            "command_type": "RemoveParticipant",
            "payload": {"participant_id": "p_host"},
        },
    )
    assert refused.status_code == 400
    assert refused.json() == {"detail": "invalid record payload"}

    def mark_host_removed(raw):
        raw = dict(raw or {})
        raw["participants"] = [
            {**p, "removed": True} if p["participant_id"] == "p_host" else p
            for p in raw["participants"]
        ]
        return raw

    svc._store.mutate_snapshot(mark_host_removed)
    assert svc.invite_closed(room["guest"]["id"]) is None
    assert svc.invite_closed(room["producer"]["id"]) is None


def test_a_lease_does_not_cross_links(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    a, _b = _join_two(client, room["guest"]["token"])
    with client.websocket_connect(f"/api/rec/{room['producer']['token']}/ws") as sock:
        _join(sock, name="Ava", participant_id=a["participant_id"], lease=a["lease"])
        err = _drain_until(sock, lambda m: m.get("type") == "Error")
        assert err["code"] == "invalid_lease"
    crossed = client.get(
        f"/api/rec/{room['producer']['token']}/upload",
        headers={"X-Record-Participant": a["participant_id"], "X-Record-Lease": a["lease"]},
    )
    assert crossed.status_code == 403


def test_a_guest_on_an_old_link_cannot_land_in_the_new_room(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, old, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    share = ShareService(ws)
    stale_calls = []

    def keep_old_links(self, session_id):
        stale_calls.append(session_id)
        return []

    monkeypatch.setattr(ShareService, "_revoke_room_tokens", keep_old_links)
    with pytest.raises(RecordStaleLinksError) as stale:
        share.create_record_room()
    new = stale.value.room
    assert stale_calls == [old["session_id"]]
    assert lookup_share(old["guest"]["token"], kind="record")["session_id"] == old["session_id"]

    with client.websocket_connect(f"/api/rec/{old['guest']['token']}/ws") as late:
        _join(late, name="Latecomer")
        err = _refusal(late)
        assert err["code"] == "invite_closed"
    svc = RecordSessionService(ws.project, session_id=new["session_id"])
    assert [p.display_name for p in svc._model().participants] == []
    with svc._participants._lock:
        minted = svc._participants._conn.execute(
            "SELECT COUNT(*) FROM record_participant_leases"
        ).fetchone()[0]
    assert minted == 0

    old_svc = RecordSessionService(ws.project, session_id=old["session_id"])
    raced = RecordCommand.parse(
        command_type="Join",
        payload={"display_name": "Racer", "participant_id": "p_race"},
        client_id="record-join:race:race",
        role="guest",
        participant_id="p_race",
        client_seq=1,
    )
    with pytest.raises(RecordAuthzError, match="invite_closed"):
        old_svc.submit(raced, capabilities=["join", "monitor"])


def test_a_new_room_forgets_the_old_rooms_participants(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, old, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    a, _b = _join_two(client, old["guest"]["token"])
    new = ShareService(ws).create_record_room()
    old_svc = RecordSessionService(ws.project, session_id=old["session_id"])
    new_svc = RecordSessionService(ws.project, session_id=new["session_id"])
    assert (
        old_svc._participants.invites_of({a["participant_id"]}, session_id=old["session_id"]) == {}
    )
    assert not new_svc.verify_lease(a["participant_id"], a["lease"], share_id=new["guest"]["id"])


def test_two_clients_without_a_client_id_do_not_collide(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws") as ava:
        _join(ava, name="Ava")
        _drain_until(ava, lambda m: m.get("type") == "Echo")
        with client.websocket_connect(f"/api/rec/{token}/ws") as bea:
            _join(bea, name="Bea")
            _drain_until(bea, lambda m: m.get("type") == "Echo")
            for sock in (ava, bea):
                sock.send_json(
                    {
                        "type": "Record",
                        "command_type": "Consent",
                        "payload": {"accepted": True},
                        "client_seq": 2,
                    }
                )
            _drain_until(ava, lambda m: m.get("command_type") == "Consent")
            _drain_until(bea, lambda m: m.get("command_type") == "Consent")
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    consents = [row for row in svc._store.commands_after(0) if row["type"] == "Consent"]
    assert len({row["client_id"] for row in consents}) == 2
    assert all(row["client_id"].startswith("rec-") for row in consents)
    assert all(token[:8] not in row["client_id"] for row in svc._store.commands_after(0))


def test_unnamed_record_guests_are_called_guest(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    # A real coolname adjective whose first six letters also name a snapshot field.
    guest_slug = "reasonable-synthetic-guest"
    slugs = iter((guest_slug, "careful-synthetic-producer"))
    monkeypatch.setattr(
        "podcast_mcp.services.collaboration.share_registry.generate_slug",
        lambda _word_count: next(slugs),
    )
    _ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    assert token == guest_slug
    with client.websocket_connect(f"/api/rec/{token}/ws") as sock:
        sock.send_json({"type": "Record", "command_type": "Join", "payload": {}, "client_seq": 1})
        snap = _drain_until(sock, lambda m: m.get("type") == "Snapshot")
    names = [p["display_name"] for p in snap["snapshot"]["participants"] if p["role"] == "guest"]
    assert names == ["Guest"]
    assert token not in str(snap)


def test_a_guest_who_reopens_the_link_keeps_their_name_in_the_room(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws") as sock:
        _join(sock, name="Tess")
        echo = _drain_until(sock, lambda m: m.get("type") == "Echo")
    pid, lease = echo["participant_id"], echo["lease"]
    with client.websocket_connect(f"/api/rec/{token}/ws") as sock:
        stand_in = {"display_name": "Guest", "placeholder": True}
        stand_in |= {"participant_id": pid, "lease": lease}
        sock.send_json({"type": "Record", "command_type": "Join", "payload": stand_in})
        snap = _drain_until(sock, lambda m: m.get("type") == "Snapshot")
    me = next(p for p in snap["snapshot"]["participants"] if p["participant_id"] == pid)
    assert me["display_name"] == "Tess"


# --- producer look-in (observe=1) -------------------------------------------------------------


def _observe(client, room, *, client_id: str = "obs-1", token: str | None = None):
    tok = token or room["producer"]["token"]
    return client.websocket_connect(f"/api/rec/{tok}/ws?client_id={client_id}&observe=1")


def _room_svc(ws, room) -> RecordSessionService:
    return RecordSessionService(ws.project, session_id=room["session_id"])


def _watchers_waiter(svc: RecordSessionService, monkeypatch, *, secs: float = 5.0):
    """Return ``wait(n)``, which blocks on the room's own publishes until the count is ``n``."""
    import threading

    from podcast_mcp.services.record.service import watcher_count
    from podcast_mcp.services.session_sync import get_hub

    hub = get_hub()
    original = hub.publish
    changed = threading.Condition()

    def publish(key, event):
        original(key, event)
        with changed:
            changed.notify_all()

    monkeypatch.setattr(hub, "publish", publish)

    def wait(n: int) -> None:
        with changed:
            ok = changed.wait_for(lambda: watcher_count(svc._hub_key, svc.session_id) == n, secs)
        assert ok, f"watchers never reached {n}"

    return wait


def _record_command(msg_type: str, payload=None, seq: int = 2) -> dict:
    return {"type": "Record", "command_type": msg_type, "payload": payload or {}, "client_seq": seq}


def _start_take_with_notes(ws, room) -> RecordSessionService:
    svc = _room_svc(ws, room)
    svc.join(
        role="host",
        display_name="Host",
        client_id="record-join:host",
        connection_id="host-conn",
    )
    ctrl = RecordControlService(ws)
    ctrl.submit_host("SetGuestsSeeNotes", {"enabled": True})
    ctrl.start()
    ctrl.submit_host("Comment", {"id": "live-note1", "body": "private note for the host"})
    ctrl.marker()
    return svc


def test_observer_gets_only_the_filtered_snapshot_mid_take(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = _start_take_with_notes(ws, room)
    with _observe(client, room) as obs:
        first = obs.receive_json()
        assert set(first) == {"plane", "type", "snapshot"}
        assert first["type"] == "Snapshot"
        snap = first["snapshot"]
        assert snap["state"] == "recording"
        assert snap["watchers"] == 1
        assert "target" not in snap
        assert snap["comments"] == []
        assert "private note" not in str(first)
        assert "lease" not in str(first).lower()
        assert svc.snapshot()["watchers"] == 1


def test_observer_may_only_join(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = _room_svc(ws, room)
    with _observe(client, room) as obs:
        assert obs.receive_json()["snapshot"]["watchers"] == 1
        for kind in ("Heartbeat", "Comment", "Consent", "Signal"):
            obs.send_json(_record_command(kind))
            assert obs.receive_json() == {"plane": "record", "type": "Error", "code": "join_first"}
        obs.send_json({"type": "ping"})
        assert obs.receive_json()["code"] == "join_first"
        assert svc.snapshot()["watchers"] == 1


def test_observer_never_sees_a_signal_or_other_frame_types(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.services.record.service import record_hub_key
    from podcast_mcp.services.session_sync import get_hub

    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = _room_svc(ws, room)
    hub_key = record_hub_key(ws.project)
    with _observe(client, room) as obs:
        obs.receive_json()
        hub = get_hub()
        hub.publish(hub_key, {"plane": "record", "type": "Signal", "to": "p_x", "payload": {}})
        hub.publish(hub_key, {"plane": "record", "type": "Echo", "participant_id": "p_x"})
        hub.publish(hub_key, {"plane": "record", "type": "Heartbeat"})
        svc.join(
            role="host",
            display_name="Host",
            client_id="record-join:host",
            connection_id="host-conn",
        )
        RecordControlService(ws).submit_host("SetGuestsSeeNotes", {"enabled": True})
        seen = []
        for _ in range(10):
            frame = obs.receive_json()
            seen.append(frame)
            if frame["snapshot"].get("guests_see_notes") is True:
                break
        assert {frame["type"] for frame in seen} == {"Snapshot"}
        assert seen[-1]["snapshot"]["guests_see_notes"] is True


def _listed(frame: dict, participant_id: str) -> bool:
    return any(p["participant_id"] == participant_id for p in frame["snapshot"]["participants"])


def test_observer_join_swaps_watcher_for_producer_in_one_frame_and_keeps_one_pump(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    ctrl = RecordControlService(ws)
    with client.websocket_connect(f"/api/rec/{room['guest']['token']}/ws") as witness:
        _join(witness, name="Ava")
        _drain_until(witness, lambda m: m.get("type") == "Echo")
        with _observe(client, room) as obs:
            assert obs.receive_json()["snapshot"]["watchers"] == 1
            _join(obs, name="Pat")
            echo = _drain_until(obs, lambda m: m.get("type") == "Echo")
            producer_id = echo["participant_id"]
            frames = []
            entered = False
            for _ in range(12):
                frame = witness.receive_json()
                if frame.get("type") not in ("Snapshot", "Applied"):
                    continue
                entered = entered or frame["snapshot"]["watchers"] == 1
                if entered:
                    frames.append(frame)
                if entered and _listed(frame, producer_id):
                    break
            assert len(frames) >= 2
            for frame in frames[:-1]:
                assert frame["snapshot"]["watchers"] == 1
                assert not _listed(frame, producer_id)
            assert frames[-1]["snapshot"]["watchers"] == 0
            assert [p["participant_id"] for p in frames[-1]["snapshot"]["participants"]].count(
                producer_id
            ) == 1
            ctrl.submit_host("SetGuestsSeeNotes", {"enabled": True})
            ctrl.submit_host("SetGuestsSeeNotes", {"enabled": False})
            on_frames = 0
            for _ in range(20):
                frame = obs.receive_json()
                if frame.get("type") not in ("Snapshot", "Applied"):
                    continue
                if frame["snapshot"]["guests_see_notes"]:
                    on_frames += 1
                elif on_frames:
                    break
            assert on_frames == 1


def test_join_never_slips_an_observer_frame_after_the_producer_snapshot(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import asyncio
    import threading
    from types import SimpleNamespace

    from podcast_mcp.gui.routes import record_share
    from podcast_mcp.gui.routes.guest_ws_common import GuestWsGuard
    from podcast_mcp.services.session_sync import get_hub

    _ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    original = RecordSessionService.join
    original_send = GuestWsGuard.send_json
    original_invite_closed = RecordSessionService.invite_closed
    test_thread = threading.get_ident()
    in_join: set[int] = set()
    armed = threading.Event()
    join_running = threading.Event()
    pump_settled = threading.Event()
    settled_by: list[str] = []
    release = threading.Event()

    def settle(how: str) -> None:
        if join_running.is_set():
            settled_by.append(how)
            pump_settled.set()

    class SpyLock(asyncio.Lock):
        async def acquire(self):
            if self.locked():
                settle("lock")
            return await super().acquire()

    def join_with_an_event_in_flight(self, **kwargs):
        in_join.add(threading.get_ident())
        join_running.set()
        try:
            get_hub().publish(
                self._hub_key,
                {
                    "plane": "record",
                    "type": "Applied",
                    "command": {"type": "SetGuestsSeeNotes", "participant_id": "p_host"},
                    "snapshot": self.snapshot(),
                },
            )
            # Real code queues the pump behind the Join's send lock; a pump that ignores the lock
            # reads the invite before the Join lands. Either settles the wait, so it only bounds a hang.
            assert pump_settled.wait(5.0), "the pump never reached the room event"
            return original(self, **kwargs)
        finally:
            join_running.clear()
            in_join.discard(threading.get_ident())

    def invite_closed_seen(self, share_id):
        me = threading.get_ident()
        if armed.is_set() and me != test_thread and me not in in_join:
            settle("invite")
        return original_invite_closed(self, share_id)

    async def send_json_held(self, payload):
        # An observer view (no `target`) sent once the Join is under way is held until the test
        # has seen the Echo and the Snapshot. Real code never sends one, so never waits here.
        snap = payload.get("snapshot")
        if armed.is_set() and isinstance(snap, dict) and "target" not in snap:
            await asyncio.get_running_loop().run_in_executor(None, release.wait, 5.0)
        await original_send(self, payload)

    monkeypatch.setattr(RecordSessionService, "join", join_with_an_event_in_flight)
    monkeypatch.setattr(RecordSessionService, "invite_closed", invite_closed_seen)
    monkeypatch.setattr(GuestWsGuard, "send_json", send_json_held)
    monkeypatch.setattr(
        record_share, "asyncio", SimpleNamespace(**{**vars(asyncio), "Lock": SpyLock})
    )
    with _observe(client, room) as obs:
        obs.receive_json()
        armed.set()
        _join(obs, name="Pat")
        _drain_until(obs, lambda m: m.get("type") == "Echo")
        first = obs.receive_json()
        assert first["type"] == "Snapshot"
        release.set()
        after = [first] + [obs.receive_json() for _ in range(2)]
        assert [frame["type"] for frame in after] == ["Snapshot", "Applied", "Applied"]
        for frame in after:
            assert "target" in frame["snapshot"]
        assert settled_by == ["lock"]


def test_observer_join_refused_when_producers_are_full_keeps_the_look(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = _room_svc(ws, room)
    for i in range(2):
        svc.join(
            share_id=room["producer"]["id"],
            role="producer",
            display_name=f"Prod {i}",
            client_id=f"fill-{i}",
            connection_id=f"fill-conn-{i}",
            capabilities=["join", "monitor"],
        )
    with _observe(client, room) as obs:
        assert obs.receive_json()["snapshot"]["watchers"] == 1
        _join(obs, name="Pat")
        err = _drain_until(obs, lambda m: m.get("type") == "Error")
        assert err["code"] == "room_full"
        again = _drain_until(obs, lambda m: m.get("type") == "Snapshot")
        assert again["snapshot"]["watchers"] == 1
        obs.send_json(_record_command("Heartbeat"))
        assert obs.receive_json()["code"] == "join_first"
        assert svc.snapshot()["watchers"] == 1


def test_guest_token_with_observe_is_a_plain_connect(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = _room_svc(ws, room)
    with _observe(client, room, token=room["guest"]["token"]) as sock:
        sock.send_json(_record_command("Heartbeat"))
        assert sock.receive_json() == {"plane": "record", "type": "Error", "code": "join_first"}
        assert svc.snapshot()["watchers"] == 0


def test_closing_the_observer_drops_the_count(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = _room_svc(ws, room)
    wait_for_count = _watchers_waiter(svc, monkeypatch)
    with _observe(client, room) as obs:
        obs.receive_json()
        assert svc.snapshot()["watchers"] == 1
    wait_for_count(0)


def test_unwatch_twice_publishes_once(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    from podcast_mcp.services.session_sync import get_hub

    ws, room, _client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = _room_svc(ws, room)
    published: list[dict] = []
    monkeypatch.setattr(get_hub(), "publish", lambda _key, event: published.append(event))
    assert isinstance(svc.watch("c1", room["producer"]["id"]), int)
    svc.unwatch("c1")
    svc.unwatch("c1")
    assert [e["snapshot"]["watchers"] for e in published] == [1, 0]
    assert svc.snapshot()["watchers"] == 0


@pytest.mark.parametrize(
    ("window", "reason"),
    [(1000.0, "record room ended"), (0.0, "participant removed or share revoked")],
)
def test_remint_closes_old_sockets_without_leaking_the_new_room(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, window, reason
):
    from podcast_mcp.gui.routes import guest_ws_common

    monkeypatch.setattr(guest_ws_common, "GUEST_SHARE_RECHECK_S", 1000.0)
    monkeypatch.setattr(guest_ws_common, "GUEST_SHARE_RECHECK_ON_FRAME_S", window)
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    with (
        _observe(client, room) as obs,
        client.websocket_connect(f"/api/rec/{room['guest']['token']}/ws") as guest,
        client.websocket_connect(f"/api/rec/{room['guest']['token']}/ws?client_id=plain") as plain,
    ):
        obs.receive_json()
        _join(guest, name="Ava")
        _drain_until(guest, lambda m: m.get("type") == "Echo")
        fresh = ShareService(ws).create_record_room()
        new_svc = _room_svc(ws, fresh)
        new_svc.join(
            role="host",
            display_name="Host",
            client_id="record-join:host",
            connection_id="host-conn",
        )
        for sock in (obs, guest, plain):
            code, why, frames = _close_within(sock, 5.0)
            assert (code, why) == (4403, reason)
            assert fresh["session_id"] not in str(frames)
            assert all(f.get("code") != "invite_closed" for f in frames)
        assert new_svc.snapshot()["watchers"] == 0


def test_revoked_producer_link_closes_the_observer_and_drops_the_count(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.gui.routes import guest_ws_common

    monkeypatch.setattr(guest_ws_common, "GUEST_SHARE_RECHECK_S", 0.2)
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = _room_svc(ws, room)
    wait_for_count = _watchers_waiter(svc, monkeypatch)
    with _observe(client, room) as obs:
        obs.receive_json()
        ShareService(ws).revoke_room(room["session_id"])
        with pytest.raises(WebSocketDisconnect) as closed:
            for _ in range(200):
                obs.receive_json()
        assert closed.value.code == 4403
    wait_for_count(0)


def test_fifth_observer_is_closed_4429(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    from contextlib import ExitStack

    # The reason is the look cap's own while the per-token socket limit has room for five.
    monkeypatch.setenv("PODCAST_GUEST_WS_CONCURRENT", "8")
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = _room_svc(ws, room)
    with ExitStack() as stack:
        for i in range(4):
            sock = stack.enter_context(_observe(client, room, client_id=f"obs-{i}"))
            assert sock.receive_json()["snapshot"]["watchers"] == i + 1
        with _observe(client, room, client_id="obs-4") as fifth:
            with pytest.raises(WebSocketDisconnect) as closed:
                fifth.receive_json()
            assert (closed.value.code, closed.value.reason) == (4429, "too many looking in")
        assert svc.snapshot()["watchers"] == 4


def test_watchers_stay_out_of_the_log_saved_data_and_agent_views(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import json

    from typer.testing import CliRunner

    from podcast_mcp.cli.main import app as cli_app
    from podcast_mcp.mcp.tools.record import record_state_tool
    from podcast_mcp.services.record.state import RecordSnapshot

    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = _start_take_with_notes(ws, room)
    with _observe(client, room) as obs:
        assert obs.receive_json()["snapshot"]["watchers"] == 1
        ctrl_snap = RecordControlService(ws).snapshot()
        assert "watchers" not in ctrl_snap
        assert "watchers" not in json.loads(record_state_tool(str(ws.path)))
        out = CliRunner().invoke(cli_app, ["record", "state", "--project", str(ws.path)])
        assert out.exit_code == 0, out.output
        assert "watchers" not in out.output
        assert "watchers" not in RecordControlService(ws).marker()
        posted = client.post(
            "/api/record/command",
            json={
                "path": str(ws.path),
                "command_type": "SetGuestsSeeNotes",
                "payload": {"enabled": False},
            },
        )
        assert posted.status_code == 200, posted.text
        assert posted.json()["watchers"] == 1
        state = client.get("/api/record/state", params={"path": str(ws.path)})
        assert state.json()["watchers"] == 1
        stored = svc._store.get_snapshot()
        assert "watchers" not in stored
        assert "watchers" not in RecordSnapshot.model_validate(svc.snapshot()).model_dump()
        assert "watchers" not in json.dumps(svc._store.commands_after(0))


def test_the_host_socket_record_plane_carries_the_watcher_count(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import queue
    import threading
    from urllib.parse import quote

    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    wait_for_count = _watchers_waiter(_room_svc(ws, room), monkeypatch)
    url = f"/api/host/ws?path={quote(str(ws.path))}&client_id=owner&document_client_id=doc-owner"

    def await_watchers(host_frames: queue.Queue, count: int) -> None:
        while True:
            try:
                frame = host_frames.get(timeout=5.0)
            except queue.Empty:
                raise AssertionError(f"no host record frame carried watchers == {count}") from None
            is_record_view = frame.get("plane") == "record" and frame.get("type") in (
                "Snapshot",
                "Applied",
            )
            if is_record_view and frame["snapshot"].get("watchers") == count:
                return

    with _observe(client, room) as obs:
        assert obs.receive_json()["snapshot"]["watchers"] == 1
        with client.websocket_connect(url) as host:
            host_frames: queue.Queue = queue.Queue()

            def read_host() -> None:
                try:
                    while True:
                        host_frames.put(host.receive_json())
                except Exception:
                    return

            # receive_json has no timeout, so a socket that never sends the frame would hang
            # the test; reading on a thread lets the assertions above bound each wait.
            threading.Thread(target=read_host, daemon=True).start()
            attach_types = []
            while len(attach_types) < 2:
                try:
                    attach = host_frames.get(timeout=5.0)
                except queue.Empty:
                    raise AssertionError("no host record attach Echo and Snapshot") from None
                if attach.get("plane") == "record":
                    attach_types.append(attach["type"])
                    assert attach["snapshot"].get("watchers") == 1
            assert attach_types == ["Echo", "Snapshot"]
            obs.close()
            wait_for_count(0)
            await_watchers(host_frames, 0)


def test_observer_is_never_sent_a_frame_built_before_it_was_counted(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.services.session_sync import get_hub

    _ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    original = RecordSessionService.watch

    def host_acts_then_watch(self, connection_id, share_id):
        get_hub().publish(
            self._hub_key,
            {
                "plane": "record",
                "type": "Applied",
                "command": {"type": "SetGuestsSeeNotes", "participant_id": "p_host"},
                "snapshot": self.snapshot(),
            },
        )
        return original(self, connection_id, share_id)

    monkeypatch.setattr(RecordSessionService, "watch", host_acts_then_watch)
    with _observe(client, room) as obs:
        first = obs.receive_json()
        assert first["snapshot"]["watchers"] == 1


def test_guest_token_with_observe_gets_no_frame_before_join(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import threading

    from podcast_mcp.gui.routes.guest_ws_common import GuestWsGuard

    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    pumped = threading.Condition()
    events_seen = 0
    original = GuestWsGuard.share_ok_on_frame

    async def counted(self):
        nonlocal events_seen
        out = await original(self)
        with pumped:
            events_seen += 1
            pumped.notify_all()
        return out

    monkeypatch.setattr(GuestWsGuard, "share_ok_on_frame", counted)
    with _observe(client, room, token=room["guest"]["token"]) as sock:
        # The reply proves the receive loop runs, and the pump is subscribed before that loop starts.
        sock.send_json(_record_command("Heartbeat"))
        assert sock.receive_json()["code"] == "join_first"
        with pumped:
            before = events_seen
        ctrl = RecordControlService(ws)
        ctrl.submit_host("SetGuestsSeeNotes", {"enabled": True})
        ctrl.submit_host("SetGuestsSeeNotes", {"enabled": False})
        # The pump takes events in order, so once it has taken both it is done with the first.
        with pumped:
            assert pumped.wait_for(lambda: events_seen >= before + 2, 5.0), (
                f"the pump took {events_seen - before} of 2 host events"
            )
        sock.send_json(_record_command("Heartbeat"))
        assert sock.receive_json() == {"plane": "record", "type": "Error", "code": "join_first"}


def test_a_join_that_cannot_restore_the_count_closes_the_observer(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = _room_svc(ws, room)
    for i in range(2):
        svc.join(
            share_id=room["producer"]["id"],
            role="producer",
            display_name=f"Prod {i}",
            client_id=f"fill-{i}",
            connection_id=f"fill-conn-{i}",
            capabilities=["join", "monitor"],
        )
    monkeypatch.setattr(RecordSessionService, "_resume_watching", lambda self, cid: None)
    with _observe(client, room) as obs:
        obs.receive_json()
        _join(obs, name="Pat")
        with pytest.raises(WebSocketDisconnect) as closed:
            for _ in range(10):
                obs.receive_json()
        assert closed.value.code == 4403


def test_remint_clears_the_watcher_registry_and_only_state_frames_reach_an_observer(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.services.record.service import (
        clear_connections_for_hub,
        observer_view,
        record_hub_key,
        watcher_count,
    )

    ws, room, _client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = _room_svc(ws, room)
    hub_key = record_hub_key(ws.project)
    assert svc.watch("c1", room["producer"]["id"]) is not None
    assert watcher_count(hub_key, room["session_id"]) == 1
    clear_connections_for_hub(hub_key)
    assert watcher_count(hub_key, room["session_id"]) == 0
    snap = svc.snapshot()
    for kind in ("Echo", "Heartbeat", "Signal", "Error"):
        assert observer_view({"plane": "record", "type": kind, "snapshot": snap}) is None
    assert observer_view({"plane": "record", "type": "Applied", "snapshot": snap})["type"] == (
        "Snapshot"
    )


def _join_through_the_producer_invite(
    ws, room, *, link: str = "producer"
) -> tuple[RecordSessionService, str]:
    svc = _room_svc(ws, room)
    echo, _snap = svc.join(
        share_id=room[link]["id"],
        role=link,
        display_name="Pat",
        client_id="gone",
        connection_id="gone-conn",
        capabilities=["join", "monitor"],
    )
    return svc, echo["participant_id"]


def _remove_that_producer(
    ws, room, svc: RecordSessionService, participant_id: str, *, link: str = "producer"
) -> None:
    RecordControlService(ws).submit_host(
        "RemoveParticipant", payload={"participant_id": participant_id}
    )
    assert svc.invite_closed(room[link]["id"]) is InviteClosure.REMOVED


def _close_the_producer_invite(ws, room) -> RecordSessionService:
    """A producer joins through the producer link, then the host removes them."""
    svc, participant_id = _join_through_the_producer_invite(ws, room)
    _remove_that_producer(ws, room, svc, participant_id)
    return svc


def test_a_look_on_a_closed_invite_is_refused_like_a_join(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = _close_the_producer_invite(ws, room)
    with _observe(client, room) as obs:
        code, reason, frames = _close_within(obs, 5.0)
        assert (code, reason, frames) == (4403, "invite closed", [INVITE_CLOSED_ERROR])
    assert svc.snapshot()["watchers"] == 0


def test_a_refused_look_is_never_counted_from_the_rooms_side(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    with client.websocket_connect(f"/api/rec/{room['guest']['token']}/ws") as guest:
        _join(guest, name="Ava")
        _drain_until(guest, lambda m: m.get("type") == "Echo")
        _close_the_producer_invite(ws, room)
        with _observe(client, room) as obs:
            assert _close_within(obs, 5.0)[:2] == (4403, "invite closed")
        # The refusal is over; the next event is a known one, and nothing between raised the count.
        RecordControlService(ws).submit_host("SetGuestsSeeNotes", {"enabled": True})
        frames = []
        for _ in range(50):
            frame = guest.receive_json()
            frames.append(frame)
            if frame.get("snapshot", {}).get("guests_see_notes") is True:
                break
        else:
            raise AssertionError("the known event never arrived")
        counts = [f["snapshot"]["watchers"] for f in frames if "snapshot" in f]
        assert counts
        assert max(counts) == 0


INVITE_CLOSED_ERROR = {"plane": "record", "type": "Error", "code": "invite_closed"}


def _drop_room_events(monkeypatch, *, only_removals: bool):
    """Make the hub lose events, as a full socket queue would; returns a switch (a dict)."""
    from podcast_mcp.services.session_sync import get_hub

    hub = get_hub()
    original = hub.publish
    state = {"dropping": False}

    def publish(key, event):
        command = event.get("command")
        removal = isinstance(command, dict) and command.get("type") == "RemoveParticipant"
        if state["dropping"] and (removal or not only_removals):
            return
        original(key, event)

    monkeypatch.setattr(hub, "publish", publish)
    return state


def test_a_look_open_when_its_invite_closes_gets_the_error_then_the_close_and_is_uncounted(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.gui.routes.guest_ws_common import GuestWsGuard

    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)

    async def checked_every_time(self):
        # A real share check on every event, so the look is always past the on-frame window.
        return await self._validate(force=True)

    monkeypatch.setattr(GuestWsGuard, "share_ok_on_frame", checked_every_time)
    svc = _room_svc(ws, room)
    wait_for_count = _watchers_waiter(svc, monkeypatch)
    with _observe(client, room) as obs:
        assert obs.receive_json()["snapshot"]["watchers"] == 1
        svc, participant_id = _join_through_the_producer_invite(ws, room)
        joined = obs.receive_json()
        assert joined["snapshot"]["watchers"] == 1
        _remove_that_producer(ws, room, svc, participant_id)
        code, reason, frames = _close_within(obs, 5.0)
        assert (code, reason, frames) == (4403, "invite closed", [INVITE_CLOSED_ERROR])
    wait_for_count(0)


def test_a_look_whose_join_is_refused_while_the_invite_closes_gets_no_room_frame_after_it(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import threading

    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    test_thread = threading.get_ident()
    entered = threading.Event()
    release = threading.Event()
    armed = threading.Event()
    original = RecordSessionService.join

    def gated(self, **kwargs):
        # The look's Join (off the test thread) waits, so the removal commits while it is in flight.
        if armed.is_set() and threading.get_ident() != test_thread and not entered.is_set():
            entered.set()
            assert release.wait(5.0)
        return original(self, **kwargs)

    monkeypatch.setattr(RecordSessionService, "join", gated)
    svc = _room_svc(ws, room)
    with _observe(client, room) as obs:
        assert obs.receive_json()["snapshot"]["watchers"] == 1
        pat, _snap = svc.join(
            share_id=room["producer"]["id"],
            role="producer",
            display_name="Pat",
            client_id="pat",
            connection_id="pat-conn",
            capabilities=["join", "monitor"],
        )
        svc.disconnect(pat["participant_id"], connection_id="pat-conn")
        armed.set()
        _join(obs, name="Pat", participant_id=pat["participant_id"], lease=pat["lease"])
        assert entered.wait(5.0)
        RecordControlService(ws).submit_host(
            "RemoveParticipant", payload={"participant_id": pat["participant_id"]}
        )
        release.set()
        code, reason, frames = _close_within(obs, 5.0)
        assert (code, reason) == (4403, "invite closed")
        errors = [f for f in frames if f.get("type") == "Error"]
        assert [e["code"] for e in errors] == ["participant_removed", "invite_closed"]
        after = frames[frames.index(errors[0]) + 1 :]
        assert after == [INVITE_CLOSED_ERROR]


def test_a_look_that_joins_with_a_lease_on_a_closed_invite_stays_open_as_a_seat(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    lose = _drop_room_events(monkeypatch, only_removals=False)
    svc = _room_svc(ws, room)
    with _observe(client, room) as obs:
        assert obs.receive_json()["snapshot"]["watchers"] == 1
        # The look hears nothing from here until it has joined: no event reaches its pump, so
        # the outcome does not depend on how fast the pump runs.
        lose["dropping"] = True
        keeper, _snap = svc.join(
            share_id=room["producer"]["id"],
            role="producer",
            display_name="Kay",
            client_id="kay",
            connection_id="kay-conn",
            capabilities=["join", "monitor"],
        )
        svc.disconnect(keeper["participant_id"], connection_id="kay-conn")
        _close_the_producer_invite(ws, room)
        _join(obs, name="Kay", participant_id=keeper["participant_id"], lease=keeper["lease"])
        _drain_until(obs, lambda m: m.get("type") == "Echo")
        lose["dropping"] = False
        RecordControlService(ws).submit_host("SetGuestsSeeNotes", {"enabled": True})
        # The pump has handled the host event once its frame reaches the seat; a pump that
        # still applied the look rule would have closed the socket instead of sending it.
        _drain_until(
            obs,
            lambda m: m.get("snapshot", {}).get("guests_see_notes") is True,
            n=50,
        )
        obs.send_json(_record_command("Heartbeat"))
        _drain_until(obs, lambda m: m.get("command_type") == "Heartbeat")


def test_the_next_event_closes_a_look_whose_removal_event_was_lost_and_is_not_sent(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    lose = _drop_room_events(monkeypatch, only_removals=True)
    svc = _room_svc(ws, room)
    wait_for_count = _watchers_waiter(svc, monkeypatch)
    with _observe(client, room) as obs:
        assert obs.receive_json()["snapshot"]["watchers"] == 1
        svc, participant_id = _join_through_the_producer_invite(ws, room)
        assert obs.receive_json()["snapshot"]["watchers"] == 1
        lose["dropping"] = True
        _remove_that_producer(ws, room, svc, participant_id)
        lose["dropping"] = False
        RecordControlService(ws).submit_host("SetGuestsSeeNotes", {"enabled": True})
        code, reason, frames = _close_within(obs, 5.0)
        assert (code, reason, frames) == (4403, "invite closed", [INVITE_CLOSED_ERROR])
    wait_for_count(0)


def test_the_share_recheck_closes_a_look_whose_removal_event_was_lost(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.gui.routes import guest_ws_common

    monkeypatch.setattr(guest_ws_common, "GUEST_SHARE_RECHECK_S", 0.2)
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    lose = _drop_room_events(monkeypatch, only_removals=False)
    svc = _room_svc(ws, room)
    wait_for_count = _watchers_waiter(svc, monkeypatch)
    with _observe(client, room) as obs:
        assert obs.receive_json()["snapshot"]["watchers"] == 1
        # No event reaches the look at all: only the periodic recheck can close it.
        lose["dropping"] = True
        _close_the_producer_invite(ws, room)
        code, reason, frames = _close_within(obs, 5.0)
        assert (code, reason, frames) == (
            4403,
            "share revoked or expired",
            [INVITE_CLOSED_ERROR],
        )
    wait_for_count(0)


def test_a_frame_from_a_look_whose_invite_closed_gets_the_error_then_the_close(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.gui.routes import guest_ws_common

    monkeypatch.setattr(guest_ws_common, "GUEST_SHARE_RECHECK_ON_FRAME_S", 0.0)
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    lose = _drop_room_events(monkeypatch, only_removals=False)
    svc = _room_svc(ws, room)
    wait_for_count = _watchers_waiter(svc, monkeypatch)
    with _observe(client, room) as obs:
        assert obs.receive_json()["snapshot"]["watchers"] == 1
        lose["dropping"] = True
        _close_the_producer_invite(ws, room)
        obs.send_json(_record_command("Heartbeat"))
        code, _reason, frames = _close_within(obs, 5.0)
        assert code == 4403
        assert frames == [INVITE_CLOSED_ERROR]
    wait_for_count(0)


def test_a_recheck_still_closes_the_look_when_building_the_frame_fails(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.gui.routes import guest_ws_common

    monkeypatch.setattr(guest_ws_common, "GUEST_SHARE_RECHECK_S", 0.2)
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    lose = _drop_room_events(monkeypatch, only_removals=False)
    svc = _room_svc(ws, room)
    wait_for_count = _watchers_waiter(svc, monkeypatch)
    import threading

    test_thread = threading.get_ident()
    original = RecordSessionService.invite_closed
    calls = {"armed": False, "n": 0}

    def second_read_fails(self, share_id):
        # The recheck that finds the invite closed reads it once to decide, then once to build
        # the frame. Earlier rechecks, while the test is still closing it, don't count.
        closed = original(self, share_id)
        if closed and calls["armed"] and threading.get_ident() != test_thread:
            calls["n"] += 1
            if calls["n"] > 1:
                raise RuntimeError("frame hook failed")
        return closed

    monkeypatch.setattr(RecordSessionService, "invite_closed", second_read_fails)
    with _observe(client, room) as obs:
        assert obs.receive_json()["snapshot"]["watchers"] == 1
        lose["dropping"] = True
        calls["armed"] = True
        _close_the_producer_invite(ws, room)
        code, reason, frames = _close_within(obs, 5.0)
        assert (code, reason) == (4403, "share revoked or expired")
        assert frames == []
    wait_for_count(0)


@pytest.mark.parametrize("link", ["guest", "producer"])
def test_a_joined_socket_removed_by_the_host_is_closed_without_an_invite_closed_error(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, link
):
    from podcast_mcp.gui.routes import guest_ws_common

    # No timer closes the socket: only the check that follows the socket's own next frame.
    monkeypatch.setattr(guest_ws_common, "GUEST_SHARE_RECHECK_S", 1000.0)
    monkeypatch.setattr(guest_ws_common, "GUEST_SHARE_RECHECK_ON_FRAME_S", 0.0)
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    lose = _drop_room_events(monkeypatch, only_removals=False)
    path = f"/api/rec/{room[link]['token']}/ws" + ("?observe=1" if link == "producer" else "")
    with client.websocket_connect(path) as sock:
        if link == "producer":
            sock.receive_json()
        _join(sock, name="Sam")
        echo = _drain_until(sock, lambda m: m.get("type") == "Echo")
        # The Join's own Applied is the last event the pump has, so none is pending below.
        _drain_until(sock, lambda m: m.get("type") == "Applied")
        lose["dropping"] = True
        RecordControlService(ws).submit_host(
            "RemoveParticipant", payload={"participant_id": echo["participant_id"]}
        )
        sock.send_json(_record_command("Heartbeat"))
        code, reason, frames = _close_within(sock, 5.0)
        # The participant gate would close a removed socket on any send with its own reason,
        # so this reason also shows that no frame was attempted.
        assert (code, reason) == (4403, "participant removed or share revoked")
        assert all(f.get("code") != "invite_closed" for f in frames)


def test_a_revoked_look_gets_no_error_frame_even_when_its_invite_had_closed(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.gui.routes import guest_ws_common

    # No timer closes the look: only the check that follows its own next frame, which
    # runs after the invite closed and the link was revoked.
    monkeypatch.setattr(guest_ws_common, "GUEST_SHARE_RECHECK_S", 1000.0)
    monkeypatch.setattr(guest_ws_common, "GUEST_SHARE_RECHECK_ON_FRAME_S", 0.0)
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    lose = _drop_room_events(monkeypatch, only_removals=False)
    svc = _room_svc(ws, room)
    wait_for_count = _watchers_waiter(svc, monkeypatch)
    with _observe(client, room) as obs:
        obs.receive_json()
        lose["dropping"] = True
        _close_the_producer_invite(ws, room)
        ShareService(ws).revoke_room(room["session_id"])
        obs.send_json(_record_command("Heartbeat"))
        code, _reason, frames = _close_within(obs, 5.0)
        assert code == 4403
        assert all(f.get("type") != "Error" for f in frames)
    wait_for_count(0)


def _close_within(sock, secs: float) -> tuple[int, str, list[dict]]:
    """Read ``sock`` in a worker until it closes; return (code, reason, frames before it).

    Fails in ``secs`` if it never closes.
    """
    import threading

    done = threading.Event()
    frames: list[dict] = []
    closed_with: list[tuple[int, str]] = []

    def read() -> None:
        try:
            while True:
                frames.append(sock.receive_json())
        except WebSocketDisconnect as closed:
            closed_with.append((closed.code, closed.reason))
        finally:
            done.set()

    threading.Thread(target=read, daemon=True).start()
    assert done.wait(secs), "the socket was never closed"
    assert closed_with, "the socket ended without a close code"
    return closed_with[0][0], closed_with[0][1], frames


def _recheck_counter(monkeypatch):
    """Count share rechecks; ``settled(mark)`` blocks until three more have started.

    The recheck loop is sequential and stops at the first failed one, so a third recheck
    starting after ``mark`` proves the one before it began after ``mark`` and passed.
    """
    import threading

    from podcast_mcp.gui.routes import record_share

    ran = threading.Condition()
    count = 0
    original = record_share._record_still_valid

    def counted(token):
        nonlocal count
        with ran:
            count += 1
            ran.notify_all()
        return original(token)

    monkeypatch.setattr(record_share, "_record_still_valid", counted)

    def mark() -> int:
        with ran:
            return count

    def settled(since: int) -> None:
        with ran:
            ok = ran.wait_for(lambda: count >= since + 3, 5.0)
        assert ok, "the share recheck never ran"

    return mark, settled


def test_a_joined_producer_stays_open_when_another_person_on_its_link_is_removed(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.gui.routes import guest_ws_common

    monkeypatch.setattr(guest_ws_common, "GUEST_SHARE_RECHECK_S", 0.2)
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    mark, settled = _recheck_counter(monkeypatch)
    with _observe(client, room) as sock:
        sock.receive_json()
        _join(sock, name="Sam")
        _drain_until(sock, lambda m: m.get("type") == "Echo")
        svc, lee = _join_through_the_producer_invite(ws, room)
        _remove_that_producer(ws, room, svc, lee)
        settled(mark())
        sock.send_json(_record_command("Heartbeat"))
        _drain_until(sock, lambda m: m.get("command_type") == "Heartbeat")


@pytest.mark.parametrize("link", ["guest", "producer"])
def test_a_plain_socket_that_has_not_joined_stays_open_when_its_invite_closes(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, link
):
    from podcast_mcp.gui.routes import guest_ws_common

    monkeypatch.setattr(guest_ws_common, "GUEST_SHARE_RECHECK_S", 0.2)
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    mark, settled = _recheck_counter(monkeypatch)
    with client.websocket_connect(f"/api/rec/{room[link]['token']}/ws?client_id=plain-1") as sock:
        svc, gone = _join_through_the_producer_invite(ws, room, link=link)
        _remove_that_producer(ws, room, svc, gone, link=link)
        settled(mark())
        sock.send_json(_record_command("Heartbeat"))
        assert sock.receive_json().get("code") == "join_first"


def test_join_on_a_look_whose_invite_closed_meanwhile_is_refused_as_today(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    lose = _drop_room_events(monkeypatch, only_removals=False)
    svc = _room_svc(ws, room)
    with _observe(client, room) as obs:
        assert obs.receive_json()["snapshot"]["watchers"] == 1
        # The pump hears nothing of the closure, so only the Join path can refuse.
        lose["dropping"] = True
        _close_the_producer_invite(ws, room)
        _join(obs, name="Cy")
        err = _drain_until(obs, lambda m: m.get("type") == "Error")
        assert err["code"] == "invite_closed"
        lose["dropping"] = False
        RecordControlService(ws).submit_host("SetGuestsSeeNotes", {"enabled": True})
        code, reason, _frames = _close_within(obs, 5.0)
        assert (code, reason) == (4403, "invite closed")
    assert svc.snapshot()["watchers"] == 0


def test_a_failed_publish_leaves_no_count_behind(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.services.record.service import record_hub_key, watcher_count

    ws, room, _client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = _room_svc(ws, room)

    def boom(self):
        raise RuntimeError("publish failed")

    monkeypatch.setattr(RecordSessionService, "_publish_snapshot", boom)
    with pytest.raises(RuntimeError, match="publish failed"):
        svc.watch("c1", room["producer"]["id"])
    assert watcher_count(record_hub_key(ws.project), room["session_id"]) == 0


def test_a_look_cannot_start_on_a_room_that_was_reminted(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.services.record.service import record_hub_key, watcher_count

    ws, room, _client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    old = _room_svc(ws, room)
    ShareService(ws).create_record_room()
    assert old.watch("c1", room["producer"]["id"]) is None
    assert watcher_count(record_hub_key(ws.project), room["session_id"]) == 0


def test_producer_and_guest_set_guests_see_notes_ws_live_fanout(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    ctrl = RecordControlService(ws)
    with (
        client.websocket_connect(f"/api/rec/{room['guest']['token']}/ws") as guest,
        client.websocket_connect(f"/api/rec/{room['producer']['token']}/ws") as prod,
    ):
        _join(guest, name="Ava")
        guest_echo = _drain_until(guest, lambda m: m.get("type") == "Echo")
        guest_id = guest_echo["participant_id"]
        _drain_until(guest, lambda m: m.get("type") == "Snapshot")

        _join(prod, name="Pat")
        _drain_until(prod, lambda m: m.get("type") == "Echo")
        _drain_until(prod, lambda m: m.get("type") == "Snapshot")

        guest.send_json(_record_command("Consent", {"accepted": True}, seq=2))
        _drain_until(
            guest, lambda m: m.get("type") == "Echo" and m.get("command_type") == "Consent"
        )

        # Guest cannot toggle SetGuestsSeeNotes even with CAP_COMMENT.
        guest.send_json(_record_command("SetGuestsSeeNotes", {"enabled": True}, seq=3))
        err = _drain_until(guest, lambda m: m.get("type") == "Error")
        assert err == {"plane": "record", "type": "Error", "code": "forbidden"}

        ctrl.start()
        _drain_until(
            guest,
            lambda m: (
                m.get("type") == "Applied" and m.get("snapshot", {}).get("state") == "recording"
            ),
        )

        # Guest adds own note + marker; host adds unpinned note, hosts-only note, and everyone note.
        guest.send_json(_record_command("Comment", {"id": "live-gown", "body": "guest own"}, seq=4))
        _drain_until(
            guest, lambda m: m.get("type") == "Echo" and m.get("command_type") == "Comment"
        )
        ctrl.submit_host("Comment", {"id": "live-hmark", "body": "Marker"})
        ctrl.submit_host("Comment", {"id": "live-hunpin", "body": "host unpinned"})
        ctrl.submit_host(
            "Comment", {"id": "live-hhosts", "body": "host secret", "visibility": "hosts"}
        )
        ctrl.submit_host(
            "Comment", {"id": "live-hevery", "body": "host everyone", "visibility": "everyone"}
        )
        off_frame = _drain_until(
            guest,
            lambda m: (
                m.get("type") == "Applied"
                and any(c["id"] == "live-hevery" for c in m["snapshot"]["comments"])
            ),
        )
        assert [c["id"] for c in off_frame["snapshot"]["comments"]] == [
            "live-gown",
            "live-hmark",
            "live-hevery",
        ]
        assert off_frame["snapshot"]["guests_see_notes"] is False

        # Producer with CAP_COMMENT turns guests_see_notes ON via /api/rec/{producer_token}/ws.
        prod.send_json(_record_command("SetGuestsSeeNotes", {"enabled": True}, seq=2))
        prod_echo = _drain_until(
            prod,
            lambda m: m.get("type") == "Echo" and m.get("command_type") == "SetGuestsSeeNotes",
        )
        assert prod_echo["snapshot"]["guests_see_notes"] is True
        assert {c["id"] for c in prod_echo["snapshot"]["comments"]} == {
            "live-gown",
            "live-hmark",
            "live-hunpin",
            "live-hevery",
            "live-hhosts",
        }

        guest_on = _drain_until(
            guest,
            lambda m: (
                m.get("type") == "Applied"
                and m.get("command", {}).get("type") == "SetGuestsSeeNotes"
                and m["snapshot"].get("guests_see_notes") is True
            ),
        )
        assert [c["id"] for c in guest_on["snapshot"]["comments"]] == [
            "live-gown",
            "live-hmark",
            "live-hunpin",
            "live-hevery",
        ]
        assert all(c["id"] != "live-hhosts" for c in guest_on["snapshot"]["comments"])
        assert guest_id

        # Host turns guests_see_notes OFF; guest fanout drops unpinned host note again.
        ctrl.set_guests_see_notes(False)
        guest_off = _drain_until(
            guest,
            lambda m: (
                m.get("type") == "Applied"
                and m.get("command", {}).get("type") == "SetGuestsSeeNotes"
                and m["snapshot"].get("guests_see_notes") is False
            ),
        )
        assert [c["id"] for c in guest_off["snapshot"]["comments"]] == [
            "live-gown",
            "live-hmark",
            "live-hevery",
        ]


def test_producer_without_comment_cap_forbidden_on_set_guests_see_notes_ws(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.gui.routes import guest_ws_common as gwc
    from podcast_mcp.gui.routes import record_share as rec_mod
    from podcast_mcp.services.collaboration.share_registry import SHARE_KIND_RECORD

    _ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    prod_token = room["producer"]["token"]
    row = lookup_share(prod_token, kind=SHARE_KIND_RECORD)
    orig_rec = rec_mod.lookup_share
    orig_gwc = gwc.lookup_share

    def _no_comment(tok, kind=None):
        if tok == prod_token:
            return {**row, "capabilities": ["monitor"]}
        return orig_rec(tok, kind=kind)

    monkeypatch.setattr(rec_mod, "lookup_share", _no_comment)
    monkeypatch.setattr(
        gwc,
        "lookup_share",
        lambda tok, kind=None: (
            {**row, "capabilities": ["monitor"]} if tok == prod_token else orig_gwc(tok, kind=kind)
        ),
    )

    with client.websocket_connect(f"/api/rec/{prod_token}/ws") as prod:
        _join(prod, name="Pat")
        _drain_until(prod, lambda m: m.get("type") == "Snapshot")
        prod.send_json(_record_command("SetGuestsSeeNotes", {"enabled": True}, seq=2))
        err = _drain_until(prod, lambda m: m.get("type") == "Error")
        assert err == {"plane": "record", "type": "Error", "code": "forbidden"}


def _frame_types(wsock, *, until: str, timeout: float = 5.0) -> list[str]:
    seen: queue.Queue[str] = queue.Queue()

    def read():
        try:
            while True:
                kind = str(wsock.receive_json().get("type"))
                seen.put(kind)
                if kind == until:
                    return
        except Exception:
            return

    threading.Thread(target=read, daemon=True).start()
    kinds: list[str] = []
    while until not in kinds:
        try:
            kinds.append(seen.get(timeout=timeout))
        except queue.Empty:
            break
    return kinds


def test_quiet_record_socket_keeps_sending_a_keepalive(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    monkeypatch.setattr("podcast_mcp.gui.routes.record_share.RECORD_KEEPALIVE_S", 0.05)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws") as sock:
        _join(sock, name="Ava")
        _drain_until(sock, lambda m: m.get("type") == "Snapshot")
        record = RecordSessionService(ws.project, session_id=room["session_id"])
        before = record.snapshot()
        assert "Keepalive" in _frame_types(sock, until="Keepalive")
        assert "Keepalive" in _frame_types(sock, until="Keepalive")
        after = record.snapshot()
        assert after["participants"] == before["participants"]
