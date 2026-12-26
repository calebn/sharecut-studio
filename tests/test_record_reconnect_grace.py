"""A guest or producer whose last socket drops keeps their place for a grace (#5654, #5683).

A producer is held 5 s; a recorded guest is held 30 s and reads Reconnecting… meanwhile.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.routes import record_ws_guest
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace, WorkspaceQuiescingError
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record import leave_grace
from podcast_mcp.services.record import service as record_service
from podcast_mcp.services.record.control import RecordControlService
from podcast_mcp.services.record.leave_grace import PendingLeave, PendingLeaves
from podcast_mcp.services.record.service import (
    RecordSessionService,
    claim_connection,
    record_hub_key,
    release_connection,
    reset_record_runtime_for_tests,
)
from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID
from podcast_mcp.services.session_sync import get_hub


@dataclass
class _Leave:
    delay_s: float
    fn: Callable[[], None]
    cancelled: bool = False

    def cancel(self) -> None:
        self.cancelled = True


@dataclass
class _CapturedLeaves:
    leaves: list[_Leave] = field(default_factory=list)

    def schedule(self, delay_s: float, fn: Callable[[], None]) -> _Leave:
        leave = _Leave(delay_s, fn)
        self.leaves.append(leave)
        return leave

    def fire_all(self) -> None:
        for leave in list(self.leaves):
            if not leave.cancelled:
                leave.fn()


@pytest.fixture
def captured_leaves(monkeypatch: pytest.MonkeyPatch) -> _CapturedLeaves:
    captured = _CapturedLeaves()
    monkeypatch.setattr(leave_grace, "_schedule_leave", captured.schedule)
    return captured


@pytest.fixture
def published(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    hub = get_hub()
    original = hub.publish

    def publish(key: str, event: dict[str, Any]) -> Any:
        events.append(event)
        return original(key, event)

    monkeypatch.setattr(hub, "publish", publish)
    return events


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


def _send(sock, command_type: str, payload: dict[str, Any], seq: int) -> None:
    sock.send_json(
        {"type": "Record", "command_type": command_type, "payload": payload, "client_seq": seq}
    )


def _until(sock, predicate, *, n: int = 20) -> dict[str, Any]:
    for _ in range(n):
        msg = sock.receive_json()
        if predicate(msg):
            return msg
    raise AssertionError("expected message not received")


def _ws_join(client, token: str, *, name: str, pid: str | None = None, lease: str | None = None):
    payload: dict[str, Any] = {"display_name": name}
    if pid:
        payload["participant_id"] = pid
        payload["lease"] = lease
    sock = client.websocket_connect(f"/api/rec/{token}/ws?client_id=grace-{name}")
    sock.__enter__()
    _send(sock, "Join", payload, 1)
    echo = _until(sock, lambda m: m.get("type") == "Echo")
    return sock, echo


def _ws_join_accepted(client, token: str, *, name: str):
    sock, echo = _ws_join(client, token, name=name)
    _send(sock, "Consent", {"accepted": True}, 2)
    _until(sock, lambda m: m.get("command_type") == "Consent")
    return sock, echo


def _close(sock) -> None:
    sock.__exit__(None, None, None)


def _svc(ws, room) -> RecordSessionService:
    return RecordSessionService(ws.project, session_id=room["session_id"])


def _person(svc: RecordSessionService, pid: str) -> dict[str, Any]:
    return next(p for p in svc.snapshot()["participants"] if p["participant_id"] == pid)


def _leave_rows(svc: RecordSessionService, pid: str) -> list[dict[str, Any]]:
    return [
        dict(row) for row in svc._store.commands_after(0) if row["client_id"] == f"disconnect:{pid}"
    ]


def _applied_leaves(events: list[dict[str, Any]], pid: str) -> list[dict[str, Any]]:
    return [
        e
        for e in events
        if e.get("type") == "Applied"
        and e.get("command", {}).get("type") == "Leave"
        and e.get("command", {}).get("participant_id") == pid
    ]


def test_rejoin_inside_the_grace_keeps_the_guest_in_place(
    minimal_project, sample_wav, captured_leaves, published
):
    ws, room, client = _room(minimal_project, sample_wav)
    token = room["guest"]["token"]
    sock, echo = _ws_join_accepted(client, token, name="Ava")
    pid, lease = echo["participant_id"], echo["lease"]
    svc = _svc(ws, room)
    joined_at = _person(svc, pid)["connected_wall_ms"]
    _close(sock)
    assert [leave.delay_s for leave in captured_leaves.leaves] == [30.0]
    assert _person(svc, pid)["connected"] is True
    sock, again = _ws_join(client, token, name="Ava", pid=pid, lease=lease)
    try:
        assert again["participant_id"] == pid
        assert captured_leaves.leaves[0].cancelled is True
        captured_leaves.fire_all()
        person = _person(svc, pid)
        assert person["connected"] is True
        assert person["connected_wall_ms"] == joined_at
        assert _leave_rows(svc, pid) == []
        assert _applied_leaves(published, pid) == []
    finally:
        _close(sock)


def test_the_grace_running_out_leaves_once(minimal_project, sample_wav, captured_leaves, published):
    ws, room, client = _room(minimal_project, sample_wav)
    sock, echo = _ws_join(client, room["guest"]["token"], name="Ava")
    pid = echo["participant_id"]
    svc = _svc(ws, room)
    _close(sock)
    assert _leave_rows(svc, pid) == []
    captured_leaves.fire_all()
    assert _person(svc, pid)["connected"] is False
    assert len(_leave_rows(svc, pid)) == 1
    assert len(_applied_leaves(published, pid)) == 1


def test_a_rejoin_that_beats_a_fired_callback_is_not_left(
    minimal_project, sample_wav, captured_leaves, published
):
    ws, room, client = _room(minimal_project, sample_wav)
    token = room["guest"]["token"]
    sock, echo = _ws_join(client, token, name="Ava")
    pid, lease = echo["participant_id"], echo["lease"]
    svc = _svc(ws, room)
    _close(sock)
    sock, _again = _ws_join(client, token, name="Ava", pid=pid, lease=lease)
    try:
        captured_leaves.leaves[0].fn()
        assert _person(svc, pid)["connected"] is True
        assert _leave_rows(svc, pid) == []
        assert _applied_leaves(published, pid) == []
    finally:
        _close(sock)


def test_removal_during_the_grace_cancels_the_leave(minimal_project, sample_wav, captured_leaves):
    ws, room, client = _room(minimal_project, sample_wav)
    sock, echo = _ws_join(client, room["guest"]["token"], name="Ava")
    pid = echo["participant_id"]
    svc = _svc(ws, room)
    _close(sock)
    response = client.post(
        "/api/record/command",
        json={
            "path": str(ws.path),
            "command_type": "RemoveParticipant",
            "payload": {"participant_id": pid},
        },
    )
    assert response.status_code == 200, response.text
    assert captured_leaves.leaves[0].cancelled is True
    assert record_service._LEAVES.held == {}
    captured_leaves.leaves[0].fn()
    assert _person(svc, pid)["removed"] is True
    assert _leave_rows(svc, pid) == []


def test_a_new_room_during_the_grace_gets_no_leave(
    minimal_project, sample_wav, captured_leaves, published
):
    ws, room, client = _room(minimal_project, sample_wav)
    sock, _echo = _ws_join(client, room["guest"]["token"], name="Ava")
    _close(sock)
    second = ShareService(ws).create_record_room()
    assert captured_leaves.leaves[0].cancelled is True
    published.clear()
    captured_leaves.leaves[0].fn()
    fresh = _svc(ws, second)
    assert fresh.snapshot()["participants"] == []
    assert fresh._store.commands_after(0) == []
    assert published == []


def test_a_replaced_socket_closing_schedules_nothing(minimal_project, sample_wav, captured_leaves):
    ws, room, _client = _room(minimal_project, sample_wav)
    svc = _svc(ws, room)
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
    release_connection(pid, "c1", hub_key=record_hub_key(ws.project))
    svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Ava",
        participant_id=pid,
        lease=echo["lease"],
        client_id="rec-guest-2",
        connection_id="c2",
        capabilities=["join", "monitor"],
        client_seq=1,
    )
    svc.disconnect(pid, connection_id="c1", grace=True)
    assert captured_leaves.leaves == []
    assert _person(svc, pid)["connected"] is True


def test_the_host_still_leaves_at_once(minimal_project, sample_wav, captured_leaves):
    ws, room, _client = _room(minimal_project, sample_wav)
    svc = _svc(ws, room)
    svc.join(
        role="host",
        display_name="Host",
        client_id="rec-host",
        connection_id="h1",
        capabilities=["join", "monitor"],
    )
    svc.disconnect(HOST_PARTICIPANT_ID, connection_id="h1", grace=True)
    assert captured_leaves.leaves == []
    assert _person(svc, HOST_PARTICIPANT_ID)["connected"] is False
    assert len(_leave_rows(svc, HOST_PARTICIPANT_ID)) == 1


def test_a_mid_take_drop_past_the_grace_keeps_the_take_roster(
    minimal_project, sample_wav, captured_leaves
):
    ws, room, client = _room(minimal_project, sample_wav)
    sock, echo = _ws_join(client, room["guest"]["token"], name="Ava")
    pid = echo["participant_id"]
    _send(sock, "Consent", {"accepted": True}, 2)
    _until(sock, lambda m: m.get("command_type") == "Consent")
    RecordControlService(ws).start()
    svc = _svc(ws, room)
    roster = svc.snapshot()["takes"][-1]["consented_participant_ids"]
    assert pid in roster
    _close(sock)
    assert _person(svc, pid)["connected"] is True
    captured_leaves.fire_all()
    snap = svc.snapshot()
    assert _person(svc, pid)["connected"] is False
    assert snap["state"] == "recording"
    assert snap["takes"][-1]["consented_participant_ids"] == roster


def test_a_direct_disconnect_without_grace_leaves_at_once(
    minimal_project, sample_wav, captured_leaves, published
):
    ws, room, _client = _room(minimal_project, sample_wav)
    svc = _svc(ws, room)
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
    svc.disconnect(pid, connection_id="c1")
    assert captured_leaves.leaves == []
    assert _person(svc, pid)["connected"] is False
    assert len(_leave_rows(svc, pid)) == 1
    assert len(_applied_leaves(published, pid)) == 1


def test_a_refused_rejoin_inside_the_grace_still_leaves(
    minimal_project, sample_wav, captured_leaves, published
):
    ws, room, client = _room(minimal_project, sample_wav)
    token = room["guest"]["token"]
    sock, echo = _ws_join(client, token, name="Ava")
    pid, lease = echo["participant_id"], echo["lease"]
    svc = _svc(ws, room)
    _close(sock)
    sock = client.websocket_connect(f"/api/rec/{token}/ws?client_id=grace-Ava")
    sock.__enter__()
    try:
        _send(sock, "Join", {"display_name": "Ava", "participant_id": pid, "lease": lease}, -1)
        _until(sock, lambda m: m.get("type") == "Error")
        assert captured_leaves.leaves[0].cancelled is False
        captured_leaves.fire_all()
        assert _person(svc, pid)["connected"] is False
        assert len(_leave_rows(svc, pid)) == 1
        assert len(_applied_leaves(published, pid)) == 1
    finally:
        _close(sock)


def test_a_stale_callback_does_not_cut_the_next_grace_short(
    minimal_project, sample_wav, captured_leaves
):
    ws, room, client = _room(minimal_project, sample_wav)
    token = room["guest"]["token"]
    sock, echo = _ws_join(client, token, name="Ava")
    pid, lease = echo["participant_id"], echo["lease"]
    svc = _svc(ws, room)
    _close(sock)
    sock, _again = _ws_join(client, token, name="Ava", pid=pid, lease=lease)
    _close(sock)
    first, second = captured_leaves.leaves
    first.fn()
    assert _person(svc, pid)["connected"] is True
    assert _leave_rows(svc, pid) == []
    second.fn()
    assert _person(svc, pid)["connected"] is False
    assert len(_leave_rows(svc, pid)) == 1


_REAL_SCHEDULE_LEAVE = leave_grace._schedule_leave


def test_the_real_timer_leaves_after_the_grace(minimal_project, sample_wav, monkeypatch):
    fired = threading.Event()
    elapsed: list[float] = []

    def schedule(delay_s: float, fn: Callable[[], None]):
        started = time.monotonic()

        def run() -> None:
            elapsed.append(time.monotonic() - started)
            try:
                fn()
            finally:
                fired.set()

        return _REAL_SCHEDULE_LEAVE(delay_s, run)

    monkeypatch.setattr(leave_grace, "_schedule_leave", schedule)
    monkeypatch.setattr(leave_grace, "RECORDED_RECONNECT_HOLD_MS", 20)
    ws, room, client = _room(minimal_project, sample_wav)
    sock, echo = _ws_join_accepted(client, room["guest"]["token"], name="Ava")
    pid = echo["participant_id"]
    svc = _svc(ws, room)
    _close(sock)
    assert fired.wait(5)
    assert elapsed[0] >= 0.015
    assert _person(svc, pid)["connected"] is False
    assert len(_leave_rows(svc, pid)) == 1
    assert record_service._LEAVES.held == {}


def test_a_clean_shutdown_applies_the_held_leave(
    minimal_project, sample_wav, captured_leaves, published
):
    ws, room, client = _room(minimal_project, sample_wav)
    sock, echo = _ws_join(client, room["guest"]["token"], name="Ava")
    pid = echo["participant_id"]
    svc = _svc(ws, room)
    _close(sock)
    assert _person(svc, pid)["connected"] is True
    record_service.flush_pending_leaves()
    assert captured_leaves.leaves[0].cancelled is True
    assert _person(svc, pid)["connected"] is False
    assert len(_leave_rows(svc, pid)) == 1
    assert record_service._LEAVES.held == {}


def test_a_failing_held_leave_does_not_stop_the_flush():
    leaves = PendingLeaves(threading.Lock(), set())
    fired: list[str] = []

    def boom() -> None:
        raise OSError("gone")

    for key, fire in (("a", boom), ("b", lambda: fired.append("b"))):
        pending = PendingLeave()
        pending.fire = fire
        leaves.held[key] = pending
    held = list(leaves.held.values())
    leaves.flush()
    assert fired == ["b"]
    assert leaves.held == {}
    assert all(pending.cancelled for pending in held)


def test_a_claim_before_the_defer_then_a_refused_join_still_leaves(
    minimal_project, sample_wav, captured_leaves, monkeypatch
):
    ws, room, _client = _room(minimal_project, sample_wav)
    svc = _svc(ws, room)
    hub_key = record_hub_key(ws.project)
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
    real_release = record_service._release_connection

    def release_then_claim(participant_id: str, connection_id: str, *, hub_key: str):
        released = real_release(participant_id, connection_id, hub_key=hub_key)
        claim_connection(participant_id, "c2", hub_key=hub_key)
        return released

    monkeypatch.setattr(record_service, "_release_connection", release_then_claim)
    svc.disconnect(pid, connection_id="c1", grace=True)
    monkeypatch.setattr(record_service, "_release_connection", real_release)
    release_connection(pid, "c2", hub_key=hub_key)
    captured_leaves.fire_all()
    assert _person(svc, pid)["connected"] is False
    assert len(_leave_rows(svc, pid)) == 1


def test_the_studio_shutting_down_applies_the_held_leave(
    minimal_project, sample_wav, captured_leaves
):
    ws, room, _client = _room(minimal_project, sample_wav)
    svc = _svc(ws, room)
    with TestClient(create_app()) as client:
        sock, echo = _ws_join(client, room["guest"]["token"], name="Ava")
        pid = echo["participant_id"]
        _close(sock)
        assert _person(svc, pid)["connected"] is True
    assert _person(svc, pid)["connected"] is False
    assert len(_leave_rows(svc, pid)) == 1


def _snapshots(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e["snapshot"] for e in events if e.get("type") == "Snapshot" and e.get("snapshot")]


def _held_since(snapshot: dict[str, Any], pid: str) -> int | None:
    person = next(p for p in snapshot["participants"] if p["participant_id"] == pid)
    return person.get("reconnecting_since_wall_ms")


def test_a_recorded_guest_reads_reconnecting_for_30_s_then_leaves(
    minimal_project, sample_wav, captured_leaves, published
):
    ws, room, client = _room(minimal_project, sample_wav)
    sock, echo = _ws_join_accepted(client, room["guest"]["token"], name="Ava")
    pid = echo["participant_id"]
    svc = _svc(ws, room)
    published.clear()
    before = time.time_ns() // 1_000_000
    _close(sock)
    assert [leave.delay_s for leave in captured_leaves.leaves] == [30.0]
    since = _held_since(svc.snapshot(), pid)
    assert since is not None and since >= before
    told = _snapshots(published)
    assert told and _held_since(told[-1], pid) == since
    assert _person(svc, pid)["connected"] is True
    captured_leaves.fire_all()
    person = _person(svc, pid)
    assert person["connected"] is False
    assert "reconnecting_since_wall_ms" not in person
    assert len(_applied_leaves(published, pid)) == 1


def test_a_rejoin_inside_the_hold_clears_reconnecting_without_a_left(
    minimal_project, sample_wav, captured_leaves, published
):
    ws, room, client = _room(minimal_project, sample_wav)
    token = room["guest"]["token"]
    sock, echo = _ws_join_accepted(client, token, name="Ava")
    pid, lease = echo["participant_id"], echo["lease"]
    svc = _svc(ws, room)
    _close(sock)
    assert _held_since(svc.snapshot(), pid) is not None
    published.clear()
    sock, _again = _ws_join(client, token, name="Ava", pid=pid, lease=lease)
    try:
        joins = [
            e
            for e in published
            if e.get("type") == "Applied" and e.get("command", {}).get("type") == "Join"
        ]
        assert joins and _held_since(joins[-1]["snapshot"], pid) is None
        assert _held_since(svc.snapshot(), pid) is None
        captured_leaves.fire_all()
        assert _person(svc, pid)["connected"] is True
        assert _applied_leaves(published, pid) == []
        takes = svc.snapshot()["takes"]
        assert takes == []
    finally:
        _close(sock)


def test_a_producer_keeps_the_5_s_drop_off_with_no_reconnecting(
    minimal_project, sample_wav, captured_leaves, published
):
    ws, room, client = _room(minimal_project, sample_wav)
    sock, echo = _ws_join(client, room["producer"]["token"], name="Pat")
    pid = echo["participant_id"]
    svc = _svc(ws, room)
    assert _person(svc, pid)["role"] == "producer"
    published.clear()
    _close(sock)
    assert [leave.delay_s for leave in captured_leaves.leaves] == [5.0]
    assert _held_since(svc.snapshot(), pid) is None
    assert _snapshots(published) == []
    captured_leaves.fire_all()
    assert _person(svc, pid)["connected"] is False


def test_a_chosen_leave_shows_left_at_once(minimal_project, sample_wav, captured_leaves, published):
    ws, room, client = _room(minimal_project, sample_wav)
    sock, echo = _ws_join(client, room["guest"]["token"], name="Ava")
    pid = echo["participant_id"]
    svc = _svc(ws, room)
    sock.close(code=record_ws_guest.RECORD_LEFT_CLOSE_CODE)
    _close(sock)
    assert captured_leaves.leaves == []
    person = _person(svc, pid)
    assert person["connected"] is False
    assert "reconnecting_since_wall_ms" not in person
    assert len(_applied_leaves(published, pid)) == 1


def test_a_hold_that_fires_while_the_workspace_is_quiescing_tries_again(
    minimal_project, sample_wav, captured_leaves, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav)
    sock, echo = _ws_join_accepted(client, room["guest"]["token"], name="Ava")
    pid = echo["participant_id"]
    svc = _svc(ws, room)
    _close(sock)
    first = captured_leaves.leaves[-1]

    def quiescing(_workspace):
        raise WorkspaceQuiescingError("closing")

    with monkeypatch.context() as patched:
        patched.setattr(leave_grace, "operation", quiescing)
        first.fn()
    retry = captured_leaves.leaves[-1]
    assert retry is not first and retry.delay_s == 5.0
    assert _held_since(svc.snapshot(), pid) is not None
    retry.fn()
    assert _person(svc, pid)["connected"] is False
    assert _held_since(svc.snapshot(), pid) is None


def test_a_failed_room_read_still_schedules_the_drop_off(
    minimal_project, sample_wav, captured_leaves, monkeypatch
):
    ws, room, client = _room(minimal_project, sample_wav)
    sock, echo = _ws_join(client, room["guest"]["token"], name="Ava")
    pid = echo["participant_id"]
    svc = _svc(ws, room)

    def broken(*_args):
        raise RuntimeError("read failed")

    with monkeypatch.context() as patched:
        patched.setattr(leave_grace, "find_participant", broken)
        _close(sock)
    assert [leave.delay_s for leave in captured_leaves.leaves] == [5.0]
    captured_leaves.fire_all()
    assert _person(svc, pid)["connected"] is False


def test_a_guest_who_never_accepted_is_gone_at_5_s_and_stops_blocking_the_start(
    minimal_project, sample_wav, captured_leaves, published
):
    ws, room, client = _room(minimal_project, sample_wav)
    sock, echo = _ws_join(client, room["guest"]["token"], name="Ben")
    pid = echo["participant_id"]
    svc = _svc(ws, room)
    assert [row["participant_id"] for row in svc.snapshot()["start_blockers"]] == [pid]
    published.clear()
    _close(sock)
    assert [leave.delay_s for leave in captured_leaves.leaves] == [5.0]
    assert _held_since(svc.snapshot(), pid) is None
    assert _snapshots(published) == []
    captured_leaves.fire_all()
    assert _person(svc, pid)["connected"] is False
    assert svc.snapshot()["start_blockers"] == [{"code": "no_recorder"}]


def _take_one_with_ava(client, ws, room, svc):
    sock, echo = _ws_join_accepted(client, room["guest"]["token"], name="Ava")
    ctrl = RecordControlService(ws)
    ctrl.submit_host("Join", {"display_name": "Host"})
    ctrl.submit_host("Start", {})
    return sock, echo, ctrl


def test_a_guest_who_took_part_in_a_take_is_held_30_s_even_when_pending_again(
    minimal_project, sample_wav, captured_leaves
):
    ws, room, client = _room(minimal_project, sample_wav)
    svc = _svc(ws, room)
    sock, echo, ctrl = _take_one_with_ava(client, ws, room, svc)
    pid, lease = echo["participant_id"], echo["lease"]
    ctrl.stop()
    _close(sock)
    captured_leaves.leaves.clear()
    sock, _again = _ws_join(client, room["guest"]["token"], name="Ava", pid=pid, lease=lease)
    assert _person(svc, pid)["consented"] is None
    _close(sock)
    assert [leave.delay_s for leave in captured_leaves.leaves] == [30.0]
    assert _held_since(svc.snapshot(), pid) is not None


def test_a_guest_who_declined_after_recording_is_held_30_s(
    minimal_project, sample_wav, captured_leaves
):
    ws, room, client = _room(minimal_project, sample_wav)
    svc = _svc(ws, room)
    sock, echo, _ctrl = _take_one_with_ava(client, ws, room, svc)
    pid = echo["participant_id"]
    _send(sock, "Consent", {"accepted": False}, 3)
    _until(sock, lambda m: m.get("command_type") == "Consent")
    assert _person(svc, pid)["consented"] is False
    captured_leaves.leaves.clear()
    _close(sock)
    assert [leave.delay_s for leave in captured_leaves.leaves] == [30.0]


def test_a_guest_who_only_declined_mid_take_did_not_take_part(
    minimal_project, sample_wav, captured_leaves
):
    ws, room, client = _room(minimal_project, sample_wav)
    svc = _svc(ws, room)
    _sock, _echo, ctrl = _take_one_with_ava(client, ws, room, svc)
    ben, ben_echo = _ws_join(client, room["guest"]["token"], name="Ben")
    pid = ben_echo["participant_id"]
    _send(ben, "Consent", {"accepted": False}, 3)
    _until(ben, lambda m: m.get("command_type") == "Consent")
    assert _person(svc, pid)["consented"] is False
    assert svc.snapshot()["takes"][-1]["consent_windows"][pid] == []
    captured_leaves.leaves.clear()
    _close(ben)
    assert [leave.delay_s for leave in captured_leaves.leaves] == [5.0]
    assert _held_since(svc.snapshot(), pid) is None
    ctrl.stop()


def test_a_guest_who_never_accepted_is_held_5_s_while_a_take_runs_without_them(
    minimal_project, sample_wav, captured_leaves
):
    ws, room, client = _room(minimal_project, sample_wav)
    svc = _svc(ws, room)
    _sock, _echo, ctrl = _take_one_with_ava(client, ws, room, svc)
    ben, ben_echo = _ws_join(client, room["guest"]["token"], name="Ben")
    captured_leaves.leaves.clear()
    _close(ben)
    assert [leave.delay_s for leave in captured_leaves.leaves] == [5.0]
    assert _held_since(svc.snapshot(), ben_echo["participant_id"]) is None
    ctrl.stop()
