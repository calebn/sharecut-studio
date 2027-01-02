"""The project file at 2.30: words live in objects/, the file holds references (#6495, #6496)."""

from __future__ import annotations

import json
import shutil
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from actors import HOST_PERSON
from history_helpers import history_move
from podcast_mcp.cli.main import app
from podcast_mcp.edits.range_target import build_range_target
from podcast_mcp.edits.ripple import ripple_remove_clips
from podcast_mcp.engines.transcript_sync import apply_batch_transcript_removes, words_come_back
from podcast_mcp.models import episode as episode_model
from podcast_mcp.models import load_project, save_project, stored_transcripts
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME, ProjectUnreadableError
from podcast_mcp.models.project_format import STEPS, migrate_document, pack_project
from podcast_mcp.models.timeline import Clip, MediaAsset, Track, TrackRole
from podcast_mcp.models.transcript import (
    ArchivedTranscriptWord,
    CombinedTranscript,
    CombinedUtterance,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.project.io import copy_relocated_workspace
from podcast_mcp.project.object_store import OBJECTS_DIRNAME, ObjectStore
from podcast_mcp.project.store import ProjectStore, snapshot_from_project
from podcast_mcp.project.transcript_objects import (
    MIGRATED_OBJECTS_KEY,
    hydrate_section,
    pack_section,
    take_migrated_objects,
)
from podcast_mcp.project.upgrade import upgrade_workspace
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import (
    INTERACTIVE_COMMAND,
    DocumentCommand,
    DocumentSyncService,
)

pytestmark = pytest.mark.unscoped_ok

ROOT = Path(__file__).resolve().parents[1]
RELEASED = ROOT / "tests/fixtures/project_compat/released"
PROJECT = EPISODE_PROJECT_FILENAME


def _words(prefix: str, count: int = 6) -> list[TranscriptWord]:
    return [
        TranscriptWord(
            text=f"{prefix}{i}",
            start=i * 0.5,
            end=i * 0.5 + 0.4,
            confidence=0.5 + i / 20,
            segment_avg_logprob=-0.3,
            suppressed=i == 2,
        )
        for i in range(count)
    ]


def _workspace(tmp_path: Path) -> ProjectWorkspace:
    ws = ProjectWorkspace.create(tmp_path / "ws")
    project = ws.project
    for track_id in ("host", "guest"):
        project.tracks.append(
            Track(
                id=track_id,
                label=track_id,
                role=TrackRole.DIALOGUE,
                speaker=track_id,
                media=MediaAsset(path=f"raw/{track_id}.wav", duration_sec=10.0),
            )
        )
        project.clips.append(
            Clip(
                id=f"clip_{track_id}",
                track_id=track_id,
                source_start=0.0,
                source_end=10.0,
                timeline_start=0.0,
            )
        )
        project.transcripts.append(Transcript(track_id=track_id, words=_words(track_id)))
    host = project.transcripts[0]
    host.archived_words.append(ArchivedTranscriptWord(ordinal=1, word=_words("cut", 1)[0]))
    project.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(track_id="host", speaker="Host", start=0.0, end=1.0, text="hello"),
            CombinedUtterance(track_id="guest", speaker="Guest", start=1.0, end=2.0, text="hi"),
        ]
    )
    ws.save()
    return ws


def _blobs(workspace: Path) -> set[str]:
    folder = workspace / OBJECTS_DIRNAME
    return {path.name for path in folder.iterdir()} if folder.is_dir() else set()


