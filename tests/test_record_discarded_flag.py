"""``takes[].discarded`` is derived from the upload tombstones and never stored (#4660, N2)."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp.tools.record import record_state_tool
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.record import RecordControlService, RecordSessionService, unsaved_takes
from podcast_mcp.services.record.service import _store_for
from podcast_mcp.services.record.upload import RecordUploadService
from test_record_returning_people import _room
from test_record_staging import _cmd, _seed


def _flags(ws) -> list[bool]:
    return [t["discarded"] for t in RecordControlService(ws).snapshot()["takes"]]


def _stored_take(ws) -> dict:
    return _store_for(ws.project).get_snapshot()["takes"][0]


def test_flag_is_false_then_true_after_discard_in_a_stopped_room(
    minimal_project, sample_wav, tmp_workspace
):
    ws = _seed(minimal_project, sample_wav)
    _room(ws, ["Ava"])
    snap = RecordControlService(ws).snapshot()
    assert snap["state"] == "stopped"
    assert _flags(ws) == [False]
    RecordControlService(ws).discard_take(0)
    assert _flags(ws) == [True]
    assert RecordControlService(ws).snapshot()["unlanded_takes"] == 0


def test_flag_is_written_on_every_take_while_recording(minimal_project, sample_wav, tmp_workspace):
    ws = _seed(minimal_project, sample_wav)
    room, _pids = _room(ws, ["Ava"])
    RecordControlService(ws).discard_take(0)
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    svc.submit(_cmd("Start"), now_wall_ms=10_000)
    snap = svc.snapshot()
    assert snap["state"] == "recording"
    assert [(t["take_index"], t["discarded"]) for t in snap["takes"]] == [(0, True), (1, False)]


def test_no_takes_means_no_overlay_and_no_tombstone_read(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed(minimal_project, sample_wav)
    from podcast_mcp.services.collaboration.share import ShareService

    room = ShareService(ws).create_record_room()
    calls = []
    real = RecordUploadService.tombstoned_takes
    monkeypatch.setattr(
        RecordUploadService,
        "tombstoned_takes",
        lambda self, sid: calls.append(sid) or real(self, sid),
    )
    snap = RecordSessionService(ws.project, session_id=room["session_id"]).snapshot()
    assert snap["takes"] == [] and calls == []


def test_a_tombstone_made_before_this_change_is_reported(
    minimal_project, sample_wav, tmp_workspace
):
    ws = _seed(minimal_project, sample_wav)
    room, _ = _room(ws, ["Ava"])
    assert "discarded" not in _stored_take(ws)
    RecordUploadService(ws.project).tombstone_take(room["session_id"], 0)
    assert _flags(ws) == [True]


def test_the_stored_snapshot_never_gains_the_key(minimal_project, sample_wav, tmp_workspace):
    ws = _seed(minimal_project, sample_wav)
    room, _ = _room(ws, ["Ava"])
    RecordControlService(ws).discard_take(0)
    assert _flags(ws) == [True]
    # A reducer write-back (a host command) re-dumps the model into the store.
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    svc.submit(_cmd("Start"), now_wall_ms=10_000)
    svc.submit(_cmd("Stop"), now_wall_ms=11_000)
    for take in _store_for(ws.project).get_snapshot()["takes"]:
        assert "discarded" not in take
    assert [t["discarded"] for t in svc.snapshot()["takes"]] == [True, False]


def test_state_route_cli_and_mcp_carry_the_flag(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    monkeypatch.delenv("PODCAST_SESSION_AUTHZ", raising=False)
    ws = _seed(minimal_project, sample_wav)
    _room(ws, ["Ava"])
    client = TestClient(create_app())
    state = client.get("/api/record/state", params={"path": str(ws.path)}).json()
    assert [t["discarded"] for t in state["takes"]] == [False]
    RecordControlService(ws).discard_take(0)
    state = client.get("/api/record/state", params={"path": str(ws.path)}).json()
    assert [t["discarded"] for t in state["takes"]] == [True]
    assert state["unlanded_takes"] == 0 and state["unlanded_saving"] == 0
    mcp = json.loads(record_state_tool(str(minimal_project)))
    assert [t["discarded"] for t in mcp["takes"]] == [True]


def test_discard_publishes_a_snapshot_frame_with_the_flag(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed(minimal_project, sample_wav)
    _room(ws, ["Ava"])
    frames: list[dict] = []
    from podcast_mcp.services.record import service as service_mod

    hub = service_mod.get_hub()
    real = hub.publish
    monkeypatch.setattr(hub, "publish", lambda key, event: frames.append(event) or real(key, event))
    RecordControlService(ws).discard_take(0)
    snaps = [f["snapshot"] for f in frames if f.get("type") == "Snapshot"]
    assert snaps and snaps[-1]["takes"][0]["discarded"] is True


def test_discarding_does_not_change_the_unsaved_counts(minimal_project, sample_wav, tmp_workspace):
    ws = _seed(minimal_project, sample_wav)
    _room(ws, ["Ava"])
    before = unsaved_takes(ws.project)
    assert before.takes == 1
    RecordControlService(ws).discard_take(0)
    after = unsaved_takes(ws.project)
    assert (after.takes, after.saving, after.stalled) == (0, 0, 0)


def test_undoing_a_discard_keeps_the_take_discarded(minimal_project, sample_wav, tmp_workspace):
    """E1: undo restores clips and sources, never the tombstone (sqlite, outside history).

    The server keeps skipping the take in landing and the unsaved counts, so the flag
    says the same: End room must not wait for rows the server no longer reports.
    """
    ws = _seed(minimal_project, sample_wav)
    _room(ws, ["Ava"], land=True)
    assert _flags(ws) == [False]
    RecordControlService(ws).discard_take(0)
    with write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ws).undo()
    ws.reload()
    assert ws.project.clips  # the audio is back on the timeline
    assert _flags(ws) == [True]
    after = unsaved_takes(ws.project)
    assert (after.takes, after.saving, after.stalled) == (0, 0, 0)
