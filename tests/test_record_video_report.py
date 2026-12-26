"""VideoReport: a guest tells the room how much camera video of a take is still on their device (#6041)."""

from __future__ import annotations

import pytest

from podcast_mcp.services.record import RecordStateError
from podcast_mcp.services.record.commands import RecordAuthzError
from podcast_mcp.services.record.service import _store_for, apply_record_ws_message
from podcast_mcp.services.record.state import RecordSnapshot
from podcast_mcp.util.coded_error import CodedValueError
from test_record_returning_people import CAPS
from test_record_segment_report import _room
from test_record_staging import _cmd

VIDEO_CAPS = [*CAPS, "video"]


def _send(svc, pid, payload, *, caps=VIDEO_CAPS, seq=10):
    return apply_record_ws_message(
        svc,
        {"type": "Record", "command_type": "VideoReport", "payload": payload, "client_seq": seq},
        client_id=f"rec-{pid}",
        role="guest",
        participant_id=pid,
        seq=seq,
        capabilities=caps,
    )


def _left(svc, take=0) -> dict:
    return svc.snapshot()["takes"][take]["video_left"]


@pytest.fixture
def room(minimal_project, sample_wav, tmp_workspace):
    return _room(minimal_project, sample_wav, stop=True)


def test_a_guest_reports_for_itself_and_the_last_word_counts(room):
    _ws, svc, ava, bea = room
    _send(svc, ava, {"take_index": 0, "left_bytes": None, "participant_id": bea})
    assert _left(svc) == {ava: None}
    _send(svc, bea, {"take_index": 0, "left_bytes": 300}, seq=11)
    _send(svc, ava, {"take_index": 0, "left_bytes": 0}, seq=12)
    assert _left(svc) == {ava: 0, bea: 300}


def test_a_report_stays_on_its_own_take(room):
    _ws, svc, ava, _bea = room
    svc.submit(_cmd("Start"), now_wall_ms=5_000)
    _send(svc, ava, {"take_index": 1, "left_bytes": 5})
    assert (_left(svc, 0), _left(svc, 1)) == ({}, {ava: 5})


def test_what_is_left_stays_when_the_guest_leaves(room):
    _ws, svc, ava, _bea = room
    _send(svc, ava, {"take_index": 0, "left_bytes": 300})
    svc.submit(_cmd("Leave", role="guest", pid=ava), now_wall_ms=5_000)
    assert _left(svc) == {ava: 300}


@pytest.mark.parametrize("missing", ["join", "video"])
def test_a_link_without_join_or_video_is_refused(room, missing):
    _ws, svc, ava, _bea = room
    caps = [cap for cap in VIDEO_CAPS if cap != missing]
    with pytest.raises(RecordAuthzError, match=f"{missing} capability required"):
        _send(svc, ava, {"take_index": 0, "left_bytes": 1}, caps=caps)
    assert _left(svc) == {}


@pytest.mark.parametrize(
    "payload",
    [
        {"take_index": 0},
        *({"take_index": 0, "left_bytes": left} for left in (-1, True, "1", 1.5, 2**50 + 1)),
        *({"take_index": take, "left_bytes": 1} for take in (-1, True, "0", None)),
    ],
)
def test_a_bad_report_is_refused(room, payload):
    _ws, svc, ava, _bea = room
    with pytest.raises(CodedValueError):
        _send(svc, ava, payload)


def test_an_unknown_take_and_a_removed_guest_are_refused(room):
    _ws, svc, ava, _bea = room
    with pytest.raises(RecordStateError, match="unknown take"):
        _send(svc, ava, {"take_index": 1, "left_bytes": 1})
    svc.submit(_cmd("RemoveParticipant", payload={"participant_id": ava}), now_wall_ms=5_000)
    with pytest.raises(RecordStateError):
        _send(svc, ava, {"take_index": 0, "left_bytes": 1})


def test_a_take_stored_before_the_reports_has_none(room):
    ws, svc, ava, _bea = room
    _send(svc, ava, {"take_index": 0, "left_bytes": None})
    stored = _store_for(ws.project).get_snapshot()
    assert RecordSnapshot.model_validate(stored).takes[0].video_left == {ava: None}
    stored["takes"][0].pop("video_left")
    assert RecordSnapshot.model_validate(stored).takes[0].video_left == {}
