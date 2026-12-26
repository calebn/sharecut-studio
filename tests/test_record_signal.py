"""Ephemeral WebRTC Signal frames on the record hub."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.config.runtime import reset_live_media_settings_for_tests
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record.service import reset_record_runtime_for_tests
from podcast_mcp.services.record.signal import validate_signal_payload
from podcast_mcp.services.session_sync.log import cached_sync_store
from podcast_mcp.services.session_sync.service import sync_db_path
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.ws_limits import (
    GUEST_FRAME_MAX_BYTES,
    RECORD_SIGNAL_FRAME_MAX_BYTES,
    RECORD_SIGNAL_SDP_MAX_CHARS,
)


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


def _join(wsock, *, name: str, seq: int = 1):
    wsock.send_json(
        {
            "type": "Record",
            "command_type": "Join",
            "payload": {"display_name": name},
            "client_seq": seq,
        }
    )


def _drain_until(wsock, predicate, *, n: int = 20):
    for _ in range(n):
        msg = wsock.receive_json()
        if predicate(msg):
            return msg
    raise AssertionError("expected message not received")


def test_filter_record_event_drops_signal_not_addressed():
    from podcast_mcp.services.record.service import filter_record_event_for_guest

    ev = {"plane": "record", "type": "Signal", "from": "p_a", "to": "p_b"}
    assert filter_record_event_for_guest(ev, participant_id="p_c", role="guest") is None
    kept = filter_record_event_for_guest(ev, participant_id="p_b", role="guest")
    assert kept is not None and kept["to"] == "p_b"

    with pytest.raises(CodedValueError, match="invalid signal payload") as failure:
        validate_signal_payload(
            {
                "to": "p_b",
                "description": {"type": "offer", "sdp": "v=0"},
                "candidate": {"candidate": "x"},
            }
        )
    assert failure.value.code == "invalid_record_request"
    cleaned = validate_signal_payload(
        {
            "to": "p_b",
            "connected_wall_ms": 12,
            "description": {"type": "offer", "sdp": "v=0"},
        }
    )
    assert cleaned["connected_wall_ms"] == 12


def test_fanout_record_signal_authz():
    from podcast_mcp.services.record.commands import RecordAuthzError
    from podcast_mcp.services.record.signal import fanout_record_signal

    with pytest.raises(ValueError, match="join_first"):
        fanout_record_signal("record:x", from_id="", payload={"to": "p_b"}, role="guest")
    with pytest.raises(RecordAuthzError):
        fanout_record_signal(
            "record:x",
            from_id="p_a",
            payload={"to": "p_b", "description": {"type": "offer", "sdp": "v=0"}},
            role="guest",
            capabilities=["comment"],
        )


def test_signal_fans_out_and_is_not_persisted(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws?name=Ava") as a:
        _join(a, name="Ava")
        echo_a = _drain_until(a, lambda m: m.get("type") == "Echo")
        pid_a = echo_a["participant_id"]
        _drain_until(a, lambda m: m.get("type") == "Snapshot")
        with client.websocket_connect(f"/api/rec/{token}/ws?name=Bea") as b:
            _join(b, name="Bea")
            echo_b = _drain_until(b, lambda m: m.get("type") == "Echo")
            pid_b = echo_b["participant_id"]
            _drain_until(b, lambda m: m.get("type") == "Snapshot")
            _drain_until(a, lambda m: m.get("type") == "Applied")
            a.send_json(
                {
                    "type": "Record",
                    "command_type": "Signal",
                    "payload": {
                        "to": pid_b,
                        "description": {"type": "offer", "sdp": "v=0"},
                    },
                    "client_seq": 2,
                }
            )
            ack = _drain_until(a, lambda m: m.get("command_type") == "Signal")
            assert ack["type"] == "Echo"
            assert "snapshot" not in ack
            got = _drain_until(
                b,
                lambda m: m.get("type") == "Signal" and m.get("to") == pid_b,
                n=40,
            )
            assert got["from"] == pid_a
            assert got["description"]["sdp"] == "v=0"
            store = cached_sync_store(sync_db_path(ws.project), table_prefix="record_")
            types = [row["type"] for row in store.commands_after(0)]
            assert "Signal" not in types


def test_signal_rejects_self_and_unknown_payload(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws?name=Ava") as sock:
        _join(sock, name="Ava")
        echo = _drain_until(sock, lambda m: m.get("type") == "Echo")
        pid = echo["participant_id"]
        _drain_until(sock, lambda m: m.get("type") == "Snapshot")
        sock.send_json(
            {
                "type": "Record",
                "command_type": "Signal",
                "payload": {"to": pid, "description": {"type": "offer", "sdp": "v=0"}},
                "client_seq": 2,
            }
        )
        err = _drain_until(sock, lambda m: m.get("type") == "Error")
        assert err["code"] == "invalid_state"
        sock.send_json(
            {
                "type": "Record",
                "command_type": "Signal",
                "payload": {"to": "p_other"},
                "client_seq": 3,
            }
        )
        err2 = _drain_until(sock, lambda m: m.get("type") == "Error")
        assert err2["code"] == "invalid_state"
        sock.send_json(
            {
                "type": "Record",
                "command_type": "Signal",
                "payload": {
                    "to": "p_missing",
                    "description": {"type": "offer", "sdp": "v=0"},
                },
                "client_seq": 4,
            }
        )
        err3 = _drain_until(sock, lambda m: m.get("type") == "Error")
        assert err3["code"] == "invalid_state"


def test_host_signal_reaches_guest(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    url = f"/api/host/ws?document_client_id=doc-test&path={quote(str(ws.path))}&client_id=host-a&role=viewer&label=Host"
    with client.websocket_connect(url) as host:
        _drain_until(
            host, lambda m: m.get("plane") == "record" and m.get("snapshot") is not None, n=40
        )
        with client.websocket_connect(f"/api/rec/{token}/ws?name=Ava") as guest:
            _join(guest, name="Ava")
            echo = _drain_until(guest, lambda m: m.get("type") == "Echo")
            pid = echo["participant_id"]
            _drain_until(guest, lambda m: m.get("type") == "Snapshot")
            host.send_json(
                {
                    "type": "Record",
                    "command_type": "Signal",
                    "payload": {
                        "to": pid,
                        "candidate": {"candidate": "candidate:1", "sdpMid": "0"},
                    },
                    "client_seq": 9,
                }
            )
            got = _drain_until(
                guest,
                lambda m: m.get("type") == "Signal" and m.get("from") == "p_host",
                n=40,
            )
            assert got["to"] == pid
            assert got["candidate"]["candidate"] == "candidate:1"


def _camera_offer(chars: int) -> str:
    """An SDP of *chars* characters, shaped like Chromium's audio and video offer."""
    line = "a=rtpmap:96 VP8/90000\r\n"
    return ("v=0\r\n" + line * (chars // len(line) + 1))[:chars]


def _signal(to: str, sdp: str, seq: int = 2) -> dict:
    return {
        "type": "Record",
        "command_type": "Signal",
        "payload": {"to": to, "description": {"type": "offer", "sdp": sdp}},
        "client_seq": seq,
    }


def test_an_offer_with_a_camera_reaches_the_other_guest_whole(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    with (
        client.websocket_connect(f"/api/rec/{token}/ws?name=Ava") as a,
        client.websocket_connect(f"/api/rec/{token}/ws?name=Bea") as b,
    ):
        _join(a, name="Ava")
        _drain_until(a, lambda m: m.get("type") == "Echo")
        _join(b, name="Bea")
        pid_b = _drain_until(b, lambda m: m.get("type") == "Echo")["participant_id"]
        offer = _camera_offer(5_800)
        a.send_json(_signal(pid_b, offer))
        ack = _drain_until(a, lambda m: m.get("type") in ("Echo", "Error"))
        assert ack["type"] == "Echo"
        got = _drain_until(b, lambda m: m.get("type") == "Signal", n=40)
        assert got["description"]["sdp"] == offer


def test_the_longest_description_fits_one_signal_frame():
    # Lines shorter than an SDP averages, so there are more line ends to escape.
    line = "a=rtcp-fb:96 nack\r\n"
    sdp = (line * RECORD_SIGNAL_SDP_MAX_CHARS)[:RECORD_SIGNAL_SDP_MAX_CHARS]
    message = _signal("p" * 64, sdp, seq=2**53)
    message["payload"]["connected_wall_ms"] = 2**53
    assert validate_signal_payload(message["payload"])["description"]["sdp"] == sdp
    assert len(json.dumps(message)) <= RECORD_SIGNAL_FRAME_MAX_BYTES
    message["payload"]["description"]["sdp"] += "a"
    with pytest.raises(CodedValueError, match="invalid signal payload"):
        validate_signal_payload(message["payload"])


def test_only_a_signal_may_pass_the_guest_frame_limit(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws?name=Ava") as sock:
        _join(sock, name="Ava")
        _drain_until(sock, lambda m: m.get("type") == "Echo")
        _drain_until(sock, lambda m: m.get("type") == "Snapshot")
        long_comment = {
            "type": "Record",
            "command_type": "Comment",
            "payload": {"id": "live-note", "body": "x" * GUEST_FRAME_MAX_BYTES},
            "client_seq": 2,
        }
        sock.send_json(long_comment)
        sock.send_json(_signal("p_missing", "a" * RECORD_SIGNAL_FRAME_MAX_BYTES, seq=3))
        sock.send_json(
            {"type": "Record", "command_type": "Heartbeat", "payload": {}, "client_seq": 4}
        )
        # Neither large frame is answered: the first answer is to the heartbeat.
        answer = _drain_until(sock, lambda m: m.get("type") in ("Echo", "Error"))
        assert answer["type"] == "Echo"
        # The lobby takes no comments, but a short one is answered, so size alone dropped the first.
        sock.send_json({**long_comment, "payload": {"id": "live-note", "body": "Hi"}})
        answer = _drain_until(sock, lambda m: m.get("type") in ("Echo", "Error"))
        assert (answer["type"], answer["code"]) == ("Error", "invalid_state")


def test_a_deeply_nested_frame_is_dropped_and_the_socket_stays_open(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws?name=Ava") as sock:
        sock.send_text("[" * RECORD_SIGNAL_FRAME_MAX_BYTES)
        _join(sock, name="Ava")
        answer = _drain_until(sock, lambda m: m.get("type") in ("Echo", "Error"))
        assert answer["type"] == "Echo"


def _video_signal(to: str, seq: int, **over: object) -> dict:
    message = _signal(to, "v=0", seq)
    message["payload"] = {**message["payload"], "purpose": "video", **over}
    return message


def _answer(sock, message: dict) -> dict:
    sock.send_json(message)
    return _drain_until(
        sock, lambda m: m.get("command_type") == "Signal" or m.get("type") == "Error", n=60
    )


@pytest.mark.parametrize("media_server", [False, True], ids=["mesh", "media_server"])
def test_a_video_signal_passes_only_between_the_host_and_a_guest_with_video(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, media_server
):
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    if media_server:
        monkeypatch.setenv("PODCAST_LIVE_MEDIA_PROVIDER", "cloudflare")
        monkeypatch.setenv("PODCAST_CLOUDFLARE_SFU_APP_ID", "app")
        monkeypatch.setenv("PODCAST_CLOUDFLARE_SFU_APP_SECRET", "secret")
        reset_live_media_settings_for_tests()
    _isolate()
    ws = _seed_premix(minimal_project, sample_wav)
    shares = ShareService(ws)
    room = shares.create_record_room(with_video=True)
    plain = shares.create_record_token(session_id=room["session_id"], role="guest")
    client = TestClient(create_app())
    url = f"/api/host/ws?document_client_id=doc-test&path={quote(str(ws.path))}&client_id=host-a&role=viewer&label=Host"
    token = room["guest"]["token"]
    with (
        client.websocket_connect(url) as host,
        client.websocket_connect(f"/api/rec/{token}/ws?name=Ava") as ava,
        client.websocket_connect(f"/api/rec/{token}/ws?name=Bea") as bea,
        client.websocket_connect(f"/api/rec/{plain['token']}/ws?name=Cid") as cid,
        client.websocket_connect(f"/api/rec/{room['producer']['token']}/ws?name=Pro") as pro,
    ):
        _drain_until(
            host, lambda m: m.get("plane") == "record" and m.get("snapshot") is not None, n=40
        )
        ids = {}
        for name, sock in (("ava", ava), ("bea", bea), ("cid", cid), ("pro", pro)):
            _join(sock, name=name)
            ids[name] = _drain_until(sock, lambda m: m.get("type") == "Echo")["participant_id"]

        assert _answer(ava, _video_signal("p_host", 2))["type"] == "Echo"
        got = _drain_until(host, lambda m: m.get("type") == "Signal", n=80)
        assert (got["from"], got["purpose"]) == (ids["ava"], "video")
        assert _answer(host, _video_signal(ids["ava"], 3, connection_id="c1"))["type"] == "Echo"
        got = _drain_until(ava, lambda m: m.get("type") == "Signal", n=80)
        assert (got["from"], got["purpose"], got["connection_id"]) == ("p_host", "video", "c1")

        assert _answer(ava, _video_signal(ids["bea"], 4))["type"] == "Error"
        assert _answer(cid, _video_signal("p_host", 2))["type"] == "Error"
        assert _answer(host, _video_signal(ids["cid"], 5))["type"] == "Error"
        assert _answer(pro, _video_signal("p_host", 2))["type"] == "Error"
        assert _answer(host, _video_signal(ids["pro"], 6))["type"] == "Error"
        assert _answer(ava, _video_signal("p_host", 7, purpose="other"))["type"] == "Error"
        assert _answer(ava, _video_signal("p_host", 8, connection_id="c" * 65))["type"] == "Error"
        assert _answer(cid, _signal("p_host", "v=0", 3))["type"] == "Echo"
        got = _drain_until(host, lambda m: m.get("type") == "Signal", n=80)
        assert got["from"] == ids["cid"] and "purpose" not in got
        store = cached_sync_store(sync_db_path(ws.project), table_prefix="record_")
        assert "Signal" not in [row["type"] for row in store.commands_after(0)]
