"""A room-tone retake lands without asking only on the microphone its bed was recorded on (#1216)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from podcast_mcp.models import load_project
from podcast_mcp.services.record import ROOM_TONE_HELD_REASON
from podcast_mcp.services.record.landing_room_tone import room_tone_bed_rel
from podcast_mcp.services.record.upload import (
    ROOM_TONE_SEGMENT_INDEX,
    ROOM_TONE_TAKE_INDEX,
    RecordUploadService,
    RecordUploadStore,
    parse_input_device,
)
from podcast_mcp.util.hashing import sha256_file
from test_record_room_tone_hold import HOST, HOST_TRACK, MIC_A, MIC_B, _bed_path, _row, _sid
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


def test_the_landed_ledger_survives_a_revoke_and_names_the_microphone(
    minimal_project, sample_wav, tmp_workspace
):
    room = _room(minimal_project, sample_wav)
    room.upload("room_tone", 64, input_device=MIC_A)
    sha = _row(room)["file_sha256"]
    uploads = RecordUploadService(room.ws.project)

    uploads.revoke_room_tone(_sid(room), HOST)

    assert uploads.room_tone_status(session_id=_sid(room)) == []
    assert uploads.landed_input_device(_sid(room), HOST) == MIC_A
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
        assert store.landed_input_device("s1", "p_a") is None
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
        assert store.landed_input_device("s1", "p_a") == MIC_A
    finally:
        store.close()
    columns = {r[1] for r in sqlite3.connect(db).execute("PRAGMA table_info(record_upload_files)")}
    assert "input_device" in columns
