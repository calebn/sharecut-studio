"""The "Quiet please" pre-roll: reducer rules, snapshot overlay, rollback safety and the host surfaces."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp.tools.record import (
    record_pre_roll_tool,
    record_start_tool,
    record_state_tool,
    record_stop_tool,
)
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record import control as control_module
from podcast_mcp.services.record.commands import (
    HOST_ONLY,
    RecordAuthzError,
    RecordCommand,
    authorize_record_command,
    validate_record_payload,
)
from podcast_mcp.services.record.control import RecordControlService
from podcast_mcp.services.record.reducer import (
    PRE_ROLL_FIRST_TAKE_MSG,
    START_SUPERSEDED_MSG,
    RecordStateError,
    apply_record_command,
)
from podcast_mcp.services.record.service import (
    RecordSessionService,
    apply_record_ws_message,
    begin_record_session,
    reset_record_runtime_for_tests,
)
from podcast_mcp.services.record.state import (
    PRE_ROLL_MS,
    RecordSnapshot,
    empty_record_snapshot,
    pre_roll_left_ms,
)
from podcast_mcp.util.coded_error import CodedValueError


def _cmd(ctype: str, *, role: str = "host", pid: str = "p_host", payload=None, seq: int = 1):
    return RecordCommand.parse(
        command_type=ctype,
        payload=payload or {},
        client_id=f"c-{pid}",
        role=role,  # type: ignore[arg-type]
        participant_id=pid,
        client_seq=seq,
    )


def _apply(snap, ctype: str, *, now: int, **kw):
    return apply_record_command(snap, _cmd(ctype, **kw), now_wall_ms=now)


def _room() -> RecordSnapshot:
    snap = empty_record_snapshot("sess")
    snap = _apply(snap, "Join", role="host", pid="p_host", payload={"display_name": "Host"}, now=0)
    snap = _apply(
        snap, "Join", role="guest", pid="p_g", payload={"display_name": "Ava"}, now=1, seq=2
    )
    return _apply(
        snap, "Consent", role="guest", pid="p_g", payload={"accepted": True}, now=2, seq=3
    )


def test_pre_roll_announces_without_touching_the_take() -> None:
    snap = _room()
    out = _apply(snap, "PreRoll", now=100)
    assert out.pre_roll is not None
    assert out.pre_roll.model_dump() == {
        "round": 1,
        "requested_wall_ms": 100,
        "duration_ms": PRE_ROLL_MS,
        "participant_ids": ["p_host", "p_g"],
    }
    assert (out.state, out.takes, out.take_index) == ("lobby", [], -1)
    assert pre_roll_left_ms(out, now_wall_ms=100) == PRE_ROLL_MS
    assert pre_roll_left_ms(out, now_wall_ms=100 + PRE_ROLL_MS + 5000) == 0
    assert pre_roll_left_ms(out, now_wall_ms=0) == PRE_ROLL_MS


def test_pre_roll_left_is_zero_outside_the_lobby_and_after_start() -> None:
    out = _apply(_room(), "PreRoll", now=100)
    started = _apply(out, "Start", now=3100, payload={"expected_take_index": -1})
    assert started.pre_roll is None
    assert pre_roll_left_ms(started, now_wall_ms=3100) == 0
    assert pre_roll_left_ms(empty_record_snapshot("s"), now_wall_ms=5) == 0


def test_start_clock_is_the_apply_time_not_the_request_time() -> None:
    out = _apply(_room(), "PreRoll", now=100)
    started = _apply(out, "Start", now=3105, payload={"expected_take_index": -1})
    assert started.takes[0].session_start_wall_ms == 3105
    assert started.state == "recording"


def test_a_re_announce_while_counting_is_refused_and_after_expiry_it_bumps_the_round() -> None:
    out = _apply(_room(), "PreRoll", now=100)
    with pytest.raises(RecordStateError, match="already counting down"):
        _apply(out, "PreRoll", now=200)
    again = _apply(out, "PreRoll", now=100 + PRE_ROLL_MS)
    assert again.pre_roll is not None and again.pre_roll.round == 2


@pytest.mark.parametrize(
    ("build", "message"),
    [
        ("disabled", "off for this room"),
        ("blocked", "has not accepted recording"),
        ("nobody", "nobody has joined|nobody has accepted"),
        ("tone", "Room tone is still recording"),
        ("recording", PRE_ROLL_FIRST_TAKE_MSG),
        ("discarded_first_take", PRE_ROLL_FIRST_TAKE_MSG),
    ],
)
def test_pre_roll_refusals(build: str, message: str) -> None:
    snap = _room()
    if build == "disabled":
        snap = _apply(snap, "SetPreRoll", payload={"enabled": False}, now=5)
    elif build == "blocked":
        snap = _apply(
            snap, "Join", role="guest", pid="p_b", payload={"display_name": "Bo"}, now=5, seq=9
        )
    elif build == "nobody":
        snap = empty_record_snapshot("s")
    elif build == "tone":
        snap = _apply(snap, "RoomToneCountdown", now=5)
    elif build == "recording":
        snap = _apply(snap, "Start", now=5)
    elif build == "discarded_first_take":
        snap = _apply(_apply(snap, "Start", now=5), "Stop", now=9)
    with pytest.raises(RecordStateError, match=message):
        _apply(snap, "PreRoll", now=50)


def test_pre_roll_and_set_pre_roll_are_host_only() -> None:
    for name in ("PreRoll", "SetPreRoll"):
        assert name in HOST_ONLY
        with pytest.raises(RecordAuthzError):
            authorize_record_command(role="guest", capabilities=["join"], command_type=name)
        with pytest.raises(RecordAuthzError):
            authorize_record_command(role="producer", capabilities=[], command_type=name)
        authorize_record_command(role="host", capabilities=[], command_type=name)


def test_room_tone_is_refused_while_the_pre_roll_counts() -> None:
    out = _apply(_room(), "PreRoll", now=100)
    with pytest.raises(RecordStateError, match="Quiet please is counting down"):
        _apply(out, "RoomToneCountdown", now=200)
    assert _apply(out, "RoomToneCountdown", now=100 + PRE_ROLL_MS).room_tone is not None


def test_start_compare_and_set() -> None:
    snap = _room()
    assert _apply(snap, "Start", now=5, payload={"expected_take_index": -1}).state == "recording"
    assert _apply(snap, "Start", now=5).state == "recording"
    with pytest.raises(RecordStateError, match=START_SUPERSEDED_MSG):
        _apply(snap, "Start", now=5, payload={"expected_take_index": 0})
    taking = _apply(snap, "Start", now=5, payload={"expected_take_index": -1})
    stopped = _apply(taking, "Stop", now=9)
    # a stale timer from before take 0 cannot open take 1
    with pytest.raises(RecordStateError, match=START_SUPERSEDED_MSG):
        _apply(stopped, "Start", now=20, payload={"expected_take_index": -1})
    assert _apply(stopped, "Start", now=20, payload={"expected_take_index": 0}).take_index == 1


def test_start_payload_validation() -> None:
    assert validate_record_payload("Start", {}) == {"expected_take_index": None, "without": []}
    assert validate_record_payload("Start", {"expected_take_index": 2})["expected_take_index"] == 2
    for bad in (-2, "1", 1.5, True):
        with pytest.raises(CodedValueError):
            validate_record_payload("Start", {"expected_take_index": bad})
    assert validate_record_payload("PreRoll", {"x": 1}) == {"without": []}
    assert validate_record_payload("PreRoll", {"without": ["p_2"]}) == {"without": ["p_2"]}
    for bad_ids in (["p_2"] * 17, [""], "p_2", [1]):
        with pytest.raises(CodedValueError):
            validate_record_payload("PreRoll", {"without": bad_ids})
    with pytest.raises(CodedValueError):
        validate_record_payload("Start", {"without": ["p_2"]})
    skipped = validate_record_payload("Start", {"without": ["p_2"], "expected_take_index": -1})
    assert skipped["without"] == ["p_2"]
    with pytest.raises(CodedValueError):
        validate_record_payload("SetPreRoll", {"enabled": "yes"})


def test_set_pre_roll_toggles_and_leaves_an_open_round_alone() -> None:
    out = _apply(_room(), "PreRoll", now=100)
    off = _apply(out, "SetPreRoll", payload={"enabled": False}, now=200)
    assert off.pre_roll_enabled is False
    assert off.pre_roll == out.pre_roll
    assert _apply(off, "SetPreRoll", payload={"enabled": True}, now=300).pre_roll_enabled is True


def test_rollback_old_build_ignores_the_new_fields_and_old_snapshots_default() -> None:
    from pydantic import BaseModel, ConfigDict

    class OldSnapshot(BaseModel):
        model_config = ConfigDict(extra="ignore")
        session_id: str
        state: str = "lobby"
        take_index: int = -1

    dumped = _apply(_room(), "PreRoll", now=100).model_dump()
    assert dumped["pre_roll"] and dumped["pre_roll_enabled"] is True
    assert OldSnapshot.model_validate(dumped).session_id == "sess"
    legacy = {k: v for k, v in dumped.items() if k not in ("pre_roll", "pre_roll_enabled")}
    loaded = RecordSnapshot.model_validate(legacy)
    assert loaded.pre_roll is None and loaded.pre_roll_enabled is True


def _seed(minimal_project, sample_wav):
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def _live_room(ws, *, consent: bool = True):
    room = ShareService(ws).create_record_room()
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    svc.join(role="host", display_name="Host", client_id="record-join:host", connection_id="c0")
    echo, _snap = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Ava",
        client_id="rec-guest",
        connection_id="c1",
        capabilities=["join", "monitor"],
        client_seq=1,
    )
    if consent:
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
    return room, svc


@pytest.fixture
def sleeps(monkeypatch) -> list[float]:
    calls: list[float] = []
    monkeypatch.setattr(control_module.time, "sleep", calls.append)
    return calls


def test_service_snapshot_carries_the_left_ms_and_guests_keep_pre_roll(
    minimal_project, sample_wav, tmp_workspace
):
    reset_record_runtime_for_tests()
    ws = _seed(minimal_project, sample_wav)
    _room_info, svc = _live_room(ws)
    assert svc.snapshot()["pre_roll_left_ms"] == 0
    snap = RecordControlService(ws).submit_host("PreRoll")
    assert 0 < snap["pre_roll_left_ms"] <= PRE_ROLL_MS
    assert snap["pre_roll"]["round"] == 1
    from podcast_mcp.services.record.event_filter import _strip_host_snapshot_keys

    fanned = _strip_host_snapshot_keys({"snapshot": snap})
    assert fanned["snapshot"]["pre_roll"]["round"] == 1
    assert "target" not in fanned["snapshot"]


def test_begin_record_session_inherits_the_setting(minimal_project, sample_wav, tmp_workspace):
    reset_record_runtime_for_tests()
    ws = _seed(minimal_project, sample_wav)
    _live_room(ws)
    ctrl = RecordControlService(ws)
    assert ctrl.snapshot()["pre_roll_enabled"] is True
    ctrl.set_pre_roll(False)
    begin_record_session(ws.project, "next-room")
    store_snap = RecordSessionService(ws.project, session_id="next-room").snapshot()
    assert store_snap["pre_roll_enabled"] is False
    assert store_snap["pre_roll"] is None
    RecordControlService(ws).set_pre_roll(True)
    begin_record_session(ws.project, "third-room")
    assert (
        RecordSessionService(ws.project, session_id="third-room").snapshot()["pre_roll_enabled"]
        is True
    )


def test_begin_record_session_defaults_to_on_for_an_empty_store(
    minimal_project, sample_wav, tmp_workspace
):
    reset_record_runtime_for_tests()
    ws = _seed(minimal_project, sample_wav)
    begin_record_session(ws.project, "first-room")
    assert (
        RecordSessionService(ws.project, session_id="first-room").snapshot()["pre_roll_enabled"]
        is True
    )


def test_control_start_is_immediate_by_default(minimal_project, sample_wav, tmp_workspace, sleeps):
    reset_record_runtime_for_tests()
    ws = _seed(minimal_project, sample_wav)
    _live_room(ws)
    assert RecordControlService(ws).start()["state"] == "recording"
    assert sleeps == []


def test_control_quiet_please_waits_on_the_first_take_only(
    minimal_project, sample_wav, tmp_workspace, sleeps
):
    reset_record_runtime_for_tests()
    ws = _seed(minimal_project, sample_wav)
    _live_room(ws)
    ctrl = RecordControlService(ws)
    out = ctrl.start(quiet_please=True)
    assert out["state"] == "recording" and out["pre_roll"] is None
    assert len(sleeps) == 1 and 0 < sleeps[0] <= PRE_ROLL_MS / 1000
    ctrl.stop()
    assert ctrl.start(quiet_please=True)["take_index"] == 1
    assert len(sleeps) == 1


def test_control_quiet_please_is_immediate_when_the_setting_is_off(
    minimal_project, sample_wav, tmp_workspace, sleeps
):
    reset_record_runtime_for_tests()
    ws = _seed(minimal_project, sample_wav)
    _live_room(ws)
    ctrl = RecordControlService(ws)
    ctrl.set_pre_roll(False)
    assert ctrl.start(quiet_please=True)["state"] == "recording"
    assert sleeps == []


def test_control_quiet_please_surfaces_a_blocker_before_sleeping(
    minimal_project, sample_wav, tmp_workspace, sleeps
):
    reset_record_runtime_for_tests()
    ws = _seed(minimal_project, sample_wav)
    _live_room(ws, consent=False)
    with pytest.raises(RecordStateError, match="has not accepted recording"):
        RecordControlService(ws).start(quiet_please=True)
    assert sleeps == []


def test_cli_start_and_pre_roll_flags(minimal_project, sample_wav, tmp_workspace, sleeps):
    reset_record_runtime_for_tests()
    ws = _seed(minimal_project, sample_wav)
    _live_room(ws)
    runner = CliRunner()
    args = ["--project", str(minimal_project)]
    off = runner.invoke(cli_app, ["record", "pre-roll", *args, "--off"])
    assert off.exit_code == 0, off.output
    assert json.loads(off.output)["pre_roll_enabled"] is False
    on = runner.invoke(cli_app, ["record", "pre-roll", *args, "--on"])
    assert json.loads(on.output)["pre_roll_enabled"] is True
    quiet = runner.invoke(cli_app, ["record", "start", *args, "--quiet-please"])
    assert quiet.exit_code == 0, quiet.output
    assert json.loads(quiet.output)["state"] == "recording"
    assert len(sleeps) == 1
    runner.invoke(cli_app, ["record", "stop", *args])
    plain = runner.invoke(cli_app, ["record", "start", *args])
    assert plain.exit_code == 0 and len(sleeps) == 1


def test_mcp_tools_mirror_the_cli(minimal_project, sample_wav, tmp_workspace, sleeps):
    reset_record_runtime_for_tests()
    ws = _seed(minimal_project, sample_wav)
    _live_room(ws)
    path = str(minimal_project)
    assert json.loads(record_pre_roll_tool(path, False))["pre_roll_enabled"] is False
    assert json.loads(record_state_tool(path))["pre_roll_enabled"] is False
    assert json.loads(record_pre_roll_tool(path, True))["pre_roll_enabled"] is True
    started = json.loads(record_start_tool(path, quiet_please=True))
    assert started["state"] == "recording" and len(sleeps) == 1
    record_stop_tool(path)
    assert json.loads(record_start_tool(path))["take_index"] == 1
    assert len(sleeps) == 1


def test_pre_roll_tool_is_registered() -> None:
    from mcp.server import MCPServer

    from podcast_mcp.mcp.tools import record as record_tools

    mcp = MCPServer("t")
    record_tools.register(mcp)
    assert "record_pre_roll_tool" in {t.name for t in mcp._tool_manager.list_tools()}


def test_http_command_route_runs_pre_roll_then_a_cas_start(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    reset_record_runtime_for_tests()
    ws = _seed(minimal_project, sample_wav)
    _live_room(ws)
    client = TestClient(create_app())

    def post(command_type: str, payload: dict | None = None):
        return client.post(
            "/api/record/command",
            json={"path": str(ws.path), "command_type": command_type, "payload": payload or {}},
        )

    announced = post("PreRoll")
    assert announced.status_code == 200, announced.text
    assert announced.json()["pre_roll"]["round"] == 1
    assert post("PreRoll").status_code == 400
    assert post("SetPreRoll", {"enabled": False}).json()["pre_roll_enabled"] is False
    stale = post("Start", {"expected_take_index": 3})
    assert stale.status_code == 400 and START_SUPERSEDED_MSG in stale.text
    started = post("Start", {"expected_take_index": -1})
    assert started.status_code == 200, started.text
    assert started.json()["state"] == "recording" and started.json()["pre_roll"] is None
    duplicate = post("Start", {"expected_take_index": -1})
    assert duplicate.status_code == 400


def test_control_quiet_please_joins_a_countdown_another_surface_opened(
    minimal_project, sample_wav, tmp_workspace, sleeps
):
    reset_record_runtime_for_tests()
    ws = _seed(minimal_project, sample_wav)
    _live_room(ws)
    ctrl = RecordControlService(ws)
    ctrl.submit_host("PreRoll")  # a GUI host's countdown
    out = ctrl.start(quiet_please=True)
    assert out["state"] == "recording" and out["take_index"] == 0
    assert len(sleeps) == 1 and 0 < sleeps[0] <= PRE_ROLL_MS / 1000


def test_control_quiet_please_start_that_lost_the_race_is_not_an_error(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    reset_record_runtime_for_tests()
    ws = _seed(minimal_project, sample_wav)
    _live_room(ws)
    ctrl = RecordControlService(ws)
    # the GUI host taps "Start now" while this process sleeps
    monkeypatch.setattr(
        control_module.time,
        "sleep",
        lambda _s: ctrl.submit_host("Start", {"expected_take_index": -1}),
    )
    out = ctrl.start(quiet_please=True)
    assert out["state"] == "recording" and out["take_index"] == 0
    assert RecordControlService(ws).snapshot()["takes"][0]["take_index"] == 0
    assert len(RecordControlService(ws).snapshot()["takes"]) == 1
