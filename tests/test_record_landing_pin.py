"""Landing paths that fail or refuse quietly, pinned before landing.py was split."""

from __future__ import annotations

import logging

import pytest

from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record import landing_commit, landing_copy
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.landing_errors import RecordTakeOpenError
from podcast_mcp.services.record.upload import RecordUploadService
from podcast_mcp.util.coded_error import CodedValueError
from test_record_landing import _ack, _cmd, _consent_room, _isolate, _seed


def _room(minimal_project, sample_wav, *, stop: bool = True):
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    if stop:
        svc.submit(_cmd("Stop"), now_wall_ms=1_000)
        _ack(
            RecordUploadService(ws.project),
            session_id=room["session_id"],
            take=0,
            pid=guest,
            segment=0,
            join_offset_ms=0,
        )
    return ws, room["session_id"], guest


def _boom(*_args, **_kwargs):
    raise OSError("store unreadable")


def test_land_refuses_an_unknown_conflict_mode(minimal_project, sample_wav, tmp_workspace):
    ws, _sid, _guest = _room(minimal_project, sample_wav)
    with pytest.raises(CodedValueError, match="invalid conflict_mode 'merge'") as raised:
        RecordLandingService(ws).land(conflict_mode="merge")
    assert raised.value.code == "invalid_record_request"


def test_land_session_refuses_an_unknown_session_and_an_open_take(
    minimal_project, sample_wav, tmp_workspace
):
    ws, sid, _guest = _room(minimal_project, sample_wav, stop=False)
    with pytest.raises(RecordTakeOpenError):
        RecordLandingService(ws, session_id=sid).land_session()
    with pytest.raises(FileNotFoundError, match="record session not found"):
        RecordLandingService(ws, session_id="a" * len(sid)).land_session()


def test_land_succeeds_when_the_rollback_store_cannot_be_read(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, caplog
):
    ws, _sid, _guest = _room(minimal_project, sample_wav)
    monkeypatch.setattr(RecordUploadService, "land_rollbacks", _boom)
    with caplog.at_level(logging.ERROR, logger="podcast_mcp.services.record.landing"):
        result = RecordLandingService(ws).land(align=lambda _p: None)
    assert len(result["clips"]) == 1
    assert result["deferred_rollbacks_pending"] is None
    messages = {(r.name, r.getMessage().split(" session=")[0]) for r in caplog.records}
    assert {
        ("podcast_mcp.services.record.landing", "record land could not read deferred rollbacks"),
        ("podcast_mcp.services.record.landing", "record land could not count deferred rollbacks"),
    } <= messages


@pytest.mark.parametrize(
    ("verdict", "land_failed"), [("duplicate", False), ("partial_already_placed", True)]
)
def test_a_keeper_placed_by_someone_else_during_the_copy_is_settled_not_clipped(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, verdict, land_failed
):
    ws, sid, _guest = _room(minimal_project, sample_wav)
    real = landing_copy.detect_partial_conflict

    def under_lock_only(*args, **kwargs):
        return verdict if "existing_clip_ids" in kwargs else real(*args, **kwargs)

    for module in (landing_copy, landing_commit):
        monkeypatch.setattr(module, "detect_partial_conflict", under_lock_only)
    result = RecordLandingService(ws).land(align=lambda _p: None)
    assert result["clips"] == []
    [row] = RecordUploadService(ws.project).status(session_id=sid)["segments"]
    assert (row["landed"], row["land_failed"]) == (not land_failed, land_failed)
