"""Encryption key messages on the record hub (#6557): one recipient each, never stored."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record.commands import RecordAuthzError
from podcast_mcp.services.record.e2ee_relay import fanout_record_e2ee
from podcast_mcp.services.record.event_filter import filter_record_event_for_guest
from podcast_mcp.services.record.service import reset_record_runtime_for_tests
from podcast_mcp.services.session_sync.log import cached_sync_store
from podcast_mcp.services.session_sync.service import sync_db_path
from podcast_mcp.util.coded_error import CodedValueError

POINT = "B" + "A" * 86
#: A P-256 point, a dot and an ML-KEM-768 public key (1184 bytes), as browsers send it.
EXCHANGE_KEY = POINT + "." + "k" * 1579
KEM = "m" * 1451
PROOF = "c" * 43


def _hello() -> dict:
    return {"kind": "hello", "public_key": EXCHANGE_KEY, "proof": PROOF}


def _seal(to: str, epoch: int = 1) -> dict:
    return {
        "kind": "key",
        "to": to,
        "wrapped": {
            "epoch": epoch,
            "keyId": epoch % 256,
            "ephemeral": POINT,
            "kem": KEM,
            "iv": "aaaaaaaaaaaaaaaa",
            "sealed": "s" * 64,
            "host": POINT,
            "signature": "g" * 86,
        },
    }


def _room(minimal_project, sample_wav):
    reset_record_runtime_for_tests()
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    room = ShareService(ws).create_record_room()
    return ws, room, TestClient(create_app())


def _join(wsock, name: str) -> str:
    wsock.send_json(
        {
            "type": "Record",
            "command_type": "Join",
            "payload": {"display_name": name},
            "client_seq": 1,
        }
    )
    pid = _drain_until(wsock, lambda m: m.get("type") == "Echo")["participant_id"]
    _drain_until(wsock, lambda m: m.get("type") == "Snapshot")
    return pid


def _drain_until(wsock, predicate, *, n: int = 40):
    for _ in range(n):
        msg = wsock.receive_json()
        if predicate(msg):
            return msg
    raise AssertionError("expected message not received")


def _send(wsock, payload: dict, seq: int) -> None:
    wsock.send_json(
        {"type": "Record", "command_type": "E2ee", "payload": payload, "client_seq": seq}
    )


def test_each_key_message_reaches_its_one_recipient():
    hello = {"plane": "record", "type": "E2ee", "from": "p_a", "to": "p_host"}
    assert filter_record_event_for_guest(hello, participant_id="p_b", role="guest") is None
    assert filter_record_event_for_guest(hello, participant_id="p_host", role="host")
    seal = {"plane": "record", "type": "E2ee", "from": "p_host", "to": "p_a"}
    assert filter_record_event_for_guest(seal, participant_id="p_b", role="producer") is None
    assert filter_record_event_for_guest(seal, participant_id="p_a", role="guest")


def test_who_may_send_which():
    with pytest.raises(CodedValueError, match="join_first"):
        fanout_record_e2ee("record:x", from_id="", payload=_hello(), role="guest")
    with pytest.raises(RecordAuthzError):
        fanout_record_e2ee(
            "record:x", from_id="p_a", payload=_hello(), role="guest", capabilities=["comment"]
        )
    with pytest.raises(RecordAuthzError):
        fanout_record_e2ee("record:x", from_id="p_host", payload=_hello(), role="host")
    with pytest.raises(RecordAuthzError):
        fanout_record_e2ee(
            "record:x", from_id="p_a", payload=_seal("p_b"), role="guest", capabilities=["monitor"]
        )
    with pytest.raises(CodedValueError, match="e2ee to self"):
        fanout_record_e2ee("record:x", from_id="p_host", payload=_seal("p_host"), role="host")
    # A producer who hears the room says hello, and can't seal a key.
    fanout_record_e2ee(
        "record:x", from_id="p_pro", payload=_hello(), role="producer", capabilities=["monitor"]
    )
    with pytest.raises(RecordAuthzError):
        fanout_record_e2ee(
            "record:x",
            from_id="p_pro",
            payload=_seal("p_a"),
            role="producer",
            capabilities=["monitor"],
        )
    with pytest.raises(CodedValueError, match="unknown_peer"):
        fanout_record_e2ee(
            "record:x", from_id="p_host", payload=_seal("p_z"), role="host", roster_ids={"p_a"}
        )


@pytest.mark.parametrize("reason", ["unsupported", "encrypt-failed"])
def test_who_may_say_they_cant_hear_the_room(reason: str) -> None:
    cant = {"kind": "cant", "reason": reason}
    with pytest.raises(CodedValueError, match="join_first"):
        fanout_record_e2ee("record:x", from_id="", payload=cant, role="guest")
    # Only to the host, and only from someone who would hear the room.
    with pytest.raises(RecordAuthzError):
        fanout_record_e2ee("record:x", from_id="p_host", payload=cant, role="host")
    with pytest.raises(RecordAuthzError):
        fanout_record_e2ee(
            "record:x", from_id="p_a", payload=cant, role="guest", capabilities=["comment"]
        )
    for role in ("guest", "producer"):
        echo = fanout_record_e2ee(
            "record:x",
            from_id="p_a",
            payload=cant,
            role=role,
            capabilities=["monitor"],
            roster_ids={"p_a", "p_host"},
        )
        assert echo["command_type"] == "E2ee"


@pytest.mark.parametrize("reason", ["unsupported", "no-link-keys", "encrypt-failed"])
def test_a_cant_reaches_the_host_alone_with_its_reason(
    monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    from podcast_mcp.services.record import e2ee_relay

    published: list[tuple[str, dict]] = []

    class Hub:
        def publish(self, key: str, event: dict) -> None:
            published.append((key, event))

    monkeypatch.setattr(e2ee_relay, "get_hub", Hub)
    fanout_record_e2ee(
        "record:x",
        from_id="p_a",
        payload={"kind": "cant", "reason": reason},
        role="guest",
        capabilities=["monitor"],
    )
    assert published == [
        (
            "record:x",
            {
                "plane": "record",
                "type": "E2ee",
                "from": "p_a",
                "to": "p_host",
                "kind": "cant",
                "reason": reason,
            },
        )
    ]


@pytest.mark.parametrize(
    "payload",
    [
        {"kind": "cant"},
        {"kind": "cant", "reason": "other"},
        {"kind": "cant", "reason": "Unsupported"},
        {"kind": "cant", "reason": "encrypt_failed"},
        {"kind": "cant", "reason": "encrypt-failed "},
        {"kind": "cant", "reason": ["unsupported"]},
        {"kind": "cant", "reason": "unsupported", "to": "p_b"},
        {"kind": "cant", "reason": "unsupported", "detail": "x"},
    ],
)
def test_a_cant_carries_one_known_reason_and_nothing_else(payload):
    with pytest.raises(CodedValueError, match="invalid e2ee payload"):
        fanout_record_e2ee(
            "record:x", from_id="p_a", payload=payload, role="guest", capabilities=["monitor"]
        )


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"kind": "hello", "public_key": EXCHANGE_KEY},
        {"kind": "hello", "public_key": EXCHANGE_KEY, "proof": PROOF, "extra": 1},
        {"kind": "hello", "public_key": "not base64url!", "proof": PROOF},
        # A P-256 point alone, with no ML-KEM half, or a half of the wrong size.
        {"kind": "hello", "public_key": POINT, "proof": PROOF},
        {"kind": "hello", "public_key": EXCHANGE_KEY + "k", "proof": PROOF},
        {"kind": "hello", "public_key": EXCHANGE_KEY + "\n", "proof": PROOF},
        {**_seal("p_a"), "wrapped": {**_seal("p_a")["wrapped"], "kem": KEM[:-1]}},
        {
            **_seal("p_a"),
            "wrapped": {k: v for k, v in _seal("p_a")["wrapped"].items() if k != "kem"},
        },
        {**_seal("p_a"), "wrapped": {**_seal("p_a")["wrapped"], "epoch": -1}},
        {**_seal("p_a"), "wrapped": {**_seal("p_a")["wrapped"], "epoch": 2**32}},
        {**_seal("p_a"), "wrapped": {**_seal("p_a")["wrapped"], "keyId": 256}},
        {**_seal("p_a"), "wrapped": {**_seal("p_a")["wrapped"], "epoch": "1"}},
        {**_seal("p_a"), "wrapped": {**_seal("p_a")["wrapped"], "epoch": True}},
        {**_seal("p_a"), "to": ""},
    ],
)
def test_malformed_messages_are_refused(payload):
    with pytest.raises(CodedValueError, match="invalid e2ee payload"):
        fanout_record_e2ee("record:x", from_id="p_host", payload=payload, role="host")


def test_a_hello_reaches_the_host_and_the_seal_comes_back_to_that_person_alone(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav)
    token = room["guest"]["token"]
    url = (
        f"/api/host/ws?document_client_id=doc-test&path={quote(str(ws.path))}"
        "&client_id=host-a&role=viewer&label=Host"
    )
    with client.websocket_connect(url) as host:
        _drain_until(host, lambda m: m.get("plane") == "record" and m.get("snapshot") is not None)
        with (
            client.websocket_connect(f"/api/rec/{token}/ws?name=Ava") as ava,
            client.websocket_connect(f"/api/rec/{token}/ws?name=Bea") as bea,
        ):
            pid_ava = _join(ava, "Ava")
            pid_bea = _join(bea, "Bea")
            _send(ava, _hello(), 2)
            ack = _drain_until(ava, lambda m: m.get("command_type") == "E2ee")
            assert ack["type"] == "Echo"
            got = _drain_until(host, lambda m: m.get("type") == "E2ee", n=60)
            assert got["from"] == pid_ava
            assert got["to"] == "p_host"
            assert got["public_key"] == EXCHANGE_KEY
            _send(host, _seal(pid_ava), 9)
            seal = _drain_until(ava, lambda m: m.get("type") == "E2ee")
            assert seal["from"] == "p_host"
            assert seal["wrapped"]["epoch"] == 1
            # Bea hears nothing of it: a hub event published after both reaches
            # her first. Her own hello then reaches the host, not Ava.
            _send(bea, _hello(), 2)
            seen = _drain_until(host, lambda m: m.get("type") == "E2ee", n=60)
            assert seen["from"] == pid_bea
            bea.send_json(
                {
                    "type": "Record",
                    "command_type": "UpdateName",
                    "payload": {"display_name": "Bea B"},
                    "client_seq": 3,
                }
            )
            nxt = _drain_until(bea, lambda m: m.get("type") in ("E2ee", "Applied"))
            assert nxt["type"] == "Applied"
            # A page that can't hear the room says so to the host, and only the host.
            _send(bea, {"kind": "cant", "reason": "no-link-keys"}, 4)
            cant = _drain_until(host, lambda m: m.get("type") == "E2ee", n=60)
            assert cant["from"] == pid_bea
            assert cant["to"] == "p_host"
            assert cant["kind"] == "cant"
            assert cant["reason"] == "no-link-keys"
            store = cached_sync_store(sync_db_path(ws.project), table_prefix="record_")
            assert "E2ee" not in [row["type"] for row in store.commands_after(0)]


def test_a_guest_cannot_seal_a_key(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _ws, room, client = _room(minimal_project, sample_wav)
    token = room["guest"]["token"]
    with (
        client.websocket_connect(f"/api/rec/{token}/ws?name=Ava") as ava,
        client.websocket_connect(f"/api/rec/{token}/ws?name=Bea") as bea,
    ):
        _join(ava, "Ava")
        pid_bea = _join(bea, "Bea")
        _send(ava, _seal(pid_bea), 2)
        err = _drain_until(ava, lambda m: m.get("type") == "Error")
        assert err["code"] == "forbidden"


def test_a_room_minted_outside_studio_on_a_media_server_says_its_links_carry_no_keys(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.services.collaboration import record_share
    from podcast_mcp.services.record import live_media

    monkeypatch.delenv("PODCAST_LIVE_MEDIA_PROVIDER", raising=False)
    live_media.reset_live_media_for_tests()
    monkeypatch.setattr(record_share, "MESH_E2EE_ON", False)
    _ws, room, _client = _room(minimal_project, sample_wav)
    assert "live_keys_note" not in room
    monkeypatch.setenv("PODCAST_LIVE_MEDIA_PROVIDER", "cloudflare")
    monkeypatch.setenv("PODCAST_CLOUDFLARE_SFU_APP_ID", "app123")
    monkeypatch.setenv("PODCAST_CLOUDFLARE_SFU_APP_SECRET", "sekret-value")
    live_media.reset_live_media_for_tests()
    _ws, room, _client = _room(minimal_project, sample_wav)
    assert "Invite sheet" in room["live_keys_note"]
    assert "won't hear the room" in room["live_keys_note"]


def test_a_browser_to_browser_room_says_so_too_once_it_is_encrypted(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.services.collaboration import record_share
    from podcast_mcp.services.record import live_media

    monkeypatch.delenv("PODCAST_LIVE_MEDIA_PROVIDER", raising=False)
    live_media.reset_live_media_for_tests()
    monkeypatch.setattr(record_share, "MESH_E2EE_ON", True)
    assert record_share.live_keys_note() == record_share.LIVE_KEYS_NOTE
    _ws, room, _client = _room(minimal_project, sample_wav)
    assert "Invite sheet" in room["live_keys_note"]
    # It no longer says the media server: it holds for every room.
    assert "media server" not in room["live_keys_note"]


def test_the_cli_says_a_room_on_a_media_server_needs_studio_links(capsys, monkeypatch):
    from podcast_mcp.cli import record as cli_record
    from podcast_mcp.services.collaboration import record_share
    from podcast_mcp.services.collaboration.record_share import LIVE_KEYS_NOTE

    monkeypatch.setattr(record_share, "live_keys_note", lambda: LIVE_KEYS_NOTE)
    cli_record.echo_live_keys_note({"live_keys_note": LIVE_KEYS_NOTE})
    assert f"Note: {LIVE_KEYS_NOTE}" in capsys.readouterr().err
    cli_record.echo_live_keys_note({})
    assert f"Note: {LIVE_KEYS_NOTE}" in capsys.readouterr().err
    monkeypatch.setattr(record_share, "live_keys_note", lambda: None)
    cli_record.echo_live_keys_note({})
    assert capsys.readouterr().err == ""
