"""A room-tone retake lands without asking only on the microphone its bed was recorded on (#1216)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.record import ROOM_TONE_HELD_REASON, staged_bed_replace_ask
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.landing_room_tone import room_tone_bed_rel
from podcast_mcp.services.record.upload import (
    ROOM_TONE_SEGMENT_INDEX,
    ROOM_TONE_TAKE_INDEX,
    RecordUploadService,
    RecordUploadStore,
    parse_input_device,
)
from podcast_mcp.services.session_sync.service import sync_db_path
from podcast_mcp.util.hashing import sha256_file
from test_record_room_tone_hold import (
    HOST,
    HOST_TRACK,
    MIC_A,
    MIC_B,
    _bed_path,
    _row,
    _sid,
)
from test_record_upload import _answer, _HostRoom

LANDED = (True, True, False)
ASKED = (True, False, False)


def _room(minimal_project, sample_wav) -> _HostRoom:
    return _HostRoom(minimal_project, sample_wav, None)


def _bed_file(room: _HostRoom) -> Path:
    path = _bed_path(room)
    assert path is not None
    return Path(room.ws.project.workspace_dir) / path


def test_a_same_session_retake_on_the_same_microphone_lands_without_asking(
    minimal_project, sample_wav, tmp_workspace
):
    room = _room(minimal_project, sample_wav)
    assert _answer(room.upload("room_tone", 64, input_device=MIC_A)) == LANDED
    first_rel = _bed_path(room)

    retake = room.upload("room_tone", 96, input_device=MIC_A)

    assert _answer(retake) == LANDED
    assert "land_conflict_reason" not in retake
    assert _bed_path(room) == room_tone_bed_rel(_sid(room), HOST, _row(room)["file_sha256"])
    assert _bed_path(room) != first_rel


def test_a_retake_lands_at_its_own_path_and_never_overwrites_the_earlier_bed(
    minimal_project, sample_wav, tmp_workspace
):
    room = _room(minimal_project, sample_wav)
    room.upload("room_tone", 64, input_device=MIC_A)
    earlier = _bed_file(room)
    earlier_hash = sha256_file(earlier)

    room.upload("room_tone", 96, input_device=MIC_A)

    assert earlier.is_file()
    assert sha256_file(earlier) == earlier_hash
    assert _bed_file(room) != earlier
    assert sha256_file(_bed_file(room)) == _row(room)["file_sha256"]


def test_a_retake_on_another_microphone_is_held_and_the_bed_bytes_stay(
    minimal_project, sample_wav, tmp_workspace
):
    room = _room(minimal_project, sample_wav)
    room.upload("room_tone", 64, input_device=MIC_A)
    kept = _bed_file(room)
    kept_hash = sha256_file(kept)
    kept_rel = _bed_path(room)

    retake = room.upload("room_tone", 96, input_device=MIC_B)

    assert _answer(retake) == ASKED
    assert retake["land_conflict_reason"] == ROOM_TONE_HELD_REASON
    assert _row(room)["land_conflict_reason"] == ROOM_TONE_HELD_REASON
    assert _bed_path(room) == kept_rel
    assert sha256_file(kept) == kept_hash
    held = Path(room.ws.project.workspace_dir) / room_tone_bed_rel(
        _sid(room), HOST, _row(room)["file_sha256"]
    )
    assert not held.exists()


def test_a_retake_that_names_no_microphone_asks(minimal_project, sample_wav, tmp_workspace):
    room = _room(minimal_project, sample_wav)
    room.upload("room_tone", 64, input_device=MIC_A)

    retake = room.upload("room_tone", 96)

    assert _answer(retake) == ASKED
    assert retake["land_conflict_reason"] == ROOM_TONE_HELD_REASON


def test_a_bed_that_never_named_its_microphone_asks_even_when_the_retake_does(
    minimal_project, sample_wav, tmp_workspace
):
    room = _room(minimal_project, sample_wav)
    assert _answer(room.upload("room_tone", 64)) == LANDED

    retake = room.upload("room_tone", 96, input_device=MIC_A)

    assert _answer(retake) == ASKED


def test_a_retake_asks_again_when_the_landed_bed_file_is_gone_from_the_project(
    minimal_project, sample_wav, tmp_workspace
):
    room = _room(minimal_project, sample_wav)
    room.upload("room_tone", 64, input_device=MIC_A)
    _bed_file(room).unlink()

    retake = room.upload("room_tone", 96, input_device=MIC_A)

    assert _answer(retake) == ASKED
    assert retake["land_conflict_reason"] == ROOM_TONE_HELD_REASON


def test_an_identical_resend_of_held_bytes_carries_the_held_reason(
    minimal_project, sample_wav, tmp_workspace
):
    room = _room(minimal_project, sample_wav)
    room.upload("room_tone", 64, input_device=MIC_A)
    first = room.upload("room_tone", 96, input_device=MIC_B)
    assert first["land_conflict_reason"] == ROOM_TONE_HELD_REASON

    again = room.upload("room_tone", 96, input_device=MIC_B)

    assert _answer(again) == ASKED
    assert again["land_conflict_reason"] == ROOM_TONE_HELD_REASON


def test_ending_the_room_drops_its_landed_ledger(minimal_project, sample_wav, tmp_workspace):
    from podcast_mcp.services.collaboration.share_pending import end_room

    room = _room(minimal_project, sample_wav)
    room.upload("room_tone", 64, input_device=MIC_A)
    sha = _row(room)["file_sha256"]
    uploads = RecordUploadService(room.ws.project)
    assert uploads.landed_input_device(_sid(room), HOST, sha[:12]) == MIC_A

    end_room(room.ws, _sid(room))

    assert uploads.landed_input_device(_sid(room), HOST, sha[:12]) is None


def test_the_landed_ledger_survives_a_revoke_and_names_the_microphone(
    minimal_project, sample_wav, tmp_workspace
):
    room = _room(minimal_project, sample_wav)
    room.upload("room_tone", 64, input_device=MIC_A)
    sha = _row(room)["file_sha256"]
    uploads = RecordUploadService(room.ws.project)

    uploads.revoke_room_tone(_sid(room), HOST)

    assert uploads.room_tone_status(session_id=_sid(room)) == []
    assert uploads.landed_input_device(_sid(room), HOST, sha[:12]) == MIC_A
    assert uploads.landed_input_device(_sid(room), HOST, "0" * 12) is None


@pytest.mark.parametrize("sent", [None, "not a key!", "x" * 65])
def test_an_upload_without_a_usable_device_lands_and_records_none(
    minimal_project, sample_wav, tmp_workspace, sent
):
    room = _room(minimal_project, sample_wav)

    assert _answer(room.upload("room_tone", 64, input_device=sent)) == LANDED
    assert "input_device" not in _row(room)


def test_an_input_device_key_is_opaque_text_or_nothing():
    assert parse_input_device(" ok_key-1 ") == "ok_key-1"
    assert parse_input_device("x" * 65) is None
    assert parse_input_device(None) is None


def test_a_row_carries_the_device_it_was_sent_with(minimal_project, sample_wav, tmp_workspace):
    room = _room(minimal_project, sample_wav)
    room.upload("room_tone", 64, input_device=MIC_A)

    assert _row(room)["input_device"] == MIC_A
    assert load_project(Path(room.path)).track_by_id(HOST_TRACK) is not None


def test_a_store_made_before_the_device_column_migrates_on_open(tmp_path):
    db = tmp_path / "sync.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE record_upload_files (
          session_id TEXT NOT NULL,
          take_index INTEGER NOT NULL,
          participant_id TEXT NOT NULL,
          segment_index INTEGER NOT NULL,
          file_sha256 TEXT,
          byte_length INTEGER,
          expected_parts INTEGER,
          acked_ns INTEGER,
          join_offset_ms INTEGER,
          clipping_regions TEXT,
          clipping_truncated INTEGER,
          landed_ns INTEGER,
          land_failed_ns INTEGER,
          land_conflict_reason TEXT,
          PRIMARY KEY (session_id, take_index, participant_id, segment_index)
        );
        """
    )
    conn.execute(
        "INSERT INTO record_upload_files (session_id, take_index, participant_id, "
        "segment_index, file_sha256, byte_length, acked_ns, landed_ns) "
        "VALUES ('s1', ?, 'p_a', ?, ?, 44, 1, 2)",
        (ROOM_TONE_TAKE_INDEX, ROOM_TONE_SEGMENT_INDEX, "ab" * 32),
    )
    conn.commit()
    conn.close()

    store = RecordUploadStore(db)
    try:
        [row] = store.status(session_id="s1")
        assert row["landed"] is True and "input_device" not in row
        assert store.landed_input_device("s1", "p_a", "ab" * 6) is None
        store.mark_file(
            session_id="s1",
            take_index=ROOM_TONE_TAKE_INDEX,
            participant_id="p_a",
            segment_index=ROOM_TONE_SEGMENT_INDEX,
            file_sha256="cd" * 32,
            byte_length=44,
            input_device=MIC_A,
        )
        assert store.mark_landed(
            session_id="s1",
            take_index=ROOM_TONE_TAKE_INDEX,
            participant_id="p_a",
            segment_index=ROOM_TONE_SEGMENT_INDEX,
        )
        assert store.landed_input_device("s1", "p_a", "cd" * 6) == MIC_A
    finally:
        store.close()
    columns = {r[1] for r in sqlite3.connect(db).execute("PRAGMA table_info(record_upload_files)")}
    assert "input_device" in columns


