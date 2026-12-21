from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.mcp.tools.record import record_start_tool
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record import control as control_module
from podcast_mcp.services.record.commands import RecordCommand
from podcast_mcp.services.record.control import RecordControlService
from podcast_mcp.services.record.reducer import (
    START_SUPERSEDED_MSG,
    RecordStartWaitingError,
    RecordStateError,
    apply_record_command,
)
from podcast_mcp.services.record.service import (
    RecordSessionService,
    apply_record_ws_message,
    reset_record_runtime_for_tests,
)
from podcast_mcp.services.record.state import (
    PRE_ROLL_MS,
    PRE_ROLL_START_GRACE_MS,
    PreRollRound,
    RecordSnapshot,
    empty_record_snapshot,
    guest_upload_consented,
    start_blockers,
)
from podcast_mcp.util.coded_error import CodedValueError

DUE = 100 + PRE_ROLL_MS


def _cmd(ctype: str, *, role: str = "host", pid: str = "p_host", payload=None, seq: int = 1):
    return RecordCommand.parse(
        command_type=ctype,
        payload=payload or {},
        client_id=f"c-{pid}",
        role=role,  # type: ignore[arg-type]
        participant_id=pid,
        client_seq=seq,
    )


def _apply(snap: RecordSnapshot, ctype: str, *, now: int, **kw) -> RecordSnapshot:
    return apply_record_command(snap, _cmd(ctype, **kw), now_wall_ms=now)


def _join(snap: RecordSnapshot, pid: str, name: str, *, now: int = 1) -> RecordSnapshot:
    return _apply(snap, "Join", role="guest", pid=pid, payload={"display_name": name}, now=now)


def _accept(snap: RecordSnapshot, pid: str, *, now: int, accepted: bool = True) -> RecordSnapshot:
    return _apply(snap, "Consent", role="guest", pid=pid, payload={"accepted": accepted}, now=now)


def _room(*, accepted: tuple[str, ...] = ("p_ava",), pending: tuple[str, ...] = ("p_ben",)):
    snap = _apply(
        empty_record_snapshot("sess"),
        "Join",
        pid="p_host",
        payload={"display_name": "Host"},
        now=0,
    )
    for pid in accepted:
        snap = _accept(_join(snap, pid, pid.removeprefix("p_").title()), pid, now=2)
    for pid in pending:
        snap = _join(snap, pid, pid.removeprefix("p_").title())
    return snap


def _start(snap: RecordSnapshot, *, now: int, without: list[str] | None = None, expected=-1):
    payload: dict = {"expected_take_index": expected}
    if without is not None:
        payload["without"] = without
    return _apply(snap, "Start", now=now, payload=payload)


def test_a_skipped_guest_is_on_no_roster_and_may_not_upload() -> None:
    out = _start(_room(), now=10, without=["p_ben"])
    take = out.takes[0]
    assert out.state == "recording"
    assert take.consented_participant_ids == ["p_host", "p_ava"]
    assert "p_ben" not in take.consent_windows
    assert guest_upload_consented(out, "p_ben", take_index=0) is False


def test_naming_an_accepted_guest_in_without_does_not_drop_them_from_the_roster() -> None:
    out = _start(_room(), now=10, without=["p_ben", "p_ava"])
    assert out.takes[0].consented_participant_ids == ["p_host", "p_ava"]
    assert "p_ava" in out.takes[0].consent_windows


def test_a_skip_for_one_guest_does_not_cover_another_who_is_pending() -> None:
    snap = _join(_room(), "p_cy", "Cy")
    with pytest.raises(RecordStartWaitingError) as refused:
        _start(snap, now=10, without=["p_ben"])
    assert refused.value.code == "record_start_waiting"
    assert refused.value.blockers == [
        {"code": "consent_pending", "participant_id": "p_cy", "display_name": "Cy"}
    ]
    assert isinstance(refused.value, RecordStateError)


def test_ids_that_are_unknown_or_gone_are_ignored() -> None:
    out = _start(_room(), now=10, without=["p_ben", "p_nobody"])
    assert out.state == "recording"


def test_a_start_without_a_skip_still_names_who_is_pending() -> None:
    with pytest.raises(RecordStartWaitingError, match=r"^cannot start: Ben has not accepted"):
        _start(_room(), now=10)


def test_the_hard_stops_cannot_be_skipped() -> None:
    with pytest.raises(RecordStateError, match="nobody has joined"):
        _start(empty_record_snapshot("sess"), now=10, without=["p_ben"])
    muted_host = _accept(_room(accepted=(), pending=("p_ben",)), "p_host", now=3, accepted=False)
    with pytest.raises(RecordStateError, match="nobody has accepted"):
        _start(muted_host, now=10, without=["p_ben"])


