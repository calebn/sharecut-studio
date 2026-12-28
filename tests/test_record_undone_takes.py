"""A recording that landed and left the episode by Undo or an older version can be added again."""

from __future__ import annotations

import pytest

from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.record import list_record_sessions
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID
from test_record_landing import _isolate, _land_session, _seed, _session_clips
from test_record_late_landing import _edit, _send, room  # noqa: F401


@pytest.fixture(autouse=True)
def _dispatcher():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


@pytest.fixture
def ws(minimal_project, sample_wav, tmp_workspace) -> ProjectWorkspace:
    _isolate()
    return _seed(minimal_project, sample_wav)


def _rename(ws: ProjectWorkspace, name: str) -> None:
    ws.mutate(
        "before", "after", lambda p: setattr(p.meta, "name", name), operation="rename_project"
    )


def _statuses(ws: ProjectWorkspace, session_id: str) -> set[tuple[str, tuple[int, ...]]]:
    """How everybody who recorded stands."""
    [session] = [s for s in list_record_sessions(ws.project) if s["session_id"] == session_id]
    return {
        (person["recovery_status"], tuple(person["undone_takes"]))
        for person in session["participants"]
        if person["landed_takes"] or person["undone_takes"]
    }


def test_an_undone_recording_waits_until_the_host_adds_it_again(ws) -> None:
    opened, _ = _land_session(ws)
    session_id = opened["session_id"]
    landed = _session_clips(ws, session_id)
    assert landed
    assert _statuses(ws, session_id) == {("received", ())}

    HistoryService(ws).undo()
    _rename(ws, "Redo is gone")
    assert _statuses(ws, session_id) == {("undone", (0,))}

    service = RecordLandingService(ws, session_id=session_id)
    assert service.land()["clips"] == []
    assert _session_clips(ws, session_id) == []

    result = service.land_session()
    assert result["conflicts"] == []
    assert [row[1:] for row in _session_clips(ws, session_id)] == [row[1:] for row in landed]
    assert _statuses(ws, session_id) == {("received", ())}
    assert service.land_session()["clips"] == []


def test_going_back_says_how_many_recorded_takes_leave(ws) -> None:
    _rename(ws, "Before the session")
    before = ws.project.history.head_id()
    opened, _ = _land_session(ws)
    history = HistoryService(ws)
    assert history.preview(entry_id=before, snapshot_id=None).recordings_removed == 1
    now = ws.project.history.head_id()
    assert history.preview(entry_id=now, snapshot_id=None).recordings_removed == 0
    assert _statuses(ws, opened["session_id"]) == {("received", ())}


def test_a_deleted_clip_is_no_undone_recording(ws) -> None:
    opened, _ = _land_session(ws)
    session_id = opened["session_id"]

    def delete(project) -> None:
        project.clips = [c for c in project.clips if session_id not in (c.source_id or "")]

    ws.mutate("before", "after", delete, operation="delete_clips")
    assert _statuses(ws, session_id) == {("received", ())}
    assert RecordLandingService(ws, session_id=session_id).land_session()["clips"] == []


def _person(ws: ProjectWorkspace, session_id: str, person: str) -> tuple[str, list[int], list[int]]:
    [session] = [s for s in list_record_sessions(ws.project) if s["session_id"] == session_id]
    [row] = [p for p in session["participants"] if p["participant_id"] == person]
    return row["recovery_status"], row["missing_takes"], row["undone_takes"]


def _undo(ws: ProjectWorkspace) -> None:
    HistoryService(ws).undo()
    _rename(ws, "Redo is gone")


def test_partial_audio_that_was_replaced_is_no_undone_recording(room) -> None:  # noqa: F811
    ws, session_id, guest = room()
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    _send(ws, session_id, guest, segment=0, seconds=2.0, value=400)

    def trim(project) -> None:
        next(c for c in project.clips if guest in (c.source_id or "")).source_start = 0.1

    _edit(ws, trim)
    _send(ws, session_id, guest, segment=1, start_ms=0, seconds=3.0, value=900)
    service = RecordLandingService(ws, session_id=session_id)
    service.land_session(participant_id=guest, conflict_mode="replace")
    assert _person(ws, session_id, guest) == ("received", [], [])
    again = service.land_session(participant_id=guest)
    assert (again["clips"], again["conflicts"]) == ([], [])


def test_the_fuller_recording_alone_comes_back_when_both_were_undone(room) -> None:  # noqa: F811
    ws, session_id, guest = room()
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    before = len(ws.project.history.entries) - 1
    _send(ws, session_id, guest, segment=0, seconds=2.0, value=400)

    def trim(project) -> None:
        next(c for c in project.clips if guest in (c.source_id or "")).source_start = 0.1

    _edit(ws, trim)
    _send(ws, session_id, guest, segment=1, start_ms=0, seconds=3.0, value=900)
    service = RecordLandingService(ws, session_id=session_id)
    service.land_session(participant_id=guest, conflict_mode="replace")
    HistoryService(ws).goto(before)
    assert _person(ws, session_id, guest) == ("undone", [], [0])
    added = service.land_session(participant_id=guest)
    assert [clip["segment_index"] for clip in added["clips"]] == [1]
    assert _person(ws, session_id, guest) == ("received", [], [])


def test_a_segment_right_after_one_that_stays_is_offered(room) -> None:  # noqa: F811
    ws, session_id, guest = room()
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    _send(ws, session_id, guest, segment=0, seconds=1.5)
    _send(ws, session_id, guest, segment=1, start_ms=1_500, seconds=1.5)
    landed = _session_clips(ws, session_id)
    _undo(ws)
    assert _person(ws, session_id, guest) == ("undone", [], [0])
    RecordLandingService(ws, session_id=session_id).land_session(participant_id=guest)
    assert [row[1:] for row in _session_clips(ws, session_id)] == [row[1:] for row in landed]


def test_audio_that_never_arrived_is_still_owed_after_undo(room) -> None:  # noqa: F811
    ws, session_id, guest = room()
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    _send(ws, session_id, guest, segment=1, start_ms=1_600, seconds=1.4)
    assert _person(ws, session_id, guest) == ("incomplete", [0], [])
    _undo(ws)
    assert _person(ws, session_id, guest) == ("incomplete", [0], [0])
    assert _person(ws, session_id, HOST_PARTICIPANT_ID) == ("received", [], [])


def test_the_preview_counts_a_person_who_landed_later(room) -> None:  # noqa: F811
    ws, session_id, guest = room()
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    before = ws.project.history.head_id()
    _send(ws, session_id, guest)
    preview = HistoryService(ws).preview(entry_id=before, snapshot_id=None)
    assert preview.recordings_removed == 1


def test_a_waiting_insert_is_not_counted(room) -> None:  # noqa: F811
    ws, session_id, _guest = room(target={"kind": "insert", "at_sec": 1.0})
    _rename(ws, "Before the session")
    before = ws.project.history.head_id()
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    assert ws.project.editorial.session_suggestions
    preview = HistoryService(ws).preview(entry_id=before, snapshot_id=None)
    assert preview.recordings_removed == 0
