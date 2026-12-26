"""A later session's room tone waits for the host instead of replacing a kept bed (#1216)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.edits.record_placement import place_room_tone
from podcast_mcp.engines.track_ids import slug_track_id
from podcast_mcp.models import RoomToneOrigin, load_project, save_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.document_sync.host_submit import (
    host_command_result,
    submit_host_document_command,
)
from podcast_mcp.services.record import ROOM_TONE_HELD_REASON, ROOM_TONE_KEPT_REASON
from podcast_mcp.services.record import landing_copy as landing_module
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.landing_room_tone import (
    bed_replace_ask,
    room_tone_bed_owner,
    room_tone_bed_rel,
    room_tone_raw_rel,
)
from podcast_mcp.services.record.landing_sources import pending_rows
from podcast_mcp.services.record.service import RecordSessionService
from podcast_mcp.services.record.sessions_room_tone import room_tone_summary
from podcast_mcp.services.record.upload import (
    ROOM_TONE_SEGMENT_INDEX,
    ROOM_TONE_TAKE_INDEX,
    RecordUploadService,
    RecordUploadStore,
)
from test_record_upload import (
    INSERT_TARGET,
    _answer,
    _HostRoom,
    _land_does_not_complete,
)

HOST = "p_host"
MIC_A = "a1b2c3d4e5f60718"
MIC_B = "0f1e2d3c4b5a6978"
HOST_TRACK = slug_track_id(HOST)


class _NextRoom(_HostRoom):
    def __init__(self, previous: _HostRoom, target: dict[str, Any] | None = None) -> None:
        self.ws = previous.ws
        self.path = previous.path
        self.client = previous.client
        room = ShareService(self.ws).create_record_room(target=target)
        self.svc = RecordSessionService(self.ws.project, session_id=room["session_id"])
        self.svc.join(role="host", display_name="Host", client_id="host", connection_id="h2")


def _command(room: _HostRoom, command: str, **payload: Any) -> dict[str, Any]:
    reply = submit_host_document_command(Path(room.path), command, payload)
    room.ws.reload()
    return dict(host_command_result(reply))


def _keep(room: _HostRoom) -> dict[str, Any]:
    return _command(room, "KeepRoomToneBed", session_id=_sid(room), participant_id=HOST)


def _replace(room: _HostRoom) -> dict[str, Any]:
    return _command(room, "ReplaceRoomToneBed", session_id=_sid(room), participant_id=HOST)


def _sid(room: _HostRoom) -> str:
    return room.svc.session_id


def _bed_path(room: _HostRoom) -> str | None:
    track = load_project(Path(room.path)).track_by_id(HOST_TRACK)
    return track.room_tone.path if track is not None and track.room_tone is not None else None


def _row(room: _HostRoom) -> dict[str, Any]:
    [row] = RecordUploadService(room.ws.project).room_tone_status(session_id=_sid(room))
    return row


def _landed_rel(room: _HostRoom) -> str:
    return room_tone_bed_rel(_sid(room), HOST, _row(room)["file_sha256"])


def _two_sessions(minimal_project, sample_wav) -> tuple[_HostRoom, _HostRoom]:
    first = _HostRoom(minimal_project, sample_wav, None)
    assert _answer(first.upload("room_tone", 64)) == (True, True, False)
    second = _NextRoom(first)
    return first, second


def _manual_bed(room: _HostRoom, rel: str = "raw/manual-bed.wav") -> None:
    project = load_project(Path(room.path))
    place_room_tone(
        project,
        track_id=HOST_TRACK,
        label="Host",
        rel=rel,
        duration_s=1.0,
        sample_rate=48000,
        channels=1,
    )
    save_project(project, Path(room.path))
    room.ws.reload()


def test_a_held_bed_is_answered_as_held_and_not_as_failed(
    minimal_project, sample_wav, tmp_workspace
):
    first, second = _two_sessions(minimal_project, sample_wav)

    reply = second.upload("room_tone", 96)

    assert _answer(reply) == (True, False, False)
    assert reply["land_conflict_reason"] == ROOM_TONE_HELD_REASON
    row = _row(second)
    assert (row["landed"], row["land_failed"]) == (False, False)
    assert row["land_conflict_reason"] == ROOM_TONE_HELD_REASON
    assert _bed_path(first) == _landed_rel(first)
    assert not (Path(second.ws.project.workspace_dir) / _landed_rel(second)).exists()


def test_a_held_bed_stays_held_when_the_guest_sends_the_same_take_again(
    minimal_project, sample_wav, tmp_workspace
):
    _first, second = _two_sessions(minimal_project, sample_wav)
    second.upload("room_tone", 96)

    again = second.upload("room_tone", 96)

    assert _answer(again) == (True, False, False)
    assert _row(second)["land_conflict_reason"] == ROOM_TONE_HELD_REASON


def test_a_retake_replaces_the_held_bed_and_is_asked_about_again(
    minimal_project, sample_wav, tmp_workspace
):
    _first, second = _two_sessions(minimal_project, sample_wav)
    second.upload("room_tone", 96)
    before = _row(second)["file_sha256"]

    again = second.upload("room_tone", 128)

    assert _answer(again) == (True, False, False)
    row = _row(second)
    assert row["file_sha256"] != before
    assert row["land_conflict_reason"] == ROOM_TONE_HELD_REASON


def test_an_extracted_bed_is_still_replaced_silently_by_a_recorded_one(
    minimal_project, sample_wav, tmp_workspace
):
    first, second = _two_sessions(minimal_project, sample_wav)

    project = load_project(Path(first.path))
    if True:
        track = project.track_by_id(HOST_TRACK)
        track.room_tone_origin = RoomToneOrigin(
            source_start=1.0,
            source_end=3.0,
            source_path="raw/host.wav",
            media_sha256="0" * 64,
            media_size=1,
            media_mtime_ns=1,
            extractor_rev=1,
            file_sha256="1" * 64,
            floor_db=-60.0,
            bed_rms_db=-55.0,
        )

    save_project(project, Path(first.path))
    first.ws.reload()

    reply = second.upload("room_tone", 96)

    assert _answer(reply) == (True, True, False)
    assert _bed_path(second) == _landed_rel(second)
    assert "land_conflict_reason" not in reply


def test_a_manually_assigned_bed_asks_like_a_recorded_one(
    minimal_project, sample_wav, tmp_workspace
):
    room = _HostRoom(minimal_project, sample_wav, None)
    _manual_bed(room)

    reply = room.upload("room_tone", 96)

    assert _answer(reply) == (True, False, False)
    assert reply["land_conflict_reason"] == ROOM_TONE_HELD_REASON
    assert _bed_path(room) == "raw/manual-bed.wav"


def test_a_forced_land_failure_leaves_a_held_bed_unfailed_and_out_of_the_conflicts(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _first, second = _two_sessions(minimal_project, sample_wav)
    second.upload("room_tone", 96)

    def boom(*_args, **_kwargs):
        raise RuntimeError("land blew up")

    landing = RecordLandingService(second.ws, session_id=_sid(second))
    monkeypatch.setattr(RecordLandingService, "_land_locked", boom)
    with pytest.raises(RuntimeError):
        landing.land()

    row = _row(second)
    assert row["land_failed"] is False
    assert row["land_conflict_reason"] == ROOM_TONE_HELD_REASON
    assert landing._collect_conflicts() == []


def test_a_failed_mark_never_overwrites_a_held_or_kept_bed(
    minimal_project, sample_wav, tmp_workspace
):
    _first, second = _two_sessions(minimal_project, sample_wav)
    second.upload("room_tone", 96)
    uploads = RecordUploadService(second.ws.project)
    sha = _row(second)["file_sha256"]

    for reason in (ROOM_TONE_HELD_REASON, ROOM_TONE_KEPT_REASON):
        uploads.mark_land_held(
            session_id=_sid(second), participant_id=HOST, file_sha256=sha, reason=reason
        )
        assert (
            uploads.mark_land_failed(
                session_id=_sid(second),
                take_index=ROOM_TONE_TAKE_INDEX,
                participant_id=HOST,
                segment_index=ROOM_TONE_SEGMENT_INDEX,
                expected_sha256=sha,
                reason="suggestion_closed",
            )
            is False
        )
        row = _row(second)
        assert row["land_failed"] is False
        assert row["land_conflict_reason"] == reason


def test_rearm_ignores_held_and_kept_rows(minimal_project, sample_wav, tmp_workspace):
    _first, second = _two_sessions(minimal_project, sample_wav)
    second.upload("room_tone", 96)
    uploads = RecordUploadService(second.ws.project)
    store: RecordUploadStore = uploads._store
    sha = _row(second)["file_sha256"]

    for reason in (ROOM_TONE_HELD_REASON, ROOM_TONE_KEPT_REASON):
        with store._lock:
            store._conn.execute(
                "UPDATE record_upload_files SET land_failed_ns = 1, land_conflict_reason = ? "
                "WHERE session_id = ? AND participant_id = ?",
                (reason, _sid(second), HOST),
            )
        assert store.rearm_room_tone(_sid(second), HOST, sha) is False
        assert _row(second)["land_conflict_reason"] == reason


def test_keep_stops_the_ask_and_leaves_the_track_alone(minimal_project, sample_wav, tmp_workspace):
    first, second = _two_sessions(minimal_project, sample_wav)
    second.upload("room_tone", 96)
    history = len(load_project(Path(first.path)).history.entries)

    kept = _keep(second)

    assert kept == {"session_id": _sid(second), "participant_id": HOST, "kept": True}
    row = _row(second)
    assert row["land_conflict_reason"] == ROOM_TONE_KEPT_REASON
    assert (row["landed"], row["land_failed"]) == (False, False)
    again = RecordLandingService(second.ws, session_id=_sid(second)).land()
    assert again["room_tone_asks"] == []
    assert _bed_path(first) == _landed_rel(first)
    summary = room_tone_summary(row, HOST_TRACK)
    assert summary is not None and summary["state"] == "kept"
    assert _keep(second)["kept"] is True
    assert len(load_project(Path(first.path)).history.entries) == history


def test_keep_refuses_a_bed_that_is_not_waiting_or_not_there(
    minimal_project, sample_wav, tmp_workspace
):
    first, second = _two_sessions(minimal_project, sample_wav)
    landed = _keep(first)
    nothing = _keep(second)

    assert landed["kept"] is False and landed["reason"] == "not_waiting"
    assert nothing["kept"] is False and nothing["reason"] == "no_bed"


def test_the_picker_can_still_use_a_kept_bed_and_replace_lands_it(
    minimal_project, sample_wav, tmp_workspace
):
    first, second = _two_sessions(minimal_project, sample_wav)
    second.upload("room_tone", 96)
    _keep(second)

    reply = _replace(second)

    assert reply["replaced"] is True
    sha = _row(second)["file_sha256"]
    assert _bed_path(second) == room_tone_bed_rel(_sid(second), HOST, sha)
    assert _row(second)["landed"] is True
    assert _row(first)["landed"] is True


def test_a_replace_placed_bed_is_the_same_sessions_own_so_a_later_land_does_not_ask(
    minimal_project, sample_wav, tmp_workspace
):
    first, second = _two_sessions(minimal_project, sample_wav)
    second.upload("room_tone", 96, input_device=MIC_A)
    _replace(second)

    retake = second.upload("room_tone", 128, input_device=MIC_A)

    assert _answer(retake) == (True, True, False)
    assert first.ws.project.track_by_id(HOST_TRACK) is not None


def test_bed_replace_ask_follows_ownership_not_the_exact_path(minimal_project, sample_wav):
    room = _HostRoom(minimal_project, sample_wav, None)
    sid = _sid(room)
    other = "rec-aaaaaaaaaaaa-0001"
    cas = room_tone_bed_rel(sid, HOST, "a" * 64)

    def put(rel: str):
        _manual_bed(room, rel)
        return load_project(Path(room.path))

    assert bed_replace_ask(room.ws.project, HOST_TRACK, sid, HOST, same_device=True) is False
    project = put(room_tone_raw_rel(sid, HOST))
    assert bed_replace_ask(project, HOST_TRACK, sid, HOST, same_device=True) is False
    assert bed_replace_ask(project, HOST_TRACK, sid, HOST, same_device=False) is True
    assert bed_replace_ask(project, HOST_TRACK, sid, HOST, same_device=None) is True
    project = put(cas)
    assert bed_replace_ask(project, HOST_TRACK, sid, HOST, same_device=True) is False
    assert bed_replace_ask(project, HOST_TRACK, other, HOST, same_device=True) is True
    assert bed_replace_ask(project, "no-such-track", sid, HOST, same_device=True) is False
    assert room_tone_bed_owner(cas) == (sid, HOST)
    assert room_tone_bed_owner(room_tone_raw_rel(sid, HOST)) == (sid, HOST)
    assert room_tone_bed_owner("raw/manual-bed.wav") is None


def test_a_removed_person_with_a_held_bed_still_holds_the_track_and_a_kept_one_does_not(
    minimal_project, sample_wav, tmp_workspace
):
    _first, second = _two_sessions(minimal_project, sample_wav)
    second.upload("room_tone", 96)
    uploads = RecordUploadService(second.ws.project)
    sid = _sid(second)
    landed_take = {
        "take_index": 0,
        "participant_id": HOST,
        "segment_index": 0,
        "file_ack": True,
        "landed": True,
    }

    def pending() -> list[dict[str, Any]]:
        return pending_rows(
            second.ws.project,
            uploads,
            sid,
            {HOST: "host"},
            staged=False,
            track_id_for=lambda _pid: HOST_TRACK,
            segments=[landed_take],
            tombstoned=set(),
            removed={HOST},
        )[1]

    assert [row["participant_id"] for row in pending()] == [HOST]
    uploads.mark_land_held(
        session_id=sid,
        participant_id=HOST,
        file_sha256=_row(second)["file_sha256"],
        reason=ROOM_TONE_KEPT_REASON,
    )
    assert pending() == []


def _staged_room(minimal_project, sample_wav, with_first_bed: bool) -> tuple[_HostRoom, _HostRoom]:
    first = _HostRoom(minimal_project, sample_wav, None)
    if with_first_bed:
        first.upload("room_tone", 64)
    staged = _NextRoom(first, INSERT_TARGET)
    staged.take()
    assert staged.upload("keeper", 200)["landed"] is True
    return first, staged


def _accept(room: _HostRoom) -> dict[str, Any]:
    room.ws.reload()
    [suggestion] = room.ws.project.editorial.session_suggestions
    return _command(room, "AcceptSessionSuggestion", suggestion_id=suggestion.id)


def _suggestion_beds(room: _HostRoom) -> list[str]:
    room.ws.reload()
    [suggestion] = room.ws.project.editorial.session_suggestions
    return [bed.track_id for bed in suggestion.room_tone]


def test_a_staged_bed_that_would_replace_a_recorded_bed_is_held_at_land(
    minimal_project, sample_wav, tmp_workspace
):
    first, staged = _staged_room(minimal_project, sample_wav, True)

    reply = staged.upload("room_tone", 96)

    assert _answer(reply) == (True, False, False)
    assert reply["land_conflict_reason"] == ROOM_TONE_HELD_REASON
    assert _row(staged)["land_conflict_reason"] == ROOM_TONE_HELD_REASON
    assert not (Path(staged.ws.project.workspace_dir) / _landed_rel(staged)).exists()
    assert _suggestion_beds(staged) == []
    _accept(staged)
    assert _bed_path(first) == _landed_rel(first)
    assert _replace(staged)["replaced"] is True
    assert _bed_path(staged) == room_tone_bed_rel(_sid(staged), HOST, _row(staged)["file_sha256"])


def test_a_staged_bed_with_no_recorded_bed_on_the_track_still_stages_and_lands(
    minimal_project, sample_wav, tmp_workspace
):
    _first, staged = _staged_room(minimal_project, sample_wav, False)

    assert _answer(staged.upload("room_tone", 96)) == (True, True, False)
    assert _suggestion_beds(staged) == [HOST_TRACK]


def test_staged_accept_holds_a_bed_whose_track_gained_a_recorded_bed_after_staging(
    minimal_project, sample_wav, tmp_workspace
):
    _first, staged = _staged_room(minimal_project, sample_wav, False)
    assert _answer(staged.upload("room_tone", 96)) == (True, True, False)
    _manual_bed(staged)

    _accept(staged)

    assert _bed_path(staged) == "raw/manual-bed.wav"
    row = _row(staged)
    assert (row["landed"], row["land_failed"]) == (True, False) or (
        row["land_conflict_reason"] == ROOM_TONE_HELD_REASON
    )
    assert row["land_conflict_reason"] == ROOM_TONE_HELD_REASON


def test_a_speech_held_accept_holds_nothing(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _first, staged = _staged_room(minimal_project, sample_wav, False)
    assert _answer(staged.upload("room_tone", 96)) == (True, True, False)
    _manual_bed(staged)
    from podcast_mcp.services.document import session_suggestion as accept_module

    def held(ws, _label, _operation, mutate, _params):
        mutate(ws.project.model_copy(deep=True))
        return {"needs_confirmation": {"message": "cuts speech"}}

    monkeypatch.setattr(accept_module, "mutate_unless_cut_speech_held", held)
    before = _row(staged)

    result = _accept(staged)

    assert "needs_confirmation" in result
    after = _row(staged)
    assert after.get("land_conflict_reason") == before.get("land_conflict_reason")
    assert after.get("land_conflict_reason") != ROOM_TONE_HELD_REASON
    assert after["landed"] is True


def test_accept_does_not_hold_a_bed_the_guest_re_sent_after_staging(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _first, staged = _staged_room(minimal_project, sample_wav, False)
    assert _answer(staged.upload("room_tone", 96)) == (True, True, False)
    _manual_bed(staged)
    _land_does_not_complete(monkeypatch)
    staged.upload("room_tone", 128)
    resent = _row(staged)["file_sha256"]

    _accept(staged)

    row = _row(staged)
    assert row["file_sha256"] == resent
    assert row.get("land_conflict_reason") != ROOM_TONE_HELD_REASON


def test_keep_says_not_waiting_when_no_row_changed(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _first, second = _two_sessions(minimal_project, sample_wav)
    second.upload("room_tone", 96)
    monkeypatch.setattr(RecordUploadService, "mark_land_held", lambda self, **_kwargs: False)

    kept = _keep(second)

    assert kept["kept"] is False and kept["reason"] == "not_waiting"
    assert _row(second)["land_conflict_reason"] == ROOM_TONE_HELD_REASON


def test_a_raced_hold_keeps_a_bed_file_history_still_uses(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    first = _HostRoom(minimal_project, sample_wav, None)
    assert _answer(first.upload("room_tone", 64)) == (True, True, False)
    rel = _landed_rel(first)
    real = landing_module.copy_room_tone_beds

    def racing(*args: Any, **kwargs: Any):
        copied = real(*args, **kwargs)
        with write_grant(WriteGrantKind.DISPATCHER):
            first.ws.reload()
            first.ws.mutate("assign bed", "assigned bed", _assign_manual_bed)
        return copied

    monkeypatch.setattr(landing_module, "copy_room_tone_beds", racing)
    reply = first.upload("room_tone", 128)

    assert (reply["landed"], reply["land_failed"]) == (False, False)
    assert reply["land_conflict_reason"] == ROOM_TONE_HELD_REASON
    assert _row(first)["land_conflict_reason"] == ROOM_TONE_HELD_REASON
    assert (Path(first.ws.project.workspace_dir) / rel).is_file()
    head = load_project(Path(first.path)).history.head_id()
    submit_host_document_command(Path(first.path), "UndoHistory", {"expected_head_id": head})
    assert _bed_path(first) == rel


def _assign_manual_bed(project) -> None:
    place_room_tone(
        project,
        track_id=HOST_TRACK,
        label="Host",
        rel="raw/manual-bed.wav",
        duration_s=1.0,
        sample_rate=48000,
        channels=1,
    )


@pytest.mark.parametrize("failure", [RuntimeError, FileNotFoundError])
def test_a_land_that_raises_after_holding_the_bed_does_not_report_it_failed(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, failure
):
    _first, second = _two_sessions(minimal_project, sample_wav)
    real = landing_module.copy_room_tone_beds

    def holds_then_raises(*args: Any, **kwargs: Any):
        real(*args, **kwargs)
        raise failure("land blew up")

    monkeypatch.setattr(landing_module, "copy_room_tone_beds", holds_then_raises)

    reply = second.upload("room_tone", 96)

    assert (reply["landed"], reply["land_failed"]) == (False, False)
    assert reply["land_conflict_reason"] == ROOM_TONE_HELD_REASON
    row = _row(second)
    assert (row["landed"], row["land_failed"]) == (False, False)


def test_mark_pending_land_failed_skips_held_rows(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    _first, second = _two_sessions(minimal_project, sample_wav)
    second.upload("room_tone", 96)
    second.take()
    _land_does_not_complete(monkeypatch)
    second.upload("keeper", 200)
    marked: list[tuple[str, int, str]] = []

    def spy(self: RecordUploadService, **kwargs: Any) -> bool:
        marked.append((kwargs["session_id"], kwargs["take_index"], kwargs["participant_id"]))
        return True

    monkeypatch.setattr(RecordUploadService, "mark_land_failed", spy)

    RecordLandingService(second.ws, session_id=_sid(second))._mark_pending_land_failed()

    assert marked == [(_sid(second), 0, HOST)]


def test_undo_of_use_new_reports_the_session_bed_as_kept(
    minimal_project, sample_wav, tmp_workspace
):
    first, second = _two_sessions(minimal_project, sample_wav)
    second.upload("room_tone", 96)

    def summary() -> str | None:
        project = load_project(Path(second.path))
        found = room_tone_summary(
            _row(second), HOST_TRACK, project=project, session_id=_sid(second)
        )
        return None if found is None else found["state"]

    assert _replace(second)["replaced"] is True
    assert summary() == "saved"

    head = load_project(Path(first.path)).history.head_id()
    submit_host_document_command(Path(first.path), "UndoHistory", {"expected_head_id": head})

    assert _bed_path(first) == _landed_rel(first)
    assert summary() == "kept"
    assert _replace(second)["replaced"] is True
    assert summary() == "saved"