def _forget_landing(room: _HostRoom, *, ledger: bool) -> None:
    conn = sqlite3.connect(sync_db_path(room.ws.project))
    try:
        if ledger:
            conn.execute("DELETE FROM record_room_tone_landed")
        conn.execute("UPDATE record_upload_files SET landed_ns = NULL")
        conn.commit()
    finally:
        conn.close()
    room.ws.reload()


@pytest.mark.parametrize("sent", [MIC_A, None], ids=["keyed", "keyless"])
def test_landing_the_bed_already_on_the_track_again_is_not_asked_about(
    minimal_project, sample_wav, tmp_workspace, sent
):
    room = _room(minimal_project, sample_wav)
    assert _answer(room.upload("room_tone", 64, input_device=sent)) == LANDED
    landed_rel = _bed_path(room)
    _forget_landing(room, ledger=True)

    RecordLandingService(room.ws, session_id=_sid(room)).land()

    assert "land_conflict_reason" not in _row(room)
    assert _row(room)["landed"] is True
    assert _bed_path(room) == landed_rel
    assert (
        RecordUploadService(room.ws.project).landed_input_device(
            _sid(room), HOST, _row(room)["file_sha256"][:12]
        )
        == sent
    )


def test_a_keyless_bed_whose_landing_was_forgotten_lands_again_without_asking(
    minimal_project, sample_wav, tmp_workspace
):
    room = _room(minimal_project, sample_wav)
    assert _answer(room.upload("room_tone", 64)) == LANDED
    _forget_landing(room, ledger=False)

    RecordLandingService(room.ws, session_id=_sid(room)).land()

    assert _row(room)["landed"] is True
    assert "land_conflict_reason" not in _row(room)


