"""Extract and clear a room-tone bed as document commands: MCP, CLI, journal and History undo."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.edits.extracted_bed import clear_extracted_bed
from podcast_mcp.edits.record_placement import place_room_tone
from podcast_mcp.engines.room_tone_recorded_bed import RecordedBedSample, room_tone_bed
from podcast_mcp.mcp.tools import timeline as mcp_timeline
from podcast_mcp.models import TrackRole, load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import DocumentSyncService, ViewProjection
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.services.document_sync.host_submit import submit_host_document_command
from podcast_mcp.services.document_sync.projection_assembler import build_track_views
from podcast_mcp.services.document_sync.projections import projection_for_command
from test_room_tone_extract import (
    NO_CLEAN_STRETCH,
    SPEECH_THEN_ROOM,
    _host_audio,
    _noise,
    _project,
    _write_wav,
)

SR = 16000


def _saved(tmp_path: Path, speech=SPEECH_THEN_ROOM) -> Path:
    project = _project(tmp_path, _host_audio(speech))
    project.ensure_dirs()
    return save_project(project)


def _types(path: Path) -> list[str]:
    return [row["type"] for row in DocumentSyncService.open(str(path)).store.commands_after(0)]


def _undo(path: Path) -> None:
    head = load_project(path).history.head_id()
    submit_host_document_command(path, "UndoHistory", {"expected_head_id": head})


def _extract(path: Path) -> dict:
    return json.loads(mcp_timeline.extract_room_tone_bed_tool(str(path), "host"))


def _clear(path: Path) -> dict:
    return json.loads(mcp_timeline.clear_extracted_room_tone_bed_tool(str(path), "host"))


def test_the_mcp_tools_extract_and_clear_through_the_document_plane(tmp_path: Path) -> None:
    path = _saved(tmp_path)

    extracted = _extract(path)
    assert extracted["extracted"] is True
    assert load_project(path).track_by_id("host").room_tone_origin is not None

    assert _clear(path) == {"track_id": "host", "cleared": True}
    track = load_project(path).track_by_id("host")
    assert track.room_tone is None
    assert track.room_tone_origin is None
    assert _types(path) == ["ExtractRoomToneBed", "ClearExtractedRoomToneBed"]


def test_extract_with_no_clean_stretch_says_why_and_changes_nothing(tmp_path: Path) -> None:
    path = _saved(tmp_path, speech=((0.2, 9.8),))
    before = load_project(path).model_dump_json()

    result = _extract(path)

    assert result["extracted"] is False
    assert result["reason"] in NO_CLEAN_STRETCH
    assert load_project(path).model_dump_json() == before


def test_extract_refuses_a_track_that_is_not_dialogue(tmp_path: Path) -> None:
    project = _project(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    project.track_by_id("host").role = TrackRole.MUSIC
    project.ensure_dirs()
    path = save_project(project)
    before = load_project(path).model_dump_json()

    result = _extract(path)

    assert result["extracted"] is False
    assert result["reason"] == "not_dialogue_track"
    assert load_project(path).model_dump_json() == before


def test_clear_never_removes_a_recorded_bed(tmp_path: Path) -> None:
    project = _project(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    project.ensure_dirs()
    _write_wav(tmp_path / "raw" / "room-tone" / "host.wav", _noise(-62.0, seed=7)[: 2 * SR])
    place_room_tone(
        project,
        track_id="host",
        label="Host",
        rel="raw/room-tone/host.wav",
        duration_s=2.0,
        sample_rate=SR,
        channels=1,
    )
    path = save_project(project)
    before = load_project(path).model_dump_json()

    assert _clear(path) == {"track_id": "host", "cleared": False, "reason": "recorded_bed"}
    assert load_project(path).model_dump_json() == before


def test_clear_on_a_bedless_track_says_so(tmp_path: Path) -> None:
    path = _saved(tmp_path)

    assert _clear(path) == {"track_id": "host", "cleared": False, "reason": "no_bed"}


def test_history_undo_walks_back_through_clear_and_extract(tmp_path: Path) -> None:
    path = _saved(tmp_path)
    _extract(path)
    origin = load_project(path).track_by_id("host").room_tone_origin
    _clear(path)

    _undo(path)
    restored = load_project(path)
    assert restored.track_by_id("host").room_tone_origin == origin
    assert isinstance(room_tone_bed(restored, "host"), RecordedBedSample)

    _undo(path)
    gone = load_project(path)
    assert gone.track_by_id("host").room_tone is None
    assert gone.source_by_id("room-tone-host") is None


def test_clear_keeps_the_bed_source_entry_and_a_re_extract_works(tmp_path: Path) -> None:
    path = _saved(tmp_path)
    _extract(path)

    _clear(path)

    assert load_project(path).source_by_id("room-tone-host") is not None
    assert _extract(path)["extracted"] is True


def test_the_cli_extracts_and_clears(tmp_path: Path) -> None:
    path = _saved(tmp_path)
    runner = CliRunner()

    out = runner.invoke(
        app, ["track", "room-tone", "extract", "--project", str(path), "--track", "host"]
    )
    assert out.exit_code == 0, out.output
    assert json.loads(out.output)["extracted"] is True

    out = runner.invoke(
        app, ["track", "room-tone", "clear", "--project", str(path), "--track", "host"]
    )
    assert out.exit_code == 0, out.output
    assert json.loads(out.output) == {"track_id": "host", "cleared": True}


def test_both_commands_refresh_tracks_with_render_freshness() -> None:
    for command in ("ExtractRoomToneBed", "ClearExtractedRoomToneBed"):
        assert projection_for_command(command) is ViewProjection.MIX


def test_the_track_view_reports_none_recorded_and_extracted(tmp_path: Path) -> None:
    def kind(path: Path) -> str:
        views = build_track_views(ProjectWorkspace.open(str(path)))
        return next(v for v in views if v.id == "host").room_tone_kind

    path = _saved(tmp_path / "extracted")
    assert kind(path) == "none"
    _extract(path)
    assert kind(path) == "extracted"
    _clear(path)
    assert kind(path) == "none"
    _undo(path)
    assert kind(path) == "extracted"

    recorded = _project(tmp_path / "recorded", _host_audio(SPEECH_THEN_ROOM))
    recorded.ensure_dirs()
    _write_wav(
        tmp_path / "recorded" / "raw" / "room-tone" / "host.wav", _noise(-62.0, seed=7)[: 2 * SR]
    )
    place_room_tone(
        recorded,
        track_id="host",
        label="Host",
        rel="raw/room-tone/host.wav",
        duration_s=2.0,
        sample_rate=SR,
        channels=1,
    )
    assert kind(save_project(recorded)) == "recorded"


def test_clear_on_an_unknown_track_says_missing_track(tmp_path: Path) -> None:
    path = _saved(tmp_path)

    result = clear_extracted_bed(load_project(path), "ghost")

    assert result == {"track_id": "ghost", "cleared": False, "reason": "missing_track"}


def test_the_clear_command_refuses_an_unknown_track(tmp_path: Path) -> None:
    path = _saved(tmp_path)

    with pytest.raises(DocumentConflictError, match="unknown track_id"):
        mcp_timeline.clear_extracted_room_tone_bed_tool(str(path), "ghost")


def test_remove_sticks_across_real_automatic_runs_and_explicit_extract(tmp_path: Path) -> None:
    from test_room_tone_extract import _episode

    path = save_project(_episode(tmp_path))
    runner = CliRunner()

    def run(*args: str) -> str:
        result = runner.invoke(app, ["--no-progress", *args])
        assert result.exit_code == 0, result.output
        return result.output

    def prepare() -> str:
        return run(
            "pipeline",
            "run",
            "--project",
            str(path),
            "--only",
            "extract_room_tone_beds",
            "--set",
            "room_tone.extract_bed=true",
        )

    def track(verb: str) -> dict:
        return json.loads(
            run("track", "room-tone", verb, "--project", str(path), "--track", "host")
        )

    assert "2 beds extracted" in prepare()
    initial = load_project(path)
    assert track("clear")["cleared"]
    assert "host: auto_extract_disabled" in prepare()
    after = load_project(path)
    assert after.track_by_id("host").room_tone is None
    assert after.track_by_id("host").room_tone_auto_extract_disabled
    assert after.track_by_id("guest").room_tone == initial.track_by_id("guest").room_tone
    assert after.track_by_id("recorded").room_tone == initial.track_by_id("recorded").room_tone
    assert track("extract")["extracted"]
    assert load_project(path).track_by_id("host").room_tone_origin is not None


def test_clear_and_explicit_extract_restore_intent_with_history(tmp_path: Path) -> None:
    path = _saved(tmp_path)
    assert _extract(path)["extracted"]
    assert _clear(path)["cleared"]

    def state() -> tuple[bool, bool]:
        track = load_project(path).track_by_id("host")
        return track.room_tone_origin is not None, track.room_tone_auto_extract_disabled

    assert state() == (False, True)
    _undo(path)
    assert state() == (True, False)
    submit_host_document_command(
        path, "RedoHistory", {"expected_head_id": load_project(path).history.head_id()}
    )
    assert state() == (False, True)
    assert _extract(path)["extracted"]
    assert state() == (True, False)
    _undo(path)
    assert state() == (False, True)
    submit_host_document_command(
        path, "RedoHistory", {"expected_head_id": load_project(path).history.head_id()}
    )
    assert state() == (True, False)


def test_failed_explicit_extract_preserves_opt_out_and_saved_project(tmp_path: Path) -> None:
    path = _saved(tmp_path)
    assert _extract(path)["extracted"]
    assert _clear(path)["cleared"]
    _write_wav(tmp_path / "raw" / "host.wav", _host_audio(((0.2, 9.8),)))
    before = path.read_bytes()

    reply = _extract(path)

    assert not reply["extracted"]
    assert reply["reason"] in NO_CLEAN_STRETCH
    assert path.read_bytes() == before
    assert load_project(path).track_by_id("host").room_tone_auto_extract_disabled


def _sha(path: Path) -> str:
    from podcast_mcp.util.hashing import sha256_file

    return sha256_file(path)


class _Beds:
    def __init__(self, tmp_path: Path) -> None:
        from podcast_mcp.services.collaboration.share import ShareService
        from podcast_mcp.services.record.service import (
            RecordSessionService,
            reset_record_runtime_for_tests,
        )
        from podcast_mcp.services.record.upload import RecordUploadService
        from test_record_late_room_tone import _bed_pcm, _join, _upload_bed

        reset_record_runtime_for_tests()
        project = _project(tmp_path, _host_audio(SPEECH_THEN_ROOM))
        project.ensure_dirs()
        _write_wav(tmp_path / "raw" / "room-tone" / "host.wav", _noise(-62.0, seed=7)[: 2 * SR])
        place_room_tone(
            project,
            track_id="host",
            label="Host",
            rel="raw/room-tone/host.wav",
            duration_s=2.0,
            sample_rate=SR,
            channels=1,
        )
        self.path = save_project(project)
        self.ws = ProjectWorkspace.open(str(self.path))
        room = ShareService(self.ws).create_record_room()
        self.sid = str(room["session_id"])
        svc = RecordSessionService(self.ws.project, session_id=self.sid)
        self.guest = _join(svc, room, "Ava", "rec-ava", 1)
        self.silent = _join(svc, room, "Bo", "rec-bo", 10)
        _upload_bed(self.ws, self.sid, self.guest, _bed_pcm())
        self.uploads = RecordUploadService(self.ws.project)
        self.rel = f"raw/room-tone/{self.sid}/{self.guest}.wav"
        self.cas = f"raw/room-tone/{self.sid}/{self.guest}-{self.row()['file_sha256'][:12]}.wav"
        self.original = (tmp_path / "raw" / "room-tone" / "host.wav").read_bytes()

    def payload(self, **extra: str) -> dict:
        return {"session_id": self.sid, "participant_id": self.guest, "track_id": "host", **extra}

    def acked(self) -> Path:
        from podcast_mcp.services.record.upload import (
            ROOM_TONE_SEGMENT_INDEX,
            ROOM_TONE_TAKE_INDEX,
        )

        return self.uploads.acked_wav(
            self.sid, ROOM_TONE_TAKE_INDEX, self.guest, ROOM_TONE_SEGMENT_INDEX
        )

    def row(self) -> dict:
        return self.uploads.room_tone_status(session_id=self.sid, participant_id=self.guest)[0]

    def replace(self, **overrides) -> dict:
        payload = {**self.payload(), **overrides}
        payload = {k: v for k, v in payload.items() if v is not None}
        return json.loads(
            mcp_timeline.replace_room_tone_bed_tool(
                str(self.path),
                payload["session_id"],
                payload["participant_id"],
                payload.get("track_id"),
            )
        )

    def bed_path(self) -> str:
        return load_project(self.path).track_by_id("host").room_tone.path


@pytest.fixture
def beds(tmp_path: Path, minimal_project, sample_wav) -> _Beds:
    return _Beds(tmp_path)


def test_replace_gives_the_track_the_session_bed_and_undo_restores_the_earlier_one(
    beds: _Beds,
) -> None:
    assert beds.bed_path() == "raw/room-tone/host.wav"

    reply = beds.replace()

    assert reply == {
        "track_id": "host",
        "session_id": beds.sid,
        "participant_id": beds.guest,
        "replaced": True,
        "path": beds.cas,
        "previous_path": "raw/room-tone/host.wav",
    }
    project = load_project(beds.path)
    assert project.track_by_id("host").room_tone.path == beds.cas
    assert project.track_by_id("host").room_tone_origin is None
    assert project.source_by_id("room-tone-host").path == beds.cas
    assert _sha(Path(project.workspace_dir) / beds.cas) == beds.row()["file_sha256"]
    assert beds.row()["landed"] is True
    assert _types(beds.path) == ["ReplaceRoomToneBed"]

    _undo(beds.path)

    restored = load_project(beds.path)
    assert restored.track_by_id("host").room_tone.path == "raw/room-tone/host.wav"
    assert restored.source_by_id("room-tone-host").path == "raw/room-tone/host.wav"
    assert (Path(restored.workspace_dir) / "raw/room-tone/host.wav").read_bytes() == beds.original


def test_mcp_cli_and_the_document_reply_agree(beds: _Beds) -> None:
    from_mcp = beds.replace()
    _undo(beds.path)

    out = CliRunner().invoke(
        app,
        [
            "track",
            "room-tone",
            "replace",
            "--project",
            str(beds.path),
            "--session",
            beds.sid,
            "--participant",
            beds.guest,
            "--track",
            "host",
        ],
    )
    assert out.exit_code == 0, out.output
    from_cli = json.loads(out.output)
    _undo(beds.path)

    from podcast_mcp.services.document_sync import host_command_result

    from_document = dict(
        host_command_result(
            submit_host_document_command(beds.path, "ReplaceRoomToneBed", beds.payload())
        )
    )

    assert from_mcp["replaced"] is True
    assert from_mcp == from_cli == from_document


def test_replace_without_a_track_uses_the_track_the_session_matched(beds: _Beds) -> None:
    project = load_project(beds.path)
    project.track_by_id("host").label = "Ava"
    save_project(project)

    reply = beds.replace(track_id=None)

    assert reply["replaced"] is True
    track_id = reply["track_id"]
    assert track_id == "host"
    assert load_project(beds.path).track_by_id(track_id).room_tone.path == beds.cas


def test_replace_refuses_a_participant_with_no_recorded_bed(beds: _Beds) -> None:
    before = load_project(beds.path).model_dump_json()

    reply = beds.replace(participant_id=beds.silent)

    assert reply["replaced"] is False and reply["reason"] == "no_bed"
    assert load_project(beds.path).model_dump_json() == before


def test_replace_refuses_when_the_bed_file_is_gone(beds: _Beds) -> None:
    beds.acked().unlink()

    reply = beds.replace()

    assert reply["replaced"] is False and reply["reason"] == "bed_missing"
    assert load_project(beds.path).track_by_id("host").room_tone.path == "raw/room-tone/host.wav"
    assert beds.row()["landed"] is False


def test_replace_refuses_a_bed_that_changed_on_disk_and_copies_nothing(beds: _Beds) -> None:
    beds.acked().write_bytes(beds.acked().read_bytes()[:-2] + b"\x01\x01")

    reply = beds.replace()

    assert reply["replaced"] is False and reply["reason"] == "bed_changed"
    assert not (beds.path.parent / beds.cas).exists()
    assert load_project(beds.path).track_by_id("host").room_tone.path == "raw/room-tone/host.wav"


def test_replace_again_while_the_same_bed_is_current_changes_nothing(beds: _Beds) -> None:
    assert beds.replace()["replaced"] is True
    before = load_project(beds.path).model_dump_json()

    reply = beds.replace()

    assert reply["replaced"] is False and reply["reason"] == "already_current"
    assert load_project(beds.path).model_dump_json() == before


def test_replace_after_undo_uses_the_raw_copy_when_the_acked_file_is_gone(beds: _Beds) -> None:
    assert beds.replace()["replaced"] is True
    _undo(beds.path)
    beds.acked().unlink()

    reply = beds.replace()

    assert reply["replaced"] is True
    assert beds.bed_path() == beds.cas


def test_replace_marks_a_failed_row_landed(beds: _Beds) -> None:
    from podcast_mcp.services.record.upload import (
        ROOM_TONE_SEGMENT_INDEX,
        ROOM_TONE_TAKE_INDEX,
    )

    beds.uploads.mark_land_failed(
        session_id=beds.sid,
        take_index=ROOM_TONE_TAKE_INDEX,
        participant_id=beds.guest,
        segment_index=ROOM_TONE_SEGMENT_INDEX,
    )
    assert beds.row()["land_failed"] is True

    assert beds.replace()["replaced"] is True

    assert beds.row()["landed"] is True and not beds.row()["land_failed"]


def test_replace_on_an_unknown_track_is_refused(beds: _Beds) -> None:
    reply = beds.replace(track_id="ghost")

    assert reply["replaced"] is False and reply["reason"] == "missing_track"


def test_replace_refreshes_tracks_with_render_freshness() -> None:
    assert projection_for_command("ReplaceRoomToneBed") is ViewProjection.MIX


def test_the_session_list_names_each_kept_bed_and_where_it_stands(beds: _Beds) -> None:
    from podcast_mcp.services.record.sessions import list_record_sessions

    def room_tone() -> dict:
        session = next(
            s for s in list_record_sessions(load_project(beds.path)) if s["session_id"] == beds.sid
        )
        return {p["participant_id"]: p["room_tone"] for p in session["participants"]}

    assert room_tone()[beds.silent] is None
    assert room_tone()[beds.guest]["state"] == "sending"

    beds.replace()

    assert room_tone()[beds.guest]["state"] == "saved"
