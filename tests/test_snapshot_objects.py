"""History and saved snapshots by reference at 2.30 (#6496)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.models import load_project
from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME
from podcast_mcp.models.transcript import ArchivedTranscriptWord
from podcast_mcp.project.history import HistoryManager
from podcast_mcp.project.object_store import OBJECTS_DIRNAME, ObjectStore
from podcast_mcp.project.snapshot_objects import (
    publish_snapshot,
    read_snapshot_file,
    snapshot_json_chunks,
)
from podcast_mcp.project.store import (
    ProjectStore,
    read_history_snapshot,
    snapshot_from_project,
    snapshots_equal,
)
from podcast_mcp.project.transcript_objects import hydrate_section
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.coded_error import CodedValueError
from test_stored_project import _blobs, _workspace

pytestmark = pytest.mark.unscoped_ok

ROOT = Path(__file__).resolve().parents[1]
RELEASED = ROOT / "tests/fixtures/project_compat/released"
PROJECT = EPISODE_PROJECT_FILENAME
PRE_OBJECTS = pytest.mark.parametrize("release", ["develop-2-27", "develop-2-28", "develop-2-29"])


def _word_texts(project) -> list[list[str]]:
    return [[w.text for w in t.words] for t in project.transcripts]


def _snapshot_texts(snapshot) -> list[list[str]]:
    section = hydrate_section(snapshot.transcripts, snapshot.object_reader())
    return [[w.text for w in t.words] for t in section.per_track]


def _copy(name: str, tmp_path: Path) -> Path:
    target = tmp_path / name
    shutil.copytree(RELEASED / name, target)
    return target


def test_a_snapshot_file_is_stamped_compact_and_holds_references(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    ws.record_snapshot("first", force=True)
    entry = ws.project.history.entries[-1]
    raw = (ws.path.parent / entry.snapshot_file).read_bytes()
    assert raw.startswith(b'{"version":"2.30",') and b"\n" not in raw
    document = json.loads(raw)
    assert next(iter(document)) == "version"
    host = document["transcripts"]["per_track"][0]
    assert "words" not in host and set(host["words_ref"]) == {"sha256", "count"}
    assert "host0" not in raw.decode()
    assert len(raw) < 20_000


def test_a_comment_only_edit_costs_kilobytes_and_adds_no_object(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    ws.record_snapshot("base", force=True)
    blobs = _blobs(ws.path.parent)
    ws.mutate("before", "after", lambda p: setattr(p.render, "last_completed_step", None))
    ws.mutate(
        "before note",
        "after note",
        lambda p: setattr(p.meta, "name", "A different name"),
    )
    assert _blobs(ws.path.parent) == blobs
    newest = ws.project.history.entries[-1]
    assert (ws.path.parent / newest.snapshot_file).stat().st_size < 20_000


def test_a_cut_adds_no_word_object_to_a_snapshot(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    ws.record_snapshot("base", force=True)
    words_ref = ws.project.history.entries[-1].snapshot_file
    first = json.loads((ws.path.parent / words_ref).read_text(encoding="utf-8"))
    guest_words = first["transcripts"]["per_track"][1]["words_ref"]

    def cut(project) -> None:
        guest = project.transcripts[1]
        guest.archived_words.append(ArchivedTranscriptWord(ordinal=0, word=guest.words.pop(0)))

    ws.mutate("cut", "cut done", cut)
    newest = ws.project.history.entries[-1].snapshot_file
    after = json.loads((ws.path.parent / newest).read_text(encoding="utf-8"))
    cut_row = after["transcripts"]["per_track"][1]
    assert cut_row["words_ref"] == guest_words
    assert cut_row["archived"] == [[0, 0, 1]]


def test_the_blobs_land_before_the_snapshot_that_names_them(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    project = ws.project
    snapshot = snapshot_from_project(project)
    target = project.workspace_path() / "history" / "snapshots" / "kill.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    seen: list[bool] = []
    real = ObjectStore.put_all

    def spy(self, blobs):
        real(self, blobs)
        seen.append(target.exists())

    with patch.object(ObjectStore, "put_all", spy):
        publish_snapshot(project.workspace_path(), target, snapshot)
    assert seen == [False] and target.is_file()

    gone = project.workspace_path() / "history" / "snapshots" / "never.json"
    with (
        patch(
            "podcast_mcp.project.snapshot_objects.write_json_chunks_atomic",
            side_effect=OSError("killed"),
        ),
        pytest.raises(OSError),
    ):
        publish_snapshot(project.workspace_path(), gone, snapshot)
    assert not gone.exists()
    assert set(snapshot.pending_blobs()) <= _blobs(project.workspace_path())


def test_snapshot_json_chunks_is_pure_and_needs_only_the_references(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    snapshot = snapshot_from_project(ws.project)
    before = _blobs(ws.path.parent)
    chunks = snapshot_json_chunks(snapshot)
    assert _blobs(ws.path.parent) == before
    assert json.loads(b"".join(chunks))["transcripts"] == snapshot.transcripts


@PRE_OBJECTS
def test_an_old_snapshot_is_read_in_memory_and_its_file_is_never_rewritten(
    release: str,
    tmp_path: Path,
) -> None:
    workspace = _copy(release, tmp_path)
    project = load_project(workspace / PROJECT)
    before = {p: p.read_bytes() for p in workspace.rglob("*") if p.is_file()}
    seen: list[list[list[str]]] = []
    for entry in project.history.entries:
        snapshot = read_history_snapshot(project, entry)
        assert snapshot.version == "2.30"
        seen.append(_snapshot_texts(snapshot))
    after = {p: p.read_bytes() for p in workspace.rglob("*") if p.is_file()}
    assert after == before
    assert any(texts and all(texts) for texts in seen)
    assert not (workspace / OBJECTS_DIRNAME).exists()


@PRE_OBJECTS
def test_undo_redo_and_goto_cross_the_objects_step(release: str, tmp_path: Path) -> None:
    workspace = _copy(release, tmp_path)
    ws = ProjectWorkspace.open(workspace / PROJECT)
    old_texts = _word_texts(ws.project)
    ws.mutate("before edit", "after edit", lambda p: setattr(p.meta, "name", "Edited"))
    assert (workspace / OBJECTS_DIRNAME).is_dir()
    stamped = ws.project.history.entries[-1]
    raw = json.loads((workspace / stamped.snapshot_file).read_text(encoding="utf-8"))
    assert raw["version"] == "2.30"
    total = len(ws.project.history.entries)
    for _ in range(total - 1):
        ws.undo()
        assert _word_texts(load_project(ws.path)) == _word_texts(ws.project)
    ws.goto(0)
    while ws.project.history.can_redo():
        ws.redo()
    assert ws.project.meta.name == "Edited"
    assert _word_texts(ws.project) == old_texts
    for index in range(total):
        ws.goto(index)
        assert _word_texts(load_project(ws.path)) == _word_texts(ws.project)


def test_saving_an_old_entry_as_a_named_snapshot_publishes_its_objects(tmp_path: Path) -> None:
    workspace = _copy("develop-2-27", tmp_path)
    ws = ProjectWorkspace.open(workspace / PROJECT)
    manager = HistoryManager(ProjectStore(ws.path))
    entry = ws.project.history.entries[1]
    old = read_history_snapshot(ws.project, entry)
    texts = _snapshot_texts(old)
    assert not (workspace / OBJECTS_DIRNAME).exists()
    saved, _ = manager.save_snapshot(ws.project, "Old state", old, entry_id=entry.id)
    path = workspace / saved.snapshot_file
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == "2.30"
    again = read_snapshot_file(path, workspace, saved.name)
    assert _snapshot_texts(again) == texts
    assert snapshots_equal(again, old)
    ObjectStore(workspace).get(again.transcripts["per_track"][0]["words_ref"]["sha256"])


def test_a_missing_blob_refuses_the_restore_and_leaves_the_project_alone(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    ws.record_snapshot("first", force=True)
    ws.mutate("a", "b", lambda p: setattr(p.meta, "name", "Other"))
    entry = next(e for e in ws.project.history.entries if e.label == "first")
    index = ws.project.history.entries.index(entry)
    snapshot = read_history_snapshot(ws.project, entry)
    ref = snapshot.transcripts["per_track"][0]["words_ref"]["sha256"]
    ws.project.transcripts[0].words[0].text = "kept"
    (ws.path.parent / OBJECTS_DIRNAME / ref).unlink()
    before = ws.project.model_dump()
    with pytest.raises(CodedValueError) as refused:
        HistoryManager(ProjectStore(ws.path)).apply_goto(ws.project, index)
    assert refused.value.code == "history_step_missing"
    assert ws.project.model_dump() == before


@PRE_OBJECTS
def test_upgrade_migrates_history_and_saved_snapshots_and_carries_their_blobs(
    release: str,
    tmp_path: Path,
) -> None:
    source = _copy(release, tmp_path)
    output = tmp_path / "upgraded"
    result = CliRunner().invoke(
        app,
        [
            "--no-progress",
            "episode",
            "upgrade",
            "--project",
            str(source / PROJECT),
            "--output",
            str(output),
        ],
    )
    assert result.exit_code == 0, result.output
    for folder in ("snapshots", "saved"):
        files = sorted((output / "history" / folder).glob("*.json"))
        assert files
        for file in files:
            assert json.loads(file.read_text(encoding="utf-8"))["version"] == "2.30"
            snapshot = read_snapshot_file(file, output, file.name)
            old = read_snapshot_file(source / "history" / folder / file.name, source, file.name)
            assert _snapshot_texts(snapshot) == _snapshot_texts(old)
    # Source untouched.
    assert "version" not in json.loads(
        next((source / "history" / "snapshots").glob("*.json")).read_text(encoding="utf-8")
    )


@pytest.mark.parametrize(
    ("release", "version", "colors"),
    [
        ("develop-2-28", "2.28", None),
        ("develop-2-29", "2.29", {"box": "#112233", "highlight": "#00FF88"}),
    ],
)
def test_an_older_project_keeps_its_video_settings_through_the_upgrade(
    release: str, version: str, colors: dict[str, str] | None, tmp_path: Path
) -> None:
    workspace = _copy(release, tmp_path)
    before = json.loads((workspace / PROJECT).read_bytes())
    assert before["version"] == version
    assert before["timeline"]["program"].get("colors") == colors
    overlays = before["timeline"]["program"]["overlays"]
    assert [o.get("source_start") for o in overlays] == [None, 3.5]
    assert (overlays[0]["name"], overlays[0]["subtitle"], overlays[0]["align"]) == (
        "Sam Host",
        "Producer",
        "center",
    )

    ws = ProjectWorkspace.open(workspace / PROJECT)
    ws.save()
    after = json.loads((workspace / PROJECT).read_bytes())
    assert after["version"] == "2.30"
    assert after["timeline"] == before["timeline"]
    assert _word_texts(load_project(ws.path)) == [
        [w["text"] for w in t["words"]] for t in before["transcripts"]["per_track"]
    ]
    ws.undo()
    ws.redo()
    assert json.loads((workspace / PROJECT).read_bytes())["timeline"] == before["timeline"]
