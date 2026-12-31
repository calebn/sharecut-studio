"""History and saved snapshots by reference at 2.30 (#6496)."""

from __future__ import annotations

import json
import shutil
import zlib
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from history_helpers import snapshot_document
from podcast_mcp.cli.main import app
from podcast_mcp.models import load_project
from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME
from podcast_mcp.models.transcript import ArchivedTranscriptWord
from podcast_mcp.project.history import HistoryManager
from podcast_mcp.project.history import manager as history_manager
from podcast_mcp.project.object_store import (
    OBJECTS_DIRNAME,
    ObjectStore,
    ObjectUnavailableError,
)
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
from podcast_mcp.project.upgrade import upgrade_workspace
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import history as history_service
from podcast_mcp.services.document.history import HistoryService
from podcast_mcp.services.document_sync import submit_host_history_command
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
    stored = (ws.path.parent / entry.snapshot_file).read_bytes()
    assert not stored.startswith(b"{")
    raw = zlib.decompress(stored)
    assert raw.startswith(b'{"version":"2.45",') and b"\n" not in raw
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
    first = snapshot_document(ws.path.parent / words_ref)
    guest_words = first["transcripts"]["per_track"][1]["words_ref"]

    def cut(project) -> None:
        guest = project.transcripts[1]
        guest.archived_words.append(ArchivedTranscriptWord(ordinal=0, word=guest.words.pop(0)))

    ws.mutate("cut", "cut done", cut)
    newest = ws.project.history.entries[-1].snapshot_file
    after = snapshot_document(ws.path.parent / newest)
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
            "podcast_mcp.project.snapshot_objects.atomic_write",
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
        assert snapshot.version == "2.45"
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
    raw = snapshot_document(workspace / stamped.snapshot_file)
    assert raw["version"] == "2.45"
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
    assert snapshot_document(path)["version"] == "2.45"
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
            assert snapshot_document(file)["version"] == "2.45"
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
    assert after["version"] == "2.45"
    assert after["timeline"] == before["timeline"]
    assert _word_texts(load_project(ws.path)) == [
        [w["text"] for w in t["words"]] for t in before["transcripts"]["per_track"]
    ]
    ws.undo()
    ws.redo()
    assert json.loads((workspace / PROJECT).read_bytes())["timeline"] == before["timeline"]


def _snapshot_files(workspace: Path) -> dict[str, bytes]:
    return {
        path.relative_to(workspace).as_posix(): path.read_bytes()
        for folder in ("snapshots", "saved")
        for path in (workspace / "history" / folder).glob("*.json")
    }