def test_a_legacy_fixed_path_bed_never_trusts_another_beds_ledger_row(
    minimal_project, sample_wav, tmp_workspace
):
    room = _room(minimal_project, sample_wav)
    room.upload("room_tone", 64, input_device=MIC_A)
    ws_dir = Path(room.ws.project.workspace_dir)
    legacy = "raw/room-tone/" + _sid(room) + "/" + HOST + ".wav"
    (ws_dir / legacy).write_bytes(_bed_file(room).read_bytes() + b"\0")
    project = load_project(Path(room.path))
    track = project.track_by_id(HOST_TRACK)
    assert track is not None and track.room_tone is not None
    track.room_tone.path = legacy
    for source in project.sources:
        if source.path == _bed_path(room):
            source.path = legacy
    save_project(project, Path(room.path))
    room.ws.reload()

    retake = room.upload("room_tone", 96, input_device=MIC_A)

    assert _answer(retake) == ASKED
    assert retake["land_conflict_reason"] == ROOM_TONE_HELD_REASON


@pytest.mark.parametrize(("staged_mic", "asks"), [(MIC_A, True), (MIC_B, False)])
def test_a_staged_bed_is_judged_by_its_own_device_not_the_latest_upload(
    minimal_project, sample_wav, tmp_workspace, staged_mic, asks
):
    first = _room(minimal_project, sample_wav)
    first.upload("room_tone", 64, input_device=MIC_B)
    own_rel = _bed_path(first)
    assert own_rel is not None
    staged_sha = "ab" * 32
    conn = sqlite3.connect(sync_db_path(first.ws.project))
    try:
        conn.execute(
            "INSERT INTO record_room_tone_landed "
            "(session_id, participant_id, file_sha256, input_device, landed_ns) "
            "VALUES (?, ?, ?, ?, 1)",
            (_sid(first), HOST, staged_sha, staged_mic),
        )
        conn.commit()
    finally:
        conn.close()
    first.ws.reload()

    staged_rel = room_tone_bed_rel(_sid(first), HOST, staged_sha)

    assert staged_bed_replace_ask(first.ws.project, HOST_TRACK, staged_rel) is asks


def _file_args(sha: str) -> dict:
    return {
        "session_id": "s1",
        "take_index": ROOM_TONE_TAKE_INDEX,
        "participant_id": "p_a",
        "segment_index": ROOM_TONE_SEGMENT_INDEX,
        "file_sha256": sha,
        "byte_length": 44,
    }


def test_a_keyless_identical_resend_keeps_the_stored_key_and_new_bytes_do_not_inherit_it(
    tmp_path,
):
    store = RecordUploadStore(tmp_path / "sync.db")
    try:
        store.mark_file(**_file_args("ab" * 32), input_device=MIC_B)
        store.mark_file(**_file_args("ab" * 32))
        [row] = store.status(session_id="s1")
        assert row["input_device"] == MIC_B

        store.mark_file(**_file_args("cd" * 32))
        [row] = store.status(session_id="s1")
        assert "input_device" not in row
    finally:
        store.close()


def test_the_landed_ledger_keeps_its_key_when_the_same_bed_lands_again_without_one(tmp_path):
    store = RecordUploadStore(tmp_path / "sync.db")
    try:
        args = _file_args("ab" * 32)
        store.mark_file(**args, input_device=MIC_A)
        assert store.mark_landed(**{k: args[k] for k in _LAND_KEYS})
        conn = sqlite3.connect(tmp_path / "sync.db")
        conn.execute("UPDATE record_upload_files SET input_device = NULL")
        conn.commit()
        conn.close()
        assert store.mark_landed(**{k: args[k] for k in _LAND_KEYS})
        assert store.landed_input_device("s1", "p_a", "ab" * 6) == MIC_A
    finally:
        store.close()


_LAND_KEYS = ("session_id", "take_index", "participant_id", "segment_index")