def test_a_skip_must_name_its_take() -> None:
    with pytest.raises(CodedValueError, match="invalid record payload"):
        _cmd("Start", payload={"without": ["p_ben"]})


def test_a_stale_take_index_opens_no_second_take() -> None:
    first = _start(_room(), now=10, without=["p_ben"])
    stopped = _apply(first, "Stop", now=20)
    with pytest.raises(RecordStateError, match=START_SUPERSEDED_MSG):
        _start(stopped, now=30, without=["p_ben"], expected=-1)
    assert len(stopped.takes) == 1


def _counting(snap: RecordSnapshot, *, without: list[str] | None = None) -> RecordSnapshot:
    return _apply(snap, "PreRoll", now=100, payload={"without": without or []})


def test_a_countdown_does_not_start_while_someone_pending_is_not_skipped() -> None:
    with pytest.raises(RecordStartWaitingError, match="Ben"):
        _counting(_room())


def test_the_countdown_stores_who_is_counted_in() -> None:
    counted = _counting(_room(), without=["p_ben"])
    assert counted.pre_roll is not None
    assert counted.pre_roll.participant_ids == ["p_host", "p_ava"]


def test_a_skipped_guest_still_pending_when_the_countdown_ends_starts_the_take() -> None:
    counted = _counting(_room(), without=["p_ben"])
    out = _start(counted, now=DUE)
    assert out.state == "recording"
    assert out.takes[0].consented_participant_ids == ["p_host", "p_ava"]


def test_someone_who_opens_the_link_during_the_countdown_does_not_stop_it() -> None:
    counted = _counting(_room(), without=["p_ben"])
    with_cy = _join(counted, "p_cy", "Cy", now=100 + 1000)
    out = _start(with_cy, now=DUE)
    assert out.state == "recording"
    assert "p_cy" not in out.takes[0].consented_participant_ids


def test_a_counted_in_guest_who_reloads_stops_the_start_and_nothing_records() -> None:
    counted = _counting(_room(), without=["p_ben"])
    reloaded = _join(counted, "p_ava", "Ava", now=100 + 1000)
    assert reloaded.participants[1].consented is None
    with pytest.raises(RecordStartWaitingError) as refused:
        _start(reloaded, now=DUE)
    assert [row["participant_id"] for row in refused.value.blockers] == ["p_ava"]
    assert reloaded.takes == []


def test_a_skipped_guest_who_accepts_during_the_countdown_is_recorded() -> None:
    counted = _counting(_room(), without=["p_ben"])
    out = _start(_accept(counted, "p_ben", now=100 + 1000), now=DUE)
    assert out.takes[0].consented_participant_ids == ["p_host", "p_ava", "p_ben"]


def test_the_countdown_skip_lasts_5_s_past_the_end_and_no_longer() -> None:
    counted = _counting(_room(), without=["p_ben"])
    assert _start(counted, now=DUE + PRE_ROLL_START_GRACE_MS - 1000).state == "recording"
    with pytest.raises(RecordStartWaitingError, match="Ben"):
        _start(counted, now=DUE + PRE_ROLL_START_GRACE_MS + 1000)


def test_a_countdown_with_an_empty_stored_roster_is_strict() -> None:
    counted = _counting(_room(), without=["p_ben"])
    counted.pre_roll = PreRollRound(round=1, requested_wall_ms=100, participant_ids=[])
    with pytest.raises(RecordStartWaitingError, match="Ben"):
        _start(counted, now=DUE)


def test_an_earlier_countdown_does_not_relax_a_new_one() -> None:
    counted = _counting(_room(), without=["p_ben"])
    with pytest.raises(RecordStartWaitingError, match="Ben"):
        _apply(counted, "PreRoll", now=DUE, payload={"without": []})


def test_start_blockers_still_lists_every_pending_guest() -> None:
    counted = _counting(_room(), without=["p_ben"])
    assert [row["participant_id"] for row in start_blockers(counted)] == ["p_ben"]


def test_a_skipped_guest_who_accepts_mid_take_is_recorded_from_that_moment() -> None:
    out = _start(_room(), now=1000, without=["p_ben"])
    joined = _accept(out, "p_ben", now=6000)
    take = joined.takes[0]
    assert take.consented_participant_ids == ["p_host", "p_ava", "p_ben"]
    assert take.consent_windows["p_ben"][0].start_wall_ms == 6000
    assert guest_upload_consented(joined, "p_ben", take_index=0) is True


