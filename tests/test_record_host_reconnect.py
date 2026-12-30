"""Host live-room reconnect: forced pause, remint guard, restart, landing."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp.tools.review import create_record_room_tool
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_access import lookup_share
from podcast_mcp.services.record.commands import RecordCommand
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.landing_math import ALIGN_DRIFT_MS
from podcast_mcp.services.record.reducer import RecordStateError
from podcast_mcp.services.record.service import (
    _CONN_LOCK,
    _HOST_CONNS,
    RecordSessionService,
    _persist_host_offline_since,
    apply_record_ws_message,
    assert_no_open_take,
    infer_host_offline_since,
    next_record_client_seq,
    record_hub_key,
    reset_record_runtime_for_tests,
)
from podcast_mcp.services.record.state import (
    HOST_OFFLINE_PAUSE_MS,
    HOST_PARTICIPANT_ID,
    TAKE_OPEN_REMINT_MSG,
    empty_record_snapshot,
)
from podcast_mcp.services.record.upload import (
    KEEPER_SAMPLE_RATE,
    RecordUploadService,
    UploadPartOptions,
    sha256_hex,
)
from podcast_mcp.util.wav import pcm_wav_header


def _isolate() -> None:
    reset_record_runtime_for_tests()


def _seed(minimal_project, sample_wav):
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def _pcm(n: int = 480) -> tuple[bytes, str, str]:
    pcm = bytes([i % 256 for i in range(n)])
    wav = pcm_wav_header(len(pcm)) + pcm
    return pcm, sha256_hex(pcm), sha256_hex(wav)


def _ack(
    uploader: RecordUploadService,
    *,
    session_id: str,
    take: int,
    pid: str,
    segment: int,
    join_offset_ms: int,
    nbytes: int = 480,
) -> None:
    pcm, digest, file_hash = _pcm(nbytes)
    uploader.ingest_part(
        session_id=session_id,
        take_index=take,
        participant_id=pid,
        segment_index=segment,
        part_seq=0,
        data=pcm,
        digest=digest,
        file_sha256=file_hash,
        final=True,
        options=UploadPartOptions(expected_parts=1, join_offset_ms=join_offset_ms),
    )


def _cmd(ctype: str, *, pid: str = "p_host", payload: dict | None = None, seq: int | None = None):
    return RecordCommand.parse(
        command_type=ctype,
        payload=payload or {},
        client_id="cli",
        role="host" if pid == "p_host" else "guest",
        participant_id=pid,
        client_seq=seq if seq is not None else next_record_client_seq(),
    )


def _consent_room(ws, room):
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
    svc.submit(_cmd("Join", payload={"display_name": "Host"}), now_wall_ms=0)
    return svc, echo["participant_id"]


def test_service_host_leave_join_threshold_and_resume(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, _guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=10)
    svc.disconnect(HOST_PARTICIPANT_ID)
    snap = svc.snapshot()
    assert snap["state"] == "recording"
    assert snap["host_offline_since_wall_ms"]
    svc.submit(
        _cmd("Join", payload={"display_name": "Host"}),
        now_wall_ms=snap["host_offline_since_wall_ms"] + HOST_OFFLINE_PAUSE_MS,
    )
    paused = svc.snapshot()
    assert paused["state"] == "paused"
    assert paused["pause_reason"] == "host_reconnect"
    assert paused["takes"][0]["pauses"][0]["pause_reason"] == "host_reconnect"
    svc.submit(_cmd("Resume"), now_wall_ms=40_000)
    resumed = svc.snapshot()
    assert resumed["state"] == "recording"
    assert resumed["pause_reason"] is None


def test_restart_empty_conns_still_pauses_on_host_join(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, _guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=10)
    svc.submit(_cmd("Leave"), now_wall_ms=20_000)
    assert svc.snapshot()["host_offline_since_wall_ms"] == 20_000
    db_path = Path(ws.project.workspace_dir) / "artifacts" / "session" / "sync.db"
    assert db_path.is_file()
    reset_record_runtime_for_tests()
    fresh = RecordSessionService(ws.project, session_id=room["session_id"])
    assert fresh.snapshot()["host_offline_since_wall_ms"] == 20_000
    fresh.join(
        role="host",
        display_name="Host",
        client_id="host-restart",
        connection_id="h-restart",
        capabilities=["join", "monitor"],
    )
    # join() uses wall clock; offline-since is 20s epoch so the gap always exceeds 10s
    out = fresh.snapshot()
    assert out["state"] == "paused"
    assert out["pause_reason"] == "host_reconnect"
    assert out["host_offline_since_wall_ms"] is None


def test_remint_refused_while_recording_or_paused_allowed_when_idle(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, _guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=10)
    with pytest.raises(RecordStateError, match="A take is open"):
        ShareService(ws).create_record_room()
    client = TestClient(create_app())
    conflict = client.post("/api/shares/record", json={"path": str(ws.path)})
    assert conflict.status_code == 409
    assert TAKE_OPEN_REMINT_MSG in conflict.json()["detail"]
    runner = CliRunner()
    cli = runner.invoke(cli_app, ["review", "share", "--project", str(ws.path), "--kind", "record"])
    assert cli.exit_code != 0
    assert TAKE_OPEN_REMINT_MSG in cli.output
    with pytest.raises(RecordStateError, match="A take is open"):
        create_record_room_tool(str(ws.path))
    svc.submit(_cmd("Pause"), now_wall_ms=20)
    with pytest.raises(RecordStateError, match="A take is open"):
        ShareService(ws).create_record_room()
    svc.submit(_cmd("Stop"), now_wall_ms=30)
    idle = ShareService(ws).create_record_room()
    assert idle["session_id"] != room["session_id"]
    fresh = RecordSessionService(ws.project, session_id=idle["session_id"])
    assert fresh.snapshot()["state"] == "lobby"
    for role in ("guest", "producer"):
        with pytest.raises(KeyError):
            lookup_share(room[role]["token"], kind="record")
        assert lookup_share(idle[role]["token"], kind="record")["session_id"] == idle["session_id"]
    assert RecordSessionService.active_session_id(ws.project) == idle["session_id"]


def test_host_reconnect_after_remint_uses_new_room_link(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    old = ShareService(ws).create_record_room()
    new = ShareService(ws).create_record_room()
    client = TestClient(create_app())
    dead = client.get(f"/api/rec/{old['producer']['token']}/bootstrap")
    assert dead.status_code == 404
    assert dead.headers["x-sharecut-error-code"] == "share_not_found"
    live = client.get(f"/api/rec/{new['producer']['token']}/bootstrap")
    assert live.status_code == 200
    assert live.json()["session_id"] == new["session_id"]


def test_land_after_host_reconnect_pause_clips_abut(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Leave"), now_wall_ms=20_000)
    svc.submit(_cmd("Join", payload={"display_name": "Host"}), now_wall_ms=35_000)
    assert svc.snapshot()["state"] == "paused"
    svc.submit(_cmd("Resume"), now_wall_ms=50_000)
    svc.submit(_cmd("Stop"), now_wall_ms=51_000)
    uploader = RecordUploadService(ws.project)
    _ack(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=0,
        join_offset_ms=0,
        nbytes=960,
    )
    _ack(
        uploader,
        session_id=room["session_id"],
        take=0,
        pid=guest,
        segment=1,
        join_offset_ms=35_000,
        nbytes=480,
    )
    result = RecordLandingService(ws).land(align=lambda _p: None)
    clips = sorted(result["clips"], key=lambda row: row["segment_index"])
    assert len(clips) == 2
    assert clips[0]["track_id"] == clips[1]["track_id"]
    assert clips[1]["timeline_start"] == pytest.approx(35.0)
    # Host keeper re-arm after a WS blip is covered by
    # gui/web/src/record/useHostKeeperCapture.test.ts (resetKey stays put
    # under 10s; host-reconnect pause seq remounts).


@pytest.mark.parametrize(
    ("guest_extra_ms", "fallback"),
    [(0, False), (ALIGN_DRIFT_MS + 10, True)],
)
def test_land_after_host_reconnect_pause_reports_drift(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, guest_extra_ms, fallback
):
    """US-2 step 5: sample-count vs recording-clock drift across a host-reconnect pause."""
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    svc.submit(_cmd("Leave"), now_wall_ms=1_000)
    svc.submit(_cmd("Join", payload={"display_name": "Host"}), now_wall_ms=12_000)
    snap = svc.snapshot()
    assert snap["state"] == "paused"
    assert snap["pause_reason"] == "host_reconnect"
    svc.submit(_cmd("Resume"), now_wall_ms=13_000)
    svc.submit(_cmd("Stop"), now_wall_ms=14_000)
    # Recording clock: 12 s before the forced pause, 1 s after Resume.
    per_second = KEEPER_SAMPLE_RATE * 2  # mono s16
    extra = guest_extra_ms * per_second // 1000
    uploader = RecordUploadService(ws.project)
    for pid, tail in ((HOST_PARTICIPANT_ID, per_second), (guest, per_second + extra)):
        _ack(
            uploader,
            session_id=room["session_id"],
            take=0,
            pid=pid,
            segment=0,
            join_offset_ms=0,
            nbytes=12 * per_second,
        )
        _ack(
            uploader,
            session_id=room["session_id"],
            take=0,
            pid=pid,
            segment=1,
            join_offset_ms=12_000,
            nbytes=tail,
        )
    result = RecordLandingService(ws).land(align=lambda _p: None)
    assert result["align_fallback"] is fallback
    assert result["drift_ms"] == pytest.approx(float(guest_extra_ms), abs=1.0)
    rows = {row["participant_id"]: row for row in result["drift"]}
    assert rows[HOST_PARTICIPANT_ID].get("reference") is True
    assert rows[HOST_PARTICIPANT_ID]["drift_ms"] == pytest.approx(0.0, abs=1.0)
    assert rows[guest]["drift_ms"] == pytest.approx(float(guest_extra_ms), abs=1.0)


def test_restart_without_leave_still_pauses_on_host_join(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, _guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=10)
    host = next(
        p for p in svc.snapshot()["participants"] if p["participant_id"] == HOST_PARTICIPANT_ID
    )
    assert host["connected"] is True
    assert svc.snapshot()["host_offline_since_wall_ms"] is None
    reset_record_runtime_for_tests()
    fresh = RecordSessionService(ws.project, session_id=room["session_id"])
    ghost = next(
        p for p in fresh.snapshot()["participants"] if p["participant_id"] == HOST_PARTICIPANT_ID
    )
    assert ghost["connected"] is True
    fresh.join(
        role="host",
        display_name="Host",
        client_id="host-crash",
        connection_id="h-crash",
        capabilities=["join", "monitor"],
    )
    out = fresh.snapshot()
    assert out["state"] == "paused"
    assert out["pause_reason"] == "host_reconnect"
    assert out["host_offline_since_wall_ms"] is None


@pytest.mark.parametrize(("close_wall_ms", "return_wall_ms"), [(4_900, 10_100), (5_100, 10_200)])
def test_observed_host_disconnect_uses_close_time_for_reconnect_threshold(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, close_wall_ms, return_wall_ms
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, _guest = _consent_room(ws, room)
    clock = {"wall_ms": 0}
    monkeypatch.setattr(
        "podcast_mcp.services.record.room_clock.now_ns",
        lambda _hub_key: clock["wall_ms"] * 1_000_000,
    )
    svc.join(
        role="host",
        display_name="Host",
        client_id="host-live",
        connection_id="h-live",
        capabilities=["join", "monitor"],
    )
    svc.submit(_cmd("Start"), now_wall_ms=0)
    clock["wall_ms"] = close_wall_ms
    svc.disconnect(HOST_PARTICIPANT_ID, connection_id="h-live")
    snap = svc.snapshot()
    assert snap["state"] == "recording"
    assert snap["host_offline_since_wall_ms"] == close_wall_ms

    clock["wall_ms"] = return_wall_ms
    svc.join(
        role="host",
        display_name="Host",
        client_id="host-return",
        connection_id="h-return",
        capabilities=["join", "monitor"],
    )
    assert svc.snapshot()["state"] == "recording"

    clock["wall_ms"] = 11_000
    svc.disconnect(HOST_PARTICIPANT_ID, connection_id="h-return")
    clock["wall_ms"] = 21_100
    svc.join(
        role="host",
        display_name="Host",
        client_id="host-late-return",
        connection_id="h-late-return",
        capabilities=["join", "monitor"],
    )
    assert svc.snapshot()["state"] == "paused"
    assert svc.snapshot()["pause_reason"] == "host_reconnect"


@pytest.mark.parametrize(("close_wall_ms", "return_wall_ms"), [(9_000, 12_000), (31_000, 32_000)])
def test_delayed_host_disconnect_uses_stale_beat_for_reconnect_threshold(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, close_wall_ms, return_wall_ms
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, _guest = _consent_room(ws, room)
    clock = {"wall_ms": 1_000}
    monkeypatch.setattr(
        "podcast_mcp.services.record.room_clock.now_ns",
        lambda _hub_key: clock["wall_ms"] * 1_000_000,
    )
    svc.join(
        role="host",
        display_name="Host",
        client_id="host-live",
        connection_id="h-live",
        capabilities=["join", "monitor"],
    )
    svc.submit(_cmd("Start"), now_wall_ms=1_000)
    clock["wall_ms"] = close_wall_ms
    svc.disconnect(HOST_PARTICIPANT_ID, connection_id="h-live")
    assert svc.snapshot()["host_offline_since_wall_ms"] == 1_000

    clock["wall_ms"] = return_wall_ms
    svc.join(
        role="host",
        display_name="Host",
        client_id="host-return",
        connection_id="h-return",
        capabilities=["join", "monitor"],
    )
    assert svc.snapshot()["state"] == "paused"
    assert svc.snapshot()["pause_reason"] == "host_reconnect"


def test_new_take_ignores_stopped_interval_when_host_reconnects(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, _guest = _consent_room(ws, room)
    clock = {"wall_ms": 1_000}
    monkeypatch.setattr(
        "podcast_mcp.services.record.room_clock.now_ns",
        lambda _hub_key: clock["wall_ms"] * 1_000_000,
    )
    svc.join(
        role="host",
        display_name="Host",
        client_id="host-live",
        connection_id="h-live",
        capabilities=["join", "monitor"],
    )
    svc.submit(_cmd("Start"), now_wall_ms=1_000)
    svc.submit(_cmd("Stop"), now_wall_ms=2_000)

    clock["wall_ms"] = 100_000
    svc.submit(_cmd("Start"), now_wall_ms=100_000)
    assert svc.snapshot()["host_last_beat_wall_ms"] == 100_000
    clock["wall_ms"] = 100_050
    svc.join(
        role="host",
        display_name="Host",
        client_id="host-second",
        connection_id="h-second",
        capabilities=["join", "monitor"],
    )
    assert svc.snapshot()["state"] == "recording"

    svc.disconnect(HOST_PARTICIPANT_ID, connection_id="h-second")
    clock["wall_ms"] = 100_100
    svc.disconnect(HOST_PARTICIPANT_ID, connection_id="h-live")
    assert svc.snapshot()["host_offline_since_wall_ms"] == 100_100
    clock["wall_ms"] = 100_200
    svc.join(
        role="host",
        display_name="Host",
        client_id="host-return",
        connection_id="h-return",
        capabilities=["join", "monitor"],
    )
    assert svc.snapshot()["state"] == "recording"


def test_resumed_take_ignores_paused_interval_when_host_reconnects(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, _guest = _consent_room(ws, room)
    clock = {"wall_ms": 1_000}
    monkeypatch.setattr(
        "podcast_mcp.services.record.room_clock.now_ns",
        lambda _hub_key: clock["wall_ms"] * 1_000_000,
    )
    svc.join(
        role="host",
        display_name="Host",
        client_id="host-live",
        connection_id="h-live",
        capabilities=["join", "monitor"],
    )
    svc.submit(_cmd("Start"), now_wall_ms=1_000)
    svc.submit(_cmd("Pause"), now_wall_ms=2_000)

    clock["wall_ms"] = 100_000
    svc.submit(_cmd("Resume"), now_wall_ms=100_000)
    assert svc.snapshot()["host_last_beat_wall_ms"] == 100_000
    clock["wall_ms"] = 100_100
    svc.disconnect(HOST_PARTICIPANT_ID, connection_id="h-live")
    assert svc.snapshot()["host_offline_since_wall_ms"] == 100_100
    clock["wall_ms"] = 100_200
    svc.join(
        role="host",
        display_name="Host",
        client_id="host-return",
        connection_id="h-return",
        capabilities=["join", "monitor"],
    )
    assert svc.snapshot()["state"] == "recording"


def test_begin_record_session_refuses_open_take(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.services.record.service import begin_record_session

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, _guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=10)
    with pytest.raises(RecordStateError, match="A take is open"):
        begin_record_session(ws.project, "brand-new")
    assert svc.snapshot()["state"] == "recording"


def test_infer_host_offline_since_stale_bucket_fresh_conn_and_fallback() -> None:
    reset_record_runtime_for_tests()
    snap = empty_record_snapshot("sess")
    snap.state = "lobby"
    assert infer_host_offline_since("hub", snap, now_wall_ms=99_000) is None
    snap.state = "recording"
    assert infer_host_offline_since("hub", snap, now_wall_ms=12_000) == 2_000
    snap.host_last_beat_wall_ms = 3_000
    assert infer_host_offline_since("hub", snap, now_wall_ms=20_000) == 3_000
    snap.host_offline_since_wall_ms = 4_000
    assert infer_host_offline_since("hub", snap, now_wall_ms=20_000) == 4_000
    snap.host_offline_since_wall_ms = None
    with _CONN_LOCK:
        _HOST_CONNS["hub"] = {"h1": (0.0, 5_000), "h2": (0.0, 6_000)}
    assert infer_host_offline_since("hub", snap, now_wall_ms=6_000 + HOST_OFFLINE_PAUSE_MS) == 6_000
    assert infer_host_offline_since("hub", snap, now_wall_ms=6_500) is None
    reset_record_runtime_for_tests()


def test_persist_host_offline_since_skips_lobby_and_already_stamped(tmp_path: Path) -> None:
    from podcast_mcp.services.session_sync.log import SyncStore

    rec = SyncStore(tmp_path / "sync.db", table_prefix="record_")
    rec.put_snapshot(1, empty_record_snapshot("sess").model_dump())
    _persist_host_offline_since(rec, 1_000)
    assert rec.get_snapshot()["host_offline_since_wall_ms"] is None
    body = empty_record_snapshot("sess").model_dump()
    body["state"] = "recording"
    rec.put_snapshot(2, body)
    _persist_host_offline_since(rec, 2_000)
    assert rec.get_snapshot()["host_offline_since_wall_ms"] == 2_000
    _persist_host_offline_since(rec, 3_000)
    assert rec.get_snapshot()["host_offline_since_wall_ms"] == 2_000
    rec.close()


def test_assert_no_open_take_skips_missing_snapshot(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    ShareService(ws).create_record_token(role="guest", session_id="ghost", require_room=False)
    assert_no_open_take(ws.project)


def test_verify_lease_rejects_host(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, _guest = _consent_room(ws, room)
    assert svc.verify_lease(HOST_PARTICIPANT_ID, "lease", share_id=room["guest"]["id"]) is False


def test_failed_host_join_persists_last_conn_beat(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, _guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=10)

    def boom(*_args, **_kwargs):
        raise RecordStateError("join boom")

    monkeypatch.setattr(svc, "submit", boom)
    with pytest.raises(RecordStateError, match="join boom"):
        svc.join(
            role="host",
            display_name="Host",
            client_id="host-fail",
            connection_id="h-fail",
            capabilities=["join", "monitor"],
        )
    assert svc.snapshot()["host_offline_since_wall_ms"] is not None
    assert record_hub_key(ws.project) not in _HOST_CONNS


def test_guest_leave_skipped_while_connection_held(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    still = svc.submit(_cmd("Leave", pid=guest), connection_id="c1")
    person = next(p for p in still["participants"] if p["participant_id"] == guest)
    assert person["connected"] is True


def test_disconnect_after_restart_lands_past_persisted_seq_one(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    """Persisted disconnect:<id> seq 1 from a prior process must not swallow Leave after restart."""
    import asyncio
    import itertools

    from podcast_mcp.services.record import service as record_service
    from podcast_mcp.services.session_sync import get_hub

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, _guest = _consent_room(ws, room)
    svc.join(
        role="host",
        display_name="Host",
        client_id="host-before-restart",
        connection_id="h-before",
        capabilities=["join", "monitor"],
    )
    # Seed the exact persisted pre-restart row that an earlier process counter wrote.
    svc.submit(
        RecordCommand.parse(
            command_type="Leave",
            payload={},
            client_id=f"disconnect:{HOST_PARTICIPANT_ID}",
            role="host",
            participant_id=HOST_PARTICIPANT_ID,
            client_seq=1,
        )
    )
    svc.join(
        role="host",
        display_name="Host",
        client_id="host-rejoin-before-restart",
        connection_id="h-before-2",
        capabilities=["join", "monitor"],
    )
    svc.submit(_cmd("Start"), now_wall_ms=1_000)

    # Simulate a Studio restart: drop process-local runtime caches and reset the module counter.
    reset_record_runtime_for_tests()
    monkeypatch.setattr(record_service, "_SEQ", itertools.count(1))

    fresh = RecordSessionService(ws.project, session_id=room["session_id"])
    fresh.join(
        role="host",
        display_name="Host",
        client_id="host-after-restart",
        connection_id="h-after-1",
        capabilities=["join", "monitor"],
    )
    hub_key = record_hub_key(ws.project)
    loop = asyncio.new_event_loop()
    events = get_hub().subscribe(hub_key, loop)
    try:
        fresh.disconnect(HOST_PARTICIPANT_ID, connection_id="h-after-1")
        applied = loop.run_until_complete(asyncio.wait_for(events.get(), timeout=1.0))
    finally:
        get_hub().unsubscribe(hub_key, events)
        loop.close()

    snap = fresh.snapshot()
    host = next(p for p in snap["participants"] if p["participant_id"] == HOST_PARTICIPANT_ID)
    assert host["connected"] is False
    assert snap["host_offline_since_wall_ms"] is not None
    assert applied["type"] == "Applied"
    assert applied["command"] == {"type": "Leave", "participant_id": HOST_PARTICIPANT_ID}
    applied_host = next(
        p for p in applied["snapshot"]["participants"] if p["participant_id"] == HOST_PARTICIPANT_ID
    )
    assert applied_host["connected"] is False

    disconnect_rows = [
        row
        for row in fresh._store.commands_after(0)
        if row["client_id"] == f"disconnect:{HOST_PARTICIPANT_ID}"
    ]
    assert [row["client_seq"] for row in disconnect_rows] == [1, -1]
    assert disconnect_rows[1]["server_seq"] > disconnect_rows[0]["server_seq"]

    # A second restart and disconnect allocates the next negative sequence cleanly.
    reset_record_runtime_for_tests()
    monkeypatch.setattr(record_service, "_SEQ", itertools.count(1))
    restarted_again = RecordSessionService(ws.project, session_id=room["session_id"])
    restarted_again.join(
        role="host",
        display_name="Host",
        client_id="host-after-restart-2",
        connection_id="h-after-2",
        capabilities=["join", "monitor"],
    )
    restarted_again.disconnect(HOST_PARTICIPANT_ID, connection_id="h-after-2")
    host_again = next(
        p
        for p in restarted_again.snapshot()["participants"]
        if p["participant_id"] == HOST_PARTICIPANT_ID
    )
    assert host_again["connected"] is False
    disconnect_rows_after = [
        row
        for row in restarted_again._store.commands_after(0)
        if row["client_id"] == f"disconnect:{HOST_PARTICIPANT_ID}"
    ]
    assert [row["client_seq"] for row in disconnect_rows_after] == [1, -1, -2]


def test_guest_disconnect_after_restart_flips_connected(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import itertools

    from podcast_mcp.services.record import service as record_service

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    echo, _snap = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Ava",
        client_id="rec-guest",
        connection_id="g-before",
        capabilities=["join", "monitor"],
        client_seq=1,
    )
    guest_id = echo["participant_id"]
    lease = echo["lease"]
    svc.submit(
        RecordCommand.parse(
            command_type="Leave",
            payload={},
            client_id=f"disconnect:{guest_id}",
            role="guest",
            participant_id=guest_id,
            client_seq=1,
        ),
        capabilities=["join", "monitor"],
    )

    reset_record_runtime_for_tests()
    monkeypatch.setattr(record_service, "_SEQ", itertools.count(1))
    fresh = RecordSessionService(ws.project, session_id=room["session_id"])
    fresh.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Ava",
        client_id="rec-guest",
        connection_id="g-after",
        participant_id=guest_id,
        lease=lease,
        capabilities=["join", "monitor"],
        client_seq=1,
    )
    fresh.disconnect(guest_id, connection_id="g-after")
    guest = next(p for p in fresh.snapshot()["participants"] if p["participant_id"] == guest_id)
    assert guest["connected"] is False
    rows = [
        row
        for row in fresh._store.commands_after(0)
        if row["client_id"] == f"disconnect:{guest_id}"
    ]
    assert [row["client_seq"] for row in rows] == [1, -1]


def test_ws_host_disconnect_after_restart_notifies_connected_guest(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import itertools
    from urllib.parse import quote

    from podcast_mcp.services.record import service as record_service

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    echo, _snap = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Ava",
        client_id="rec-guest",
        connection_id="g-initial",
        capabilities=["join", "monitor"],
        client_seq=1,
    )
    guest_id = echo["participant_id"]
    lease = echo["lease"]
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
        participant_id=guest_id,
        seq=2,
        capabilities=["join", "monitor"],
    )
    svc.join(
        role="host",
        display_name="Host",
        client_id="host-initial",
        connection_id="h-initial",
        capabilities=["join", "monitor"],
    )
    svc.submit(
        RecordCommand.parse(
            command_type="Leave",
            payload={},
            client_id=f"disconnect:{HOST_PARTICIPANT_ID}",
            role="host",
            participant_id=HOST_PARTICIPANT_ID,
            client_seq=1,
        )
    )
    svc.join(
        role="host",
        display_name="Host",
        client_id="host-initial-2",
        connection_id="h-initial-2",
        capabilities=["join", "monitor"],
    )
    svc.submit(_cmd("Start"), now_wall_ms=1_000)

    # Simulate Studio restart and fresh FastAPI app.
    reset_record_runtime_for_tests()
    monkeypatch.setattr(record_service, "_SEQ", itertools.count(1))
    client = TestClient(create_app())
    host_url = (
        f"/api/host/ws?document_client_id=doc-test&path={quote(str(ws.path))}"
        "&client_id=host-restart&role=viewer&label=Host"
    )
    guest_url = f"/api/rec/{room['guest']['token']}/ws?client_id=guest-restart"

    with client.websocket_connect(guest_url) as guest_ws:
        guest_ws.send_json(
            {
                "type": "Record",
                "command_type": "Join",
                "payload": {
                    "display_name": "Ava",
                    "participant_id": guest_id,
                    "lease": lease,
                },
                "client_seq": 1,
            }
        )
        assert guest_ws.receive_json()["type"] == "Echo"

        with client.websocket_connect(host_url) as host_ws:
            for _ in range(40):
                msg = host_ws.receive_json()
                if msg.get("plane") == "record" and msg.get("snapshot") is not None:
                    break
            else:
                pytest.fail("host websocket never attached to record plane")
        # Closing host_ws triggers detach_record -> disconnect(p_host) after restart.
        leave_event = None
        for _ in range(40):
            msg = guest_ws.receive_json()
            if (
                msg.get("plane") == "record"
                and msg.get("type") == "Applied"
                and (msg.get("command") or {}).get("type") == "Leave"
                and (msg.get("command") or {}).get("participant_id") == HOST_PARTICIPANT_ID
            ):
                leave_event = msg
                break
        assert leave_event is not None
        host_row = next(
            p
            for p in leave_event["snapshot"]["participants"]
            if p["participant_id"] == HOST_PARTICIPANT_ID
        )
        assert host_row["connected"] is False


def test_explicit_client_retry_still_deduplicates_and_rejects_non_positive_seq(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import asyncio

    from podcast_mcp.services.session_sync import get_hub
    from podcast_mcp.util.coded_error import CodedValueError

    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)

    hub_key = record_hub_key(ws.project)
    loop = asyncio.new_event_loop()
    events = get_hub().subscribe(hub_key, loop)
    try:
        first_cmd = RecordCommand.parse(
            command_type="SetMuted",
            payload={"muted": True},
            client_id="rec-guest",
            role="guest",
            participant_id=guest,
            client_seq=7,
        )
        retry_cmd = RecordCommand.parse(
            command_type="SetMuted",
            payload={"muted": True},
            client_id="rec-guest",
            role="guest",
            participant_id=guest,
            client_seq=7,
        )
        first_snap = svc.submit(first_cmd, capabilities=["join", "monitor"])
        after_first = len(svc._store.commands_after(0))
        retry_snap = svc.submit(retry_cmd, capabilities=["join", "monitor"])
        after_retry = len(svc._store.commands_after(0))
        applied = loop.run_until_complete(asyncio.wait_for(events.get(), timeout=1.0))
        flushed = loop.create_future()
        loop.call_soon(flushed.set_result, None)
        loop.run_until_complete(flushed)
        assert events.empty()
    finally:
        get_hub().unsubscribe(hub_key, events)
        loop.close()

    assert applied["command"] == {"type": "SetMuted", "participant_id": guest}
    assert after_retry == after_first
    assert first_snap["participants"] == retry_snap["participants"]
    matching = [
        row
        for row in svc._store.commands_after(0)
        if row["client_id"] == "rec-guest" and row["client_seq"] == 7
    ]
    assert len(matching) == 1

    for bad_seq in (0, -1):
        with pytest.raises(CodedValueError, match="positive"):
            svc.submit(
                RecordCommand.parse(
                    command_type="SetMuted",
                    payload={"muted": False},
                    client_id="rec-guest",
                    role="guest",
                    participant_id=guest,
                    client_seq=bad_seq,
                ),
                capabilities=["join", "monitor"],
            )