def test_edits_and_saved_snapshots_are_written_compressed(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    ws.mutate("before", "after", lambda p: setattr(p.meta, "name", "Edited"))
    HistoryService(ws).save_snapshot("keep")
    files = _snapshot_files(ws.path.parent)
    assert any(name.startswith("history/saved/") for name in files)
    for data in files.values():
        assert not data.startswith(b"{")
        assert zlib.decompress(data).startswith(b'{"version":"2.45",')
    newest = ws.project.history.entries[-1].snapshot_file
    assert zlib.decompress(files[newest]) == b"".join(
        snapshot_json_chunks(snapshot_from_project(ws.project))
    )


@pytest.mark.parametrize(
    "damage", [lambda raw: raw[:-3], lambda raw: raw + b"x"], ids=["cut", "trailing"]
)
def test_a_damaged_compressed_snapshot_is_refused_with_a_code(
    tmp_path: Path, damage: Callable[[bytes], bytes]
) -> None:
    ws = _workspace(tmp_path)
    ws.mutate("before", "after", lambda p: setattr(p.meta, "name", "Edited"))
    saved = HistoryService(ws).save_snapshot("keep")
    workspace = ws.path.parent
    step = workspace / ws.project.history.entries[-2].snapshot_file
    step.write_bytes(damage(step.read_bytes()))
    named = workspace / "history" / "saved" / f"{saved.id}.json"
    named.write_bytes(damage(named.read_bytes()))
    before = ws.path.read_bytes()

    with pytest.raises(CodedValueError) as refused:
        ws.undo()
    assert refused.value.code == "history_step_missing"
    with pytest.raises(CodedValueError) as refused:
        HistoryManager(ProjectStore(ws.path)).target(
            ws.project, entry_id=None, snapshot_id=saved.id
        )
    assert refused.value.code == "snapshot_not_found"
    assert ws.path.read_bytes() == before


def _as_2_30(workspace: Path) -> None:
    for relative, data in _snapshot_files(workspace).items():
        plain = zlib.decompress(data).replace(b'{"version":"2.45",', b'{"version":"2.30",', 1)
        (workspace / relative).write_bytes(plain)
    project = workspace / PROJECT
    project.write_bytes(
        project.read_bytes().replace(b'{"version":"2.45",', b'{"version":"2.30",', 1)
    )


def _old_history(release: str, tmp_path: Path) -> Path:
    if release != "2.30":
        return _copy(release, tmp_path)
    ws = _workspace(tmp_path)
    for step in range(3):
        ws.mutate(
            f"before {step}",
            f"after {step}",
            lambda p, step=step: setattr(p.transcripts[0].words[0], "text", f"word{step}"),
        )
    HistoryService(ws).save_snapshot("keep")
    ws.undo()
    _as_2_30(ws.path.parent)
    return ws.path.parent


def _replay(workspace: Path) -> list[object]:
    ws = ProjectWorkspace.open(workspace / PROJECT)
    start = ws.project.history.cursor
    seen: list[object] = []

    def see() -> None:
        seen.append((ws.project.history.cursor, _word_texts(load_project(ws.path))))

    while ws.project.history.can_undo():
        ws.undo()
        see()
    while ws.project.history.can_redo():
        ws.redo()
        see()
    for position in range(len(ws.project.history.entries)):
        ws.goto(position)
        see()
    ws.goto(start)
    manager = HistoryManager(ProjectStore(ws.path))
    for saved in ws.project.history.snapshots:
        target = manager.target(ws.project, entry_id=None, snapshot_id=saved.id)
        seen.append((saved.name, _snapshot_texts(target.snapshot)))
    return seen


OLD_HISTORIES = pytest.mark.parametrize("release", ["v0-1-6", "2.30"])


@OLD_HISTORIES
def test_plain_and_compressed_snapshots_replay_together(release: str, tmp_path: Path) -> None:
    workspace = _old_history(release, tmp_path)
    old = _snapshot_files(workspace)
    assert all(data.startswith(b"{") for data in old.values())
    assert any(name.startswith("history/saved/") for name in old)
    _replay(workspace)
    ws = ProjectWorkspace.open(workspace / PROJECT)
    ws.mutate("before new", "after new", lambda p: setattr(p.meta, "name", "Mixed"))
    saved = ws.project.history.snapshots[0]
    target = HistoryManager(ProjectStore(ws.path)).target(
        ws.project, entry_id=None, snapshot_id=saved.id
    )
    submit_host_history_command(
        ws.path,
        "RestoreHistory",
        {"target": {"snapshot_id": saved.id}, "expected_head_id": ws.project.history.head_id()},
    )
    assert _word_texts(load_project(ws.path)) == _snapshot_texts(target.snapshot)
    assert load_project(ws.path).meta.name != "Mixed"
    mixed = _snapshot_files(workspace)
    assert any(not data.startswith(b"{") for data in mixed.values())
    kept = set(old) & set(mixed)
    assert kept
    _replay(workspace)
    assert {name: _snapshot_files(workspace)[name] for name in kept} == {
        name: old[name] for name in kept
    }


@OLD_HISTORIES
def test_upgrade_compresses_every_snapshot_under_its_old_name(release: str, tmp_path: Path) -> None:
    source = _old_history(release, tmp_path)
    old = _snapshot_files(source)
    output = tmp_path / "upgraded"
    upgrade_workspace(source / PROJECT, output)
    new = _snapshot_files(output)
    assert set(new) == set(old)
    assert not any(data.startswith(b"{") for data in new.values())
    assert _snapshot_files(source) == old
    assert _replay(output) == _replay(source)


def test_an_edit_whose_snapshot_is_over_the_cap_writes_nothing(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    ws.record_snapshot("base", force=True)
    workspace = ws.path.parent
    files, blobs = _snapshot_files(workspace), _blobs(workspace)
    project_bytes = ws.path.read_bytes()
    index = (workspace / "history" / "index.json").read_bytes()

    def correct(project) -> None:
        project.transcripts[0].words[0].text = "changed"

    with (
        patch("podcast_mcp.project.snapshot_objects.MAX_OBJECT_BYTES", 64),
        pytest.raises(ValueError, match="too large"),
    ):
        ws.mutate("before", "after", correct)
    assert _snapshot_files(workspace) == files
    assert _blobs(workspace) == blobs
    assert ws.path.read_bytes() == project_bytes
    assert (workspace / "history" / "index.json").read_bytes() == index


def _cat(workspace: Path, snapshot_id: str):
    return CliRunner().invoke(
        app,
        ["episode", "cat", "--project", str(workspace / PROJECT), "--snapshot", snapshot_id],
    )


def test_cat_prints_a_step_and_a_saved_snapshot_without_reading_words(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    ws.record_snapshot("first", force=True)
    saved = HistoryService(ws).save_snapshot("keep")
    workspace = ws.path.parent
    entry = ws.project.history.entries[-1]
    shutil.rmtree(workspace / OBJECTS_DIRNAME)
    for snapshot_id, relative in (
        (entry.id, entry.snapshot_file),
        (saved.id, f"history/saved/{saved.id}.json"),
    ):
        result = _cat(workspace, snapshot_id)
        assert result.exit_code == 0, result.output
        assert json.loads(result.output) == snapshot_document(workspace / relative)
        assert result.output.startswith('{\n  "version": "2.45"')
    plain = workspace / entry.snapshot_file
    plain.write_bytes(zlib.decompress(plain.read_bytes()))
    assert json.loads(_cat(workspace, entry.id).output) == snapshot_document(plain)


def test_cat_finds_a_step_and_a_saved_snapshot_without_the_history_index(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    ws.record_snapshot("first", force=True)
    saved = HistoryService(ws).save_snapshot("keep")
    workspace = ws.path.parent
    entry = ws.project.history.entries[-1]
    (workspace / "history" / "index.json").unlink()
    for snapshot_id, relative in (
        (entry.id, entry.snapshot_file),
        (saved.id, f"history/saved/{saved.id}.json"),
    ):
        result = _cat(workspace, snapshot_id)
        assert result.exit_code == 0, result.output
        assert json.loads(result.output) == snapshot_document(workspace / relative)


@pytest.mark.parametrize("damage", ["unknown", "a path", "damaged", "missing"])
def test_cat_refuses_a_snapshot_it_cannot_read_in_one_line(tmp_path: Path, damage: str) -> None:
    ws = _workspace(tmp_path)
    ws.record_snapshot("first", force=True)
    entry = ws.project.history.entries[-1]
    snapshot_id = entry.id
    if damage == "unknown":
        snapshot_id = "0" * 12
    elif damage == "a path":
        snapshot_id = entry.snapshot_file
    elif damage == "damaged":
        (ws.path.parent / entry.snapshot_file).write_bytes(b"not a snapshot")
    else:
        (ws.path.parent / entry.snapshot_file).unlink()
    result = _cat(ws.path.parent, snapshot_id)
    assert result.exit_code == 1
    assert result.stderr.startswith(f"Cannot read snapshot {snapshot_id}: ")
    assert result.stderr.count("\n") == 1
    assert result.stdout == ""


@pytest.mark.parametrize("move", ["undo", "preview"])
def test_a_blob_swept_after_the_snapshot_was_read_gets_one_more_read(
    move: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _workspace(tmp_path)
    ws.record_snapshot("base", force=True)
    base = ws.project.history.head_id()
    ws.mutate("before rename", "after rename", lambda p: setattr(p.meta, "name", "Renamed"))
    module = history_manager if move == "undo" else history_service
    real = module.apply_snapshot_to_project
    reads: list[int] = []

    def swept_once(*args, **kwargs):
        reads.append(1)
        if len(reads) == 1:
            raise ObjectUnavailableError("swept")
        real(*args, **kwargs)

    monkeypatch.setattr(module, "apply_snapshot_to_project", swept_once)

    if move == "undo":
        ws.undo()
    else:
        HistoryService(ws).preview_project(entry_id=base, snapshot_id=None)

    assert len(reads) == 2


def test_hydrate_section_reuses_unchanged_transcripts_safely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.models.stored_transcripts import pack_combined, pack_transcript
    from podcast_mcp.models.transcript import (
        CombinedTranscript,
        CombinedUtterance,
    )
    from podcast_mcp.project import transcript_objects as to_mod

    ws = _workspace(tmp_path)
    ws.project.transcript_data.combined = CombinedTranscript(
        utterances=[
            CombinedUtterance(track_id="host", speaker="Host", start=0.0, end=1.0, text="hi")
        ]
    )
    packed = to_mod.pack_section(ws.project.transcript_data)
    objects = to_mod.MemoryObjects(packed.objects)

    # Populate memoize_words on existing per_track[0].
    memo_value = ws.project.transcripts[0].memoize_words("test.memo", lambda: ("cached", 42))
    assert memo_value == ("cached", 42)

    unpack_word_calls = 0
    unpack_combined_calls = 0
    real_unpack_words = to_mod.unpack_words
    real_unpack_combined = to_mod.unpack_combined

    def spy_unpack_words(*args, **kwargs):
        nonlocal unpack_word_calls
        unpack_word_calls += 1
        return real_unpack_words(*args, **kwargs)

    def spy_unpack_combined(*args, **kwargs):
        nonlocal unpack_combined_calls
        unpack_combined_calls += 1
        return real_unpack_combined(*args, **kwargs)

    monkeypatch.setattr(to_mod, "unpack_words", spy_unpack_words)
    monkeypatch.setattr(to_mod, "unpack_combined", spy_unpack_combined)

    stored = json.loads(json.dumps(packed.stored))
    stored["per_track"][0]["user_edited"] = True
    reused = hydrate_section(stored, objects, existing=ws.project.transcript_data)

    assert unpack_word_calls == 0
    assert unpack_combined_calls == 0
    assert reused.per_track[0].user_edited is True
    assert reused.per_track[0].memoize_words("test.memo", lambda: ("recomputed", 0)) == (
        "cached",
        42,
    )
    assert pack_transcript(reused.per_track[0]) == pack_transcript(ws.project.transcripts[0])
    assert reused.combined is not None
    assert pack_combined(reused.combined) == pack_combined(ws.project.transcript_data.combined)

    # List mutations on reused never alias existing.
    orig_len = len(ws.project.transcripts[0].words)
    reused.per_track[0].words.pop()
    assert len(ws.project.transcripts[0].words) == orig_len
    reused.combined.utterances.pop()
    assert len(ws.project.transcript_data.combined.utterances) == 1

    # Missing blob still raises ObjectUnavailableError even when existing matches ref.
    first_sha = stored["per_track"][0]["words_ref"]["sha256"]
    missing_objects = to_mod.MemoryObjects(
        {k: v for k, v in packed.objects.items() if k != first_sha}
    )
    with pytest.raises(ObjectUnavailableError):
        hydrate_section(stored, missing_objects, existing=ws.project.transcript_data)

    # Corrupt bytes under matching ref never reuse and fail unpack validation.
    corrupt_objects = to_mod.MemoryObjects({**packed.objects, first_sha: b"not-json"})
    with pytest.raises(to_mod.StoredWordsError):
        hydrate_section(stored, corrupt_objects, existing=ws.project.transcript_data)
    assert unpack_word_calls == 1


def test_hydrate_section_duplicate_blob_never_aliases_mutable_words(tmp_path: Path) -> None:
    from podcast_mcp.project import transcript_objects as to_mod

    ws = _workspace(tmp_path)
    packed = to_mod.pack_section(ws.project.transcript_data)
    objects = to_mod.MemoryObjects(packed.objects)
    stored = json.loads(json.dumps(packed.stored))
    dup = json.loads(json.dumps(stored["per_track"][0]))
    dup["track_id"] = "guest_copy"
    stored["per_track"].append(dup)

    rehydrated = hydrate_section(stored, objects, existing=ws.project.transcript_data)
    assert len(rehydrated.per_track) == len(stored["per_track"])
    first, second = rehydrated.per_track[0], rehydrated.per_track[-1]
    assert first.words[0] is not second.words[0]
    original_text = second.words[0].text
    first.words[0].text = "MUTATED"
    assert second.words[0].text == original_text


def test_encode_snapshot_round_trip_with_decoders_and_read_snapshot_file(tmp_path: Path) -> None:
    from podcast_mcp.project.snapshot_objects import (
        decode_snapshot,
        decode_whole_snapshot,
        encode_snapshot,
    )

    ws = _workspace(tmp_path)
    snapshot = snapshot_from_project(ws.project)
    raw = b"".join(snapshot_json_chunks(snapshot))
    encoded = encode_snapshot(raw)

    assert not encoded.startswith(b"{")
    assert decode_snapshot(encoded) == raw
    assert decode_whole_snapshot(encoded) == raw

    target = ws.path.parent / "history" / "snapshots" / "roundtrip.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    publish_snapshot(ws.path.parent, target, snapshot)
    loaded = read_snapshot_file(target, ws.path.parent, target.name)
    assert snapshots_equal(loaded, snapshot)
    assert _snapshot_texts(loaded) == _snapshot_texts(snapshot)


def test_hydrate_section_reuses_words_across_cuts_undo_and_redo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.models.stored_transcripts import StoredWordsError, pack_transcript
    from podcast_mcp.project import transcript_objects as to_mod

    ws = _workspace(tmp_path)
    # Start with clean unarchived tracks so undo -> empty archived is tested too.
    ws.project.transcripts[0].archived_words.clear()
    base_section = ws.project.transcript_data.model_copy(deep=True)
    base_packed = to_mod.pack_section(base_section)
    objects = to_mod.MemoryObjects(base_packed.objects)

    # First cut on track 0, leaving track 1 unchanged.
    cut1_section = base_section.model_copy(deep=True)
    t0 = cut1_section.per_track[0]
    t0.archived_words.append(ArchivedTranscriptWord(ordinal=1, word=t0.words.pop(1)))
    cut1_packed = to_mod.pack_section(cut1_section)
    assert (
        cut1_packed.stored["per_track"][0]["words_ref"]
        == base_packed.stored["per_track"][0]["words_ref"]
    )

    # Second (multi-cut) state on track 0.
    cut2_section = cut1_section.model_copy(deep=True)
    t0_2 = cut2_section.per_track[0]
    t0_2.archived_words.append(ArchivedTranscriptWord(ordinal=3, word=t0_2.words.pop(2)))
    t0_2.archived_words.append(ArchivedTranscriptWord(ordinal=4, word=t0_2.words.pop(2)))
    cut2_packed = to_mod.pack_section(cut2_section)
    assert (
        cut2_packed.stored["per_track"][0]["words_ref"]
        == base_packed.stored["per_track"][0]["words_ref"]
    )

    unpack_word_calls = 0
    real_unpack_words = to_mod.unpack_words

    def spy_unpack_words(*args, **kwargs):
        nonlocal unpack_word_calls
        unpack_word_calls += 1
        return real_unpack_words(*args, **kwargs)

    monkeypatch.setattr(to_mod, "unpack_words", spy_unpack_words)

    memo_hits = {"t0": 0, "t1": 0}

    def seed_memos(sec):
        sec.per_track[0].memoize_words(
            "test.memo",
            lambda: memo_hits.__setitem__("t0", memo_hits["t0"] + 1) or ("t0", memo_hits["t0"]),
        )
        sec.per_track[1].memoize_words(
            "test.memo",
            lambda: memo_hits.__setitem__("t1", memo_hits["t1"] + 1) or ("t1", memo_hits["t1"]),
        )

    # 1. Cut from base -> cut1: zero unpack_words calls; t0 memo invalidated, t1 memo kept.
    seed_memos(base_section)
    h_cut1 = hydrate_section(cut1_packed.stored, objects, existing=base_section)
    assert unpack_word_calls == 0
    assert h_cut1.per_track[0].memoize_words("test.memo", lambda: ("recomputed", 99)) == (
        "recomputed",
        99,
    )
    assert h_cut1.per_track[1].memoize_words("test.memo", lambda: ("recomputed", 99)) == ("t1", 1)
    assert pack_transcript(h_cut1.per_track[0]) == pack_transcript(cut1_section.per_track[0])
    assert _word_texts_and_archive(h_cut1.per_track[0]) == _word_texts_and_archive(
        cut1_section.per_track[0]
    )

    # 2. Multi-cut cut1 -> cut2: zero unpack_words calls.
    h_cut2 = hydrate_section(cut2_packed.stored, objects, existing=h_cut1)
    assert unpack_word_calls == 0
    assert _word_texts_and_archive(h_cut2.per_track[0]) == _word_texts_and_archive(
        cut2_section.per_track[0]
    )

    # 3. Undo cut2 -> empty archived (base): zero unpack_words calls.
    h_undone = hydrate_section(base_packed.stored, objects, existing=h_cut2)
    assert unpack_word_calls == 0
    assert h_undone.per_track[0].archived_words == []
    assert _word_texts_and_archive(h_undone.per_track[0]) == _word_texts_and_archive(
        base_section.per_track[0]
    )

    # 4. Redo base -> cut2: zero unpack_words calls.
    h_redone = hydrate_section(cut2_packed.stored, objects, existing=h_undone)
    assert unpack_word_calls == 0
    assert _word_texts_and_archive(h_redone.per_track[0]) == _word_texts_and_archive(
        cut2_section.per_track[0]
    )

    # 5. Invalid/overlapping archived runs still raise StoredWordsError.
    bad_runs = json.loads(json.dumps(cut2_packed.stored))
    bad_runs["per_track"][0]["archived"] = [[0, 0, 2], [1, 1, 2]]
    with pytest.raises(StoredWordsError):
        hydrate_section(bad_runs, objects, existing=h_undone)
    assert unpack_word_calls == 0

    # 6. Duplicate blob with different archived runs never aliases mutable words.
    dup_stored = json.loads(json.dumps(cut1_packed.stored))
    dup_row = json.loads(json.dumps(cut2_packed.stored["per_track"][0]))
    dup_row["track_id"] = "host_dup"
    dup_stored["per_track"].append(dup_row)
    h_dup = hydrate_section(dup_stored, objects, existing=h_undone)
    assert unpack_word_calls == 1
    assert h_dup.per_track[0].words[0] is not h_dup.per_track[-1].words[0]
    orig = h_dup.per_track[-1].words[0].text
    h_dup.per_track[0].words[0].text = "EDITED"
    assert h_dup.per_track[-1].words[0].text == orig


def _word_texts_and_archive(tr) -> tuple[list[str], list[tuple[int, str]]]:
    return ([w.text for w in tr.words], [(e.ordinal, e.word.text) for e in tr.archived_words])


def test_hydrate_section_cross_cut_faults_and_non_contiguous_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.models.stored_transcripts import StoredWordsError, pack_words
    from podcast_mcp.models.transcript import Transcript, TranscriptsSection, TranscriptWord
    from podcast_mcp.project import transcript_objects as to_mod

    ws = _workspace(tmp_path)
    packed = to_mod.pack_section(ws.project.transcript_data)
    first_sha = packed.stored["per_track"][0]["words_ref"]["sha256"]

    # Corrupt blob bytes and missing blob still fail even with cross-cut existing.
    cut_stored = json.loads(json.dumps(packed.stored))
    cut_stored["per_track"][0]["archived"] = []
    missing = to_mod.MemoryObjects({k: v for k, v in packed.objects.items() if k != first_sha})
    with pytest.raises(ObjectUnavailableError):
        hydrate_section(cut_stored, missing, existing=ws.project.transcript_data)
    corrupt = to_mod.MemoryObjects({**packed.objects, first_sha: b"corrupt"})
    with pytest.raises(StoredWordsError):
        hydrate_section(cut_stored, corrupt, existing=ws.project.transcript_data)

    # Non-contiguous existing (gapped/duplicate ordinals where slots is None) falls back cleanly.
    raw_words = [TranscriptWord(text=f"w{i}", start=i, end=i + 0.5) for i in range(4)]
    gapped = Transcript(
        track_id="g",
        words=[raw_words[0], raw_words[2]],
        archived_words=[
            ArchivedTranscriptWord(ordinal=7, word=raw_words[1]),
            ArchivedTranscriptWord(ordinal=7, word=raw_words[3]),
        ],
    )
    gapped_sec = TranscriptsSection(per_track=[gapped])
    gapped_packed = pack_words(gapped.words, gapped.archived_words)
    blob_order = [raw_words[0], raw_words[2], raw_words[1], raw_words[3]]
    stored_target = to_mod.pack_section(
        TranscriptsSection(per_track=[Transcript(track_id="g", words=blob_order)])
    )
    assert stored_target.stored["per_track"][0]["words_ref"] == {
        "sha256": gapped_packed.ref.sha256,
        "count": gapped_packed.ref.count,
    }

    unpack_calls = 0
    real_unpack = to_mod.unpack_words

    def spy_unpack(*args, **kwargs):
        nonlocal unpack_calls
        unpack_calls += 1
        return real_unpack(*args, **kwargs)

    monkeypatch.setattr(to_mod, "unpack_words", spy_unpack)
    hydrated = hydrate_section(
        stored_target.stored,
        to_mod.MemoryObjects(stored_target.objects),
        existing=gapped_sec,
    )
    assert unpack_calls == 1
    assert [w.text for w in hydrated.per_track[0].words] == [w.text for w in blob_order]

    # Displaced slot != ordinal in existing must also fall back to unpack_words rather than scrambling order.
    displaced_stored = json.loads(json.dumps(stored_target.stored))
    displaced_stored["per_track"][0]["archived"] = [[2, 0, 1]]
    displaced_existing = hydrate_section(
        displaced_stored, to_mod.MemoryObjects(stored_target.objects)
    )
    assert unpack_calls == 2
    rehydrated_full = hydrate_section(
        stored_target.stored,
        to_mod.MemoryObjects(stored_target.objects),
        existing=displaced_existing,
    )
    assert unpack_calls == 3
    assert [w.text for w in rehydrated_full.per_track[0].words] == [w.text for w in blob_order]
