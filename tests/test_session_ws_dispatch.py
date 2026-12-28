"""Characterization and unit tests for ``services.session_sync.ws_messages``."""

from __future__ import annotations

from podcast_mcp.gui.routes.session import apply_ws_client_message
from podcast_mcp.models import load_project
from podcast_mcp.services.session_sync import (
    ROSTER_REQUEST,
    SessionSyncService,
    dispatch_ws_client_message,
    retry_command_id,
    submit_client_command,
)


def test_dispatch_ws_client_message_handles_all_frame_types(minimal_project) -> None:
    proj = load_project(minimal_project)
    svc = SessionSyncService(proj)

    # Record and unknown/ViewerState frames are no-ops at the message dispatcher.
    assert dispatch_ws_client_message(
        svc, {"type": "Record"}, client_id="c1", role="viewer", label="Host", seq=4
    ) == (None, 4)
    assert dispatch_ws_client_message(
        svc, {"type": "ViewerState"}, client_id="c1", role="viewer", label="Host", seq=4
    ) == (None, 4)

    # Throttle callback gates ROSTER_REQUEST without touching service state.
    assert dispatch_ws_client_message(
        svc,
        {"type": ROSTER_REQUEST},
        client_id="c1",
        role="viewer",
        label="Host",
        seq=4,
        allow_roster_request=lambda: False,
    ) == (None, 4)
    roster, next_seq = dispatch_ws_client_message(
        svc,
        {"type": ROSTER_REQUEST},
        client_id="c1",
        role="viewer",
        label="Host",
        seq=4,
        allow_roster_request=lambda: True,
    )
    assert next_seq == 4
    assert roster is not None and roster["type"] == "Presence"

    # Command applied -> delta Echo; retry with omitted command_id -> idempotent full snapshot Echo.
    cmd_msg = {
        "type": "Command",
        "command_type": "SetPlayhead",
        "payload": {"playhead_sec": 3.5},
        "client_seq": 1,
    }
    echo1, next_seq = dispatch_ws_client_message(
        svc, cmd_msg, client_id="c1", role="viewer", label="Host", seq=4
    )
    assert next_seq == 4
    assert echo1 is not None and echo1["type"] == "Echo"
    assert echo1["snapshot"]["playhead_sec"] == 3.5
    assert echo1["command"]["command_id"] == retry_command_id(
        client_id="c1",
        client_seq=1,
        role="viewer",
        type="SetPlayhead",
        payload={"playhead_sec": 3.5},
    )

    echo_retry, _ = dispatch_ws_client_message(
        svc, cmd_msg, client_id="c1", role="viewer", label="Host", seq=4
    )
    assert echo_retry is not None
    assert echo_retry["type"] == "Echo"
    assert echo_retry["idempotent"] is True
    assert echo_retry["server_seq"] == echo1["snapshot"]["server_seq"]

    # Client sequence conflict yields structured Error frame with derived command_id.
    conflict_msg = {
        "type": "Command",
        "command_type": "SetPlayhead",
        "payload": {"playhead_sec": 9.0},
        "client_seq": 1,
    }
    conflict, next_seq = dispatch_ws_client_message(
        svc, conflict_msg, client_id="c1", role="viewer", label="Host", seq=4
    )
    assert next_seq == 4
    assert conflict is not None
    assert conflict["type"] == "Error"
    assert conflict["code"] == "client_seq_conflict"
    assert conflict["client_seq"] == 1
    assert conflict["command_id"] == retry_command_id(
        client_id="c1",
        client_seq=1,
        role="viewer",
        type="SetPlayhead",
        payload={"playhead_sec": 9.0},
    )

    # Ack and Presence advance the sequence counter and update presence state.
    ack_out, next_seq = dispatch_ws_client_message(
        svc,
        {"type": "Ack", "acked_server_seq": 1},
        client_id="c1",
        role="viewer",
        label="Host",
        seq=4,
    )
    assert (ack_out, next_seq) == (None, 5)

    pres_out, next_seq = dispatch_ws_client_message(
        svc,
        {"type": "Presence", "playhead_sec": 3.5, "meta": {"cursor": {"sec": 1.0}}},
        client_id="c1",
        role="viewer",
        label=None,
        seq=next_seq,
    )
    assert (pres_out, next_seq) == (None, 6)
    clients = {c["client_id"]: c for c in svc.snapshot()["clients"]}
    assert clients["c1"]["acked_server_seq"] == 1
    assert clients["c1"]["playhead_sec"] == 3.5


def test_submit_client_command_derives_id_with_causation(minimal_project) -> None:
    proj = load_project(minimal_project)
    svc = SessionSyncService(proj)

    res = submit_client_command(
        svc,
        command_type="SetPlayhead",
        payload={"playhead_sec": 2.25},
        client_id="http-1",
        role="viewer",
        client_seq=7,
        causation_id="cause-9",
    )
    assert res["type"] == "Applied"
    assert res["command"]["causation_id"] == "cause-9"
    assert res["command"]["command_id"] == retry_command_id(
        client_id="http-1",
        client_seq=7,
        role="viewer",
        type="SetPlayhead",
        payload={"playhead_sec": 2.25},
        causation_id="cause-9",
    )


def test_apply_ws_client_message_throttle_adapter(minimal_project, monkeypatch) -> None:
    proj = load_project(minimal_project)
    svc = SessionSyncService(proj)
    seen_keys: list[str] = []

    def _deny(key: str) -> bool:
        seen_keys.append(key)
        return False

    monkeypatch.setattr("podcast_mcp.gui.routes.session.ws_roster_request_allowed", _deny)
    out, seq = apply_ws_client_message(
        svc,
        {"type": ROSTER_REQUEST},
        client_id="host-abc",
        role="viewer",
        label="Host",
        seq=2,
    )
    assert seen_keys == ["host:host-abc"]
    assert (out, seq) == (None, 2)