def test_the_file_holds_references_and_is_compact(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    raw = ws.path.read_bytes()
    document = json.loads(raw)
    assert b"\n" not in raw
    assert document["version"] == "2.45"
    host = document["transcripts"]["per_track"][0]
    assert set(host["words_ref"]) == {"sha256", "count"}
    assert host["words_ref"]["count"] == 7
    assert host["archived"] == [[1, 1, 1]]
    assert "words" not in host and "archived_words" not in host
    assert set(document["transcripts"]["combined"]) == {"sha256", "count"}
    assert _blobs(ws.path.parent) == {
        host["words_ref"]["sha256"],
        document["transcripts"]["per_track"][1]["words_ref"]["sha256"],
        document["transcripts"]["combined"]["sha256"],
    }


def test_load_gives_back_every_word_and_loading_never_writes(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    before = {p: p.read_bytes() for p in ws.path.parent.rglob("*") if p.is_file()}
    loaded = load_project(ws.path)
    assert loaded.transcript_data == ws.project.transcript_data
    after = {p: p.read_bytes() for p in ws.path.parent.rglob("*") if p.is_file()}
    assert {p for p in after if p.name != "episode.sharecut.lock"} == {
        p for p in before if p.name != "episode.sharecut.lock"
    }
    assert after[ws.path] == before[ws.path]


def test_a_cut_changes_the_ranges_and_writes_no_new_word_object(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    before = _blobs(ws.path.parent)
    host = ws.project.transcripts[0]
    moved = host.words.pop(0)
    host.archived_words.append(ArchivedTranscriptWord(ordinal=0, word=moved))
    ws.save()
    document = json.loads(ws.path.read_bytes())
    assert _blobs(ws.path.parent) == before
    assert document["transcripts"]["per_track"][0]["archived"] == [[1, 1, 1], [0, 0, 1]]
    assert load_project(ws.path).transcript_data == ws.project.transcript_data


def test_an_old_inline_document_is_packed_in_memory_by_the_step(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    inline = json.loads(ws.path.read_bytes())
    inline["transcripts"] = ws.project.transcript_data.model_dump(mode="json")
    inline["version"] = "2.29"
    stored = pack_section(ws.project.transcript_data)
    assert migrate_document(inline, ws.path.parent) == "2.29"
    assert inline["transcripts"] == stored.stored
    assert set(inline[MIGRATED_OBJECTS_KEY]) == set(stored.objects)
    assert take_migrated_objects(inline).blobs == stored.objects
    assert MIGRATED_OBJECTS_KEY not in inline
    assert STEPS["2.29"][0] == "2.30"


def test_an_old_file_loads_without_writing_and_the_next_save_publishes_blobs(
    tmp_path: Path,
) -> None:
    ws = _workspace(tmp_path)
    old = tmp_path / "old"
    old.mkdir()
    inline = json.loads(ws.path.read_bytes())
    inline["transcripts"] = ws.project.transcript_data.model_dump(mode="json")
    inline["version"] = "2.29"
    (old / PROJECT).write_text(json.dumps(inline, indent=2), encoding="utf-8")
    raw = (old / PROJECT).read_bytes()
    loaded = load_project(old / PROJECT)
    assert loaded.transcript_data == ws.project.transcript_data
    assert (old / PROJECT).read_bytes() == raw
    assert not (old / OBJECTS_DIRNAME).exists()
    save_project(loaded)
    assert json.loads((old / PROJECT).read_bytes())["version"] == "2.45"
    assert _blobs(old) == _blobs(ws.path.parent)
    assert load_project(old / PROJECT).transcript_data == ws.project.transcript_data


@pytest.mark.parametrize("fixture", sorted(p.name for p in RELEASED.iterdir()))
def test_every_released_format_keeps_its_words_through_load_save_and_upgrade(
    fixture: str, tmp_path: Path
) -> None:
    source = tmp_path / "source"
    shutil.copytree(RELEASED / fixture, source)
    words = load_project(source / PROJECT).transcript_data
    upgrade_workspace(source / PROJECT, tmp_path / "upgraded")
    assert load_project(tmp_path / "upgraded" / PROJECT).transcript_data == words
    resaved = load_project(source / PROJECT)
    save_project(resaved)
    assert load_project(source / PROJECT).transcript_data == words
    assert json.loads((source / PROJECT).read_bytes())["version"] == "2.45"


def test_the_captured_builds_hold_real_words_cut_words_and_a_second_recording() -> None:
    for fixture in ("v0-1-6", "develop-2-27"):
        section = load_project(RELEASED / fixture / PROJECT).transcript_data
        assert {t.track_id for t in section.per_track} == {"host", "guest", "room"}
        assert any(t.archived_words for t in section.per_track)
        assert any(t.source_id for t in section.per_track)
        assert section.combined is not None and section.combined.utterances


def test_a_missing_object_refuses_the_project_instead_of_loading_it_empty(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    sha = json.loads(ws.path.read_bytes())["transcripts"]["per_track"][1]["words_ref"]["sha256"]
    (ws.path.parent / OBJECTS_DIRNAME / sha).unlink()
    with pytest.raises(ProjectUnreadableError) as refusal:
        load_project(ws.path)
    assert refusal.value.code == "project_unreadable"
    assert "transcript 2" in str(refusal.value)


@pytest.mark.parametrize("planted", [5, {"0" * 64: "text"}])
@pytest.mark.parametrize("version", ["2.29", None])
def test_a_file_that_carries_the_reserved_blob_key_is_unreadable(
    tmp_path: Path, planted: Any, version: str | None
) -> None:
    ws = _workspace(tmp_path)
    data = json.loads(ws.path.read_text(encoding="utf-8"))
    data["__migrated_objects__"] = planted
    if version:
        data["version"] = version
        data["transcripts"] = {"per_track": []}
    ws.path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(ProjectUnreadableError) as refusal:
        load_project(ws.path)

    assert refusal.value.code == "project_unreadable"


def test_a_damaged_object_refuses_the_project(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    sha = json.loads(ws.path.read_bytes())["transcripts"]["per_track"][0]["words_ref"]["sha256"]
    (ws.path.parent / OBJECTS_DIRNAME / sha).write_bytes(b"not zlib")
    with pytest.raises(ProjectUnreadableError):
        load_project(ws.path)


def test_a_commit_that_dies_before_its_objects_land_leaves_the_old_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _workspace(tmp_path)
    before = ws.path.read_bytes()
    ws.project.transcripts[0].words[0].text = "changed"

    def die(self: ObjectStore, blobs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(ObjectStore, "put_all", die)
    with pytest.raises(OSError, match="disk full"):
        ws.save()
    assert ws.path.read_bytes() == before
    monkeypatch.undo()
    assert load_project(ws.path).transcripts[0].words[0].text == "host0"


def test_a_save_after_a_new_word_publishes_the_blob_before_the_file(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    ws.project.transcripts[0].words[0].text = "changed"
    packed = pack_project(ws.project)
    new = set(packed.objects) - _blobs(ws.path.parent)
    assert len(new) == 1
    ws.save()
    assert new <= _blobs(ws.path.parent)
    assert load_project(ws.path).transcripts[0].words[0].text == "changed"


def test_a_pack_is_deterministic_and_hydrate_inverts_it(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    one = pack_section(ws.project.transcript_data)
    two = pack_section(load_project(ws.path).transcript_data)
    assert one == two
    store = ObjectStore(tmp_path / "elsewhere")
    store.put_all(one.objects)
    assert hydrate_section(one.stored, store) == ws.project.transcript_data


def test_copies_carry_the_objects_so_the_words_come_along(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    dest = tmp_path / "copy"
    copy_relocated_workspace(ws.path, dest)
    assert (dest / OBJECTS_DIRNAME).is_dir()
    assert load_project(dest / PROJECT).transcript_data == ws.project.transcript_data


def test_episode_cat_prints_the_project_with_its_words_readable(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    result = CliRunner().invoke(app, ["--no-progress", "episode", "cat", "--project", str(ws.path)])
    assert result.exit_code == 0, result.output
    printed = json.loads(result.output)
    assert printed["transcripts"]["per_track"][0]["words"][0]["text"] == "host0"
    assert "\n  " in result.output


def test_a_load_that_loses_a_blob_to_a_newer_file_reads_the_newer_file_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _workspace(tmp_path)
    real = episode_model.hydrate_document
    calls: list[int] = []

    def racing(data: dict[str, Any], workspace: Path) -> None:
        calls.append(1)
        if len(calls) == 1:
            old = data["transcripts"]["per_track"][0]["words_ref"]["sha256"]
            newer = ProjectStore(ws.path).load()
            newer.transcripts[0].words[0].text = "newer"
            save_project(newer, ws.path)
            (ws.path.parent / OBJECTS_DIRNAME / old).unlink()
        real(data, workspace)

    monkeypatch.setattr(episode_model, "hydrate_document", racing)
    assert load_project(ws.path).transcripts[0].words[0].text == "newer"


def test_a_missing_blob_is_not_retried_when_the_file_did_not_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _workspace(tmp_path)
    sha = json.loads(ws.path.read_bytes())["transcripts"]["per_track"][0]["words_ref"]["sha256"]
    (ws.path.parent / OBJECTS_DIRNAME / sha).unlink()
    real = episode_model.hydrate_document
    calls: list[int] = []

    def counting(data: dict[str, Any], workspace: Path) -> None:
        calls.append(1)
        real(data, workspace)

    monkeypatch.setattr(episode_model, "hydrate_document", counting)
    with pytest.raises(ProjectUnreadableError):
        load_project(ws.path)
    assert len(calls) == 1


def _assert_snapshot_is_a_fresh_pack(project) -> None:
    snapshot = snapshot_from_project(project)
    rows = snapshot.transcripts["per_track"]
    for row, transcript in zip(rows, project.transcripts, strict=True):
        fresh = stored_transcripts.pack_words(transcript.words, transcript.archived_words)
        assert row["words_ref"] == fresh.ref.model_dump()
        assert row["archived"] == [list(run) for run in fresh.archived]
        assert snapshot.object_reader().get(fresh.ref.sha256) == fresh.data


def test_snapshotting_a_loaded_project_encodes_no_word_blob(tmp_path: Path) -> None:
    loaded = load_project(_workspace(tmp_path).path)
    with patch.object(
        stored_transcripts, "pack_words", wraps=stored_transcripts.pack_words
    ) as pack:
        snapshot_from_project(loaded)
    assert pack.call_count == 0
    _assert_snapshot_is_a_fresh_pack(loaded)


def _edit_in_place(ws: ProjectWorkspace) -> None:
    ws.project.transcripts[0].words[0].text = "edited"


def _replace_word(ws: ProjectWorkspace) -> None:
    words = ws.project.transcripts[0].words
    words[0] = words[0].model_copy(update={"text": "replaced"})


def _ripple_cut(ws: ProjectWorkspace) -> None:
    before = ripple_remove_clips(
        ws.project, [(1.0, 2.0)], ["host", "guest"], defaults=ws.effective_config()
    )
    apply_batch_transcript_removes(ws.project, [(1.0, 2.0)], before)


def _restore_cut_words(ws: ProjectWorkspace) -> None:
    with words_come_back(ws.project, {"host"}):
        pass


@pytest.mark.parametrize("change", [_edit_in_place, _replace_word, _ripple_cut, _restore_cut_words])
def test_a_word_change_after_loading_is_packed_again(
    tmp_path: Path, change: Callable[[ProjectWorkspace], None]
) -> None:
    ws = ProjectWorkspace.open(_workspace(tmp_path).path)
    before = pack_section(ws.project.transcript_data).stored
    change(ws)
    assert pack_section(ws.project.transcript_data).stored != before
    _assert_snapshot_is_a_fresh_pack(ws.project)


def _write_media_the_cut_will_listen_to(raw: Path, track_ids: list[str]) -> None:
    for track_id in track_ids:
        with wave.open(str(raw / f"{track_id}.wav"), "wb") as audio:
            audio.setparams((1, 2, 8000, 0, "NONE", ""))
            audio.writeframes(bytes(2 * 8000 * 10))


def test_cut_undo_redo_and_reopen_agree(tmp_path: Path) -> None:
    path = _workspace(tmp_path).path
    _write_media_the_cut_will_listen_to(path.parent / "raw", ["host", "guest"])

    def submit(kind: str, payload: dict[str, Any], seq: int) -> list[Transcript]:
        service = DocumentSyncService.open(path)
        command = DocumentCommand(
            type=kind, payload=payload, client_id="t", role="host", client_seq=seq
        )
        service.submit(
            command, actor=HOST_PERSON, trusted_context=INTERACTIVE_COMMAND, intent="apply"
        )
        assert load_project(path).transcript_data == service.ws.project.transcript_data
        _assert_snapshot_is_a_fresh_pack(service.ws.project)
        return load_project(path).transcripts

    original = load_project(path).transcripts
    target = build_range_target(
        load_project(path), [RangeInterval(start=1.0, end=2.0)], ["host", "guest"]
    )
    cut = submit(
        "EditSelectedRange",
        {"action": "cut", "mode": "ripple", "targets": [target.model_dump(mode="json")]},
        1,
    )
    assert cut != original
    assert submit("UndoHistory", history_move(path), 2) == original
    assert submit("RedoHistory", history_move(path), 3) == cut