def test_a_skipped_guest_who_accepts_after_stop_may_not_upload_the_finished_take() -> None:
    out = _start(_room(), now=1000, without=["p_ben"])
    stopped = _apply(out, "Stop", now=2000)
    late = _accept(stopped, "p_ben", now=3000)
    assert guest_upload_consented(late, "p_ben", take_index=0) is False
    assert "p_ben" not in late.takes[0].consented_participant_ids


def _seed(minimal_project, sample_wav):
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def _live_room_with_ben(ws) -> tuple[RecordSessionService, str]:
    room = ShareService(ws).create_record_room()
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    svc.join(role="host", display_name="Host", client_id="record-join:host", connection_id="c0")
    ava, _ = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Ava",
        client_id="rec-ava",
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
        client_id="rec-ava",
        role="guest",
        participant_id=ava["participant_id"],
        seq=2,
        capabilities=["join", "monitor"],
        connection_id="c1",
    )
    ben, _ = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Ben",
        client_id="rec-ben",
        connection_id="c2",
        capabilities=["join", "monitor"],
        client_seq=1,
    )
    return svc, ben["participant_id"]


@pytest.fixture
def sleeps(monkeypatch) -> list[float]:
    calls: list[float] = []
    monkeypatch.setattr(control_module.time, "sleep", calls.append)
    return calls


def test_the_cli_refusal_names_the_id_and_the_flag_starts_without_them(
    minimal_project, sample_wav, tmp_workspace, sleeps
):
    reset_record_runtime_for_tests()
    _svc, ben = _live_room_with_ben(_seed(minimal_project, sample_wav))
    runner = CliRunner()
    args = ["record", "start", "--project", str(minimal_project)]
    refused = runner.invoke(cli_app, args)
    assert refused.exit_code == 1
    assert f"Ben ({ben}) has not accepted recording" in refused.output
    assert f"--without {ben}" in refused.output
    started = runner.invoke(cli_app, [*args, "--without", ben])
    assert started.exit_code == 0, started.output
    snap = json.loads(started.output)
    assert snap["state"] == "recording"
    assert ben not in snap["takes"][0]["consented_participant_ids"]


@pytest.mark.parametrize("quiet", [False, True])
def test_the_without_flag_reaches_the_reducer_with_and_without_quiet_please(
    minimal_project, sample_wav, tmp_workspace, sleeps, quiet
):
    reset_record_runtime_for_tests()
    ws = _seed(minimal_project, sample_wav)
    _svc, ben = _live_room_with_ben(ws)
    out = RecordControlService(ws).start(quiet_please=quiet, without=[ben])
    assert out["state"] == "recording"
    assert ben not in out["takes"][0]["consented_participant_ids"]
    assert bool(sleeps) is quiet


def test_the_skip_names_the_take_the_room_is_on(minimal_project, sample_wav, tmp_workspace, sleeps):
    reset_record_runtime_for_tests()
    ws = _seed(minimal_project, sample_wav)
    _svc, ben = _live_room_with_ben(ws)
    ctrl = RecordControlService(ws)
    ctrl.start(without=[ben])
    ctrl.stop()
    second = ctrl.start(without=[ben])
    assert second["take_index"] == 1


def test_the_mcp_refusal_words_the_ids_as_the_tool_argument(
    minimal_project, sample_wav, tmp_workspace, sleeps
):
    reset_record_runtime_for_tests()
    _svc, ben = _live_room_with_ben(_seed(minimal_project, sample_wav))
    path = str(minimal_project)
    with pytest.raises(RecordStartWaitingError) as refused:
        record_start_tool(path)
    assert f'without=["{ben}"]' in str(refused.value)
    started = json.loads(record_start_tool(path, without=[ben]))
    assert started["state"] == "recording"


def test_the_host_command_route_answers_a_refused_start_with_its_own_code(
    minimal_project, sample_wav, tmp_workspace
):
    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app

    reset_record_runtime_for_tests()
    ws = _seed(minimal_project, sample_wav)
    _svc, ben = _live_room_with_ben(ws)
    client = TestClient(create_app())

    def post(payload: dict):
        return client.post(
            "/api/record/command",
            json={"path": str(ws.path), "command_type": "Start", "payload": payload},
        )

    refused = post({"expected_take_index": -1})
    assert refused.status_code == 400
    assert refused.headers["X-Sharecut-Error-Code"] == "record_start_waiting"
    started = post({"expected_take_index": -1, "without": [ben]})
    assert started.status_code == 200, started.text
    assert started.json()["state"] == "recording"
