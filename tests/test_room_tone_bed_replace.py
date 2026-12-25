"""Replace keeps every earlier bed's bytes and refuses what it cannot place (#1216)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.edits.record_placement import place_room_tone
from podcast_mcp.models import TrackRole, load_project, save_project
from podcast_mcp.services.document_sync.host_submit import submit_host_document_command
from test_room_tone_bed_commands import SR, _Beds, _sha, _undo, _write_wav


@pytest.fixture
def beds(tmp_path: Path, minimal_project, sample_wav) -> _Beds:
    return _Beds(tmp_path)


def _steps(path: Path) -> int:
    return len(load_project(path).history.entries)


def _redo(path: Path) -> None:
    submit_host_document_command(
        path, "RedoHistory", {"expected_head_id": load_project(path).history.head_id()}
    )


def _retake(beds: _Beds, seed: int) -> None:
    from test_record_late_room_tone import _upload_bed

    beds.uploads.revoke_room_tone(beds.sid, beds.guest)
    rng = np.random.default_rng(seed)
    pcm = (np.clip(rng.normal(0.0, 0.003, 16000 * 3), -1, 1) * 32767).astype("<i2").tobytes()
    _upload_bed(beds.ws, beds.sid, beds.guest, pcm)


def _cas(beds: _Beds) -> str:
    return f"raw/room-tone/{beds.sid}/{beds.guest}-{beds.row()['file_sha256'][:12]}.wav"


def _file(beds: _Beds, rel: str) -> Path:
    return beds.path.parent / rel


def test_replace_after_same_session_retake_keeps_earlier_bytes(beds: _Beds) -> None:
    assert beds.replace()["replaced"] is True
    first = beds.cas
    first_bytes = _file(beds, first).read_bytes()
    _retake(beds, 11)
    second = _cas(beds)
    assert second != first

    reply = beds.replace()

    assert reply["replaced"] is True
    assert reply["path"] == second and reply["previous_path"] == first
    assert _file(beds, first).read_bytes() == first_bytes
    assert beds.bed_path() == second
    _undo(beds.path)
    assert beds.bed_path() == first
    assert _file(beds, first).read_bytes() == first_bytes
    _redo(beds.path)
    assert beds.bed_path() == second


def test_replace_leaves_landed_canonical_bed_untouched(beds: _Beds) -> None:
    landed = _file(beds, beds.rel)
    _write_wav(landed, np.zeros(SR, dtype=np.float32) + 0.001)
    project = load_project(beds.path)
    place_room_tone(
        project,
        track_id="host",
        label="Host",
        rel=beds.rel,
        duration_s=1.0,
        sample_rate=SR,
        channels=1,
    )
    save_project(project)
    before = landed.read_bytes()

    assert beds.replace()["replaced"] is True

    assert landed.read_bytes() == before
    assert beds.bed_path() == beds.cas
    _undo(beds.path)
    assert beds.bed_path() == beds.rel
    assert landed.read_bytes() == before


def test_replace_new_take_between_check_and_copy_refuses(
    beds: _Beds, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.record import room_tone_replace
    from podcast_mcp.util.atomic_json import copy_file_atomic

    def swap(source: Path, dest: Path) -> None:
        source.write_bytes(source.read_bytes()[:-2] + b"\x01\x01")
        copy_file_atomic(source, dest)

    monkeypatch.setattr(room_tone_replace, "copy_file_atomic", swap)
    steps = _steps(beds.path)
    before = load_project(beds.path).model_dump_json()

    reply = beds.replace()

    assert reply["replaced"] is False and reply["reason"] == "bed_changed"
    assert not _file(beds, beds.cas).exists()
    assert _steps(beds.path) == steps
    assert load_project(beds.path).model_dump_json() == before
    assert beds.row()["landed"] is False


def test_replace_revoked_between_check_and_copy_says_bed_missing(
    beds: _Beds, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.record import room_tone_replace
    from podcast_mcp.util.atomic_json import copy_file_atomic

    def revoke(source: Path, dest: Path) -> None:
        source.unlink()
        copy_file_atomic(source, dest)

    monkeypatch.setattr(room_tone_replace, "copy_file_atomic", revoke)

    steps = _steps(beds.path)
    reply = beds.replace()

    assert reply["replaced"] is False and reply["reason"] == "bed_missing"
    assert not _file(beds, beds.cas).exists()
    assert _steps(beds.path) == steps


def test_replace_failed_commit_removes_its_copy(
    beds: _Beds, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.document import room_tone_bed

    def boom(*args, **kwargs):
        raise RuntimeError("placement failed")

    monkeypatch.setattr(room_tone_bed, "place_room_tone", boom)
    before = load_project(beds.path).model_dump_json()

    with pytest.raises(RuntimeError, match="placement failed"):
        beds.replace()

    assert not _file(beds, beds.cas).exists()
    assert not _file(beds, beds.rel).exists()
    assert load_project(beds.path).model_dump_json() == before


def test_a_replace_placed_bed_still_counts_as_on_the_timeline(beds: _Beds) -> None:
    from podcast_mcp.services.record.track_choice import _on_timeline

    assert not _on_timeline(load_project(beds.path), beds.sid, beds.guest)

    beds.replace()

    assert beds.bed_path() == beds.cas
    assert _on_timeline(load_project(beds.path), beds.sid, beds.guest)


def test_is_session_bed_names_only_this_persons_beds() -> None:
    from podcast_mcp.services.record.landing_room_tone import is_session_bed

    base = "raw/room-tone/rec-1"
    assert is_session_bed(f"{base}/p_ava.wav", "rec-1", "p_ava")
    assert is_session_bed(f"{base}/p_ava-0123456789ab.wav", "rec-1", "p_ava")
    assert not is_session_bed(f"{base}/p_ava-0123456789a.wav", "rec-1", "p_ava")
    assert not is_session_bed(f"{base}/p_ava-0123456789xy.wav", "rec-1", "p_ava")
    assert not is_session_bed(f"{base}/p_bo-0123456789ab.wav", "rec-1", "p_ava")
    assert not is_session_bed("raw/room-tone/rec-2/p_ava.wav", "rec-1", "p_ava")


def test_replace_with_no_matched_track_and_none_named_refuses(
    beds: _Beds, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.record import room_tone_replace

    monkeypatch.setattr(room_tone_replace, "resolve_session_tracks", lambda *a, **k: {})
    count = len(load_project(beds.path).tracks)

    steps = _steps(beds.path)
    reply = beds.replace(track_id=None)

    assert reply["replaced"] is False and reply["reason"] == "no_track"
    assert len(load_project(beds.path).tracks) == count
    assert _steps(beds.path) == steps
    assert not _file(beds, beds.cas).exists()


def test_replace_on_a_music_track_is_refused(beds: _Beds) -> None:
    project = load_project(beds.path)
    project.track_by_id("host").role = TrackRole.MUSIC
    save_project(project)

    reply = beds.replace()

    assert reply["replaced"] is False and reply["reason"] == "not_dialogue_track"
    assert not _file(beds, beds.cas).exists()


def test_refusals_agree_across_mcp_cli_and_the_document(beds: _Beds) -> None:
    from typer.testing import CliRunner

    from podcast_mcp.cli.main import app
    from podcast_mcp.services.document_sync import host_command_result

    mcp = beds.replace(track_id="ghost")
    out = CliRunner().invoke(
        app,
        [
            *["track", "room-tone", "replace", "--project", str(beds.path)],
            *["--session", beds.sid, "--participant", beds.guest, "--track", "ghost"],
        ],
    )
    document = dict(
        host_command_result(
            submit_host_document_command(
                beds.path, "ReplaceRoomToneBed", beds.payload(track_id="ghost")
            )
        )
    )

    assert mcp["reason"] == "missing_track"
    assert mcp == json.loads(out.output) == document


def test_replace_already_current_marks_a_failed_row_landed(beds: _Beds) -> None:
    from podcast_mcp.services.record.upload import (
        ROOM_TONE_SEGMENT_INDEX,
        ROOM_TONE_TAKE_INDEX,
    )

    assert beds.replace()["replaced"] is True
    beds.uploads.mark_land_failed(
        session_id=beds.sid,
        take_index=ROOM_TONE_TAKE_INDEX,
        participant_id=beds.guest,
        segment_index=ROOM_TONE_SEGMENT_INDEX,
    )
    assert beds.row()["land_failed"] is True

    reply = beds.replace()

    assert reply["reason"] == "already_current"
    assert beds.row()["landed"] is True and not beds.row()["land_failed"]


def test_one_unreadable_room_tone_read_keeps_take_facts() -> None:
    from podcast_mcp.services.record.sessions_room_tone import session_upload_facts

    SEGMENT = {"take_index": 0, "participant_id": "p", "segment_index": 0}

    class Store:
        def held_segments(self, session_id):
            return set()

        def inbox_segments(self, session_id):
            return []

    class Uploader:
        _store = Store()

        def tombstoned_takes(self, sid):
            return {3}

        def status(self, session_id):
            return {"segments": [dict(SEGMENT)]}

        def room_tone_status(self, session_id):
            raise OSError("unreadable")

    tombstones, segments, rows, notes = session_upload_facts(Uploader(), "rec-1")

    assert tombstones == {3} and segments == [SEGMENT] and rows == [] and notes == []


def test_replace_on_another_track_places_there_and_marks_the_row_landed(beds: _Beds) -> None:
    from test_room_tone_extract import SPEECH_THEN_ROOM, _add_track, _host_audio

    project = load_project(beds.path)
    _add_track(project, "second", TrackRole.DIALOGUE, _host_audio(SPEECH_THEN_ROOM))
    save_project(project)

    reply = beds.replace(track_id="second")

    assert reply["replaced"] is True and reply["track_id"] == "second"
    after = load_project(beds.path)
    assert after.track_by_id("second").room_tone.path == beds.cas
    assert after.track_by_id("host").room_tone.path == "raw/room-tone/host.wav"
    assert beds.row()["landed"] is True
    assert _sha(_file(beds, beds.cas)) == beds.row()["file_sha256"]
