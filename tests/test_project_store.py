from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.models.history import HistoryEntry, ProjectHistory
from podcast_mcp.project.history import HistoryManager
from podcast_mcp.project.store import (
    HISTORY_ENTRY_LIMIT,
    ProjectStore,
    history_index_path,
    history_index_to_restore,
    history_snapshot_ids,
    history_snapshots_dir,
    read_history_index,
    rollback_history,
    rollback_own_history,
)


def test_commit_skips_unchanged_history_index_and_repairs_corruption(minimal_project) -> None:
    store = ProjectStore(minimal_project)
    project = store.load()
    store.commit(project)
    index = history_index_path(project)
    before = index.stat().st_mtime_ns
    store.commit(project)
    assert index.stat().st_mtime_ns == before
    index.write_text("{broken", encoding="utf-8")
    store.commit(project)
    assert read_history_index(index) == project.history


def test_load_adopts_history_index_when_only_pipeline_cursor_changed(minimal_project) -> None:
    project = ProjectStore(minimal_project).load()
    HistoryManager(ProjectStore(minimal_project)).record(project, "initial", force=True)
    save_project(project, minimal_project)

    project.render.last_completed_step = "focus_from_transcript"
    project.history = ProjectHistory()
    save_project(project, minimal_project)

    loaded = ProjectStore(minimal_project).load()
    assert loaded.render.last_completed_step == "focus_from_transcript"
    assert [entry.label for entry in loaded.history.entries] == ["initial"]


def test_commit_skips_unchanged_transcript_cache_and_repairs_missing_mirror(
    minimal_project, monkeypatch
) -> None:
    from podcast_mcp.models import Transcript, TranscriptWord

    store = ProjectStore(minimal_project)
    project = store.load()
    project.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="hello", start=0, end=1)])
    ]
    store.commit(project)
    cache = project.transcripts_dir() / "host.json"
    before = cache.stat().st_mtime_ns
    original_read = Path.read_bytes

    def no_cache_read(path):
        if path == cache:
            raise AssertionError("unchanged transcript cache was read")
        return original_read(path)

    with (
        patch(
            "podcast_mcp.models.Transcript.model_dump_json",
            side_effect=AssertionError("serialized"),
        ),
        patch.object(Path, "read_bytes", no_cache_read),
    ):
        store.commit(project)
    assert cache.stat().st_mtime_ns == before
    cache.write_text("{broken", encoding="utf-8")
    store.commit(project)
    assert json.loads(cache.read_text())["words"][0]["text"] == "hello"
    cache.unlink()
    store.commit(project)
    assert cache.is_file()

    original = ProjectStore._write_cache_if_changed

    def fail_once(path, content):
        if path == cache:
            raise OSError("mirror failed")
        return original(path, content)

    project.transcripts[0].words[0].text = "updated"
    monkeypatch.setattr(ProjectStore, "_write_cache_if_changed", staticmethod(fail_once))
    with pytest.raises(OSError, match="mirror failed"):
        store.commit(project)
    monkeypatch.setattr(ProjectStore, "_write_cache_if_changed", staticmethod(original))
    store.commit(project)
    assert json.loads(cache.read_text())["words"][0]["text"] == "updated"


def _two_track_project(minimal_project):
    from podcast_mcp.models import CombinedTranscript, CombinedUtterance, Transcript, TranscriptWord

    store = ProjectStore(minimal_project)
    project = store.load()
    project.transcripts = [
        Transcript(
            track_id=track_id,
            words=[TranscriptWord(text=f"{track_id}{i}", start=i, end=i + 0.5) for i in range(4)],
        )
        for track_id in ("host", "guest")
    ]
    project.transcript_data.combined = CombinedTranscript(
        utterances=[CombinedUtterance(track_id="host", speaker="A", start=0, end=1, text="hi")]
    )
    store.commit(project)
    return store, project


def test_explicit_empty_combined_mirror_is_atomic_and_retryable(minimal_project, monkeypatch):
    from podcast_mcp.models import CombinedTranscript

    store, project = _two_track_project(minimal_project)
    cache = project.transcripts_dir() / "combined.json"
    original = cache.read_bytes()
    from podcast_mcp.project import store as store_module

    atomic_write = store_module.atomic_write

    def fail_combined(path, writer, **kwargs):
        if path == cache:

            def fail_after_write(handle):
                writer(handle)
                raise OSError("combined mirror failed")

            return atomic_write(path, fail_after_write, **kwargs)
        return atomic_write(path, writer, **kwargs)

    project.combined_transcript = CombinedTranscript()
    with monkeypatch.context() as scoped:
        scoped.setattr(store_module, "atomic_write", fail_combined)
        with pytest.raises(OSError, match="combined mirror failed"):
            store.commit(project)
    assert cache.read_bytes() == original
    assert store.load().combined_transcript == CombinedTranscript()

    store.commit(project)
    assert json.loads(cache.read_bytes()) == {"utterances": []}
    project.combined_transcript = None
    store.commit(project)
    assert store.load().combined_transcript is None
    assert json.loads(cache.read_bytes()) == {"utterances": []}


def _cache_stamps(project) -> dict[str, tuple[int, int]]:
    return {
        path.name: (path.stat().st_ino, path.stat().st_mtime_ns)
        for path in project.transcripts_dir().glob("*.json")
    }


def test_commit_rewrites_only_the_cache_file_whose_content_changed(minimal_project) -> None:
    store, project = _two_track_project(minimal_project)
    before = _cache_stamps(project)
    project.transcript_data.per_track[0].words[1].ignored = True
    store.commit(project)
    after = _cache_stamps(project)
    assert [name for name in after if after[name] != before[name]] == ["host.json"]
    assert json.loads((project.transcripts_dir() / "host.json").read_text())["words"][1]["ignored"]

    before = after
    project.transcript_data.per_track[1].language = "de"
    project.transcript_data.combined.utterances[0].text = "changed"
    project.transcript_data.per_track[0].words.append(
        project.transcript_data.per_track[0].words[0].model_copy()
    )
    store.commit(project)
    after = _cache_stamps(project)
    assert sorted(name for name in after if after[name] != before[name]) == [
        "combined.json",
        "guest.json",
        "host.json",
    ]


def test_commit_detects_edit_made_in_place_after_the_cache_was_primed(minimal_project) -> None:
    store, project = _two_track_project(minimal_project)
    word = project.transcript_data.per_track[1].words[2]
    for text in ("one", "two", "three"):
        word.text = text
        store.commit(project)
        assert (
            json.loads((project.transcripts_dir() / "guest.json").read_text())["words"][2]["text"]
            == text
        )
        before = _cache_stamps(project)
        store.commit(project)
        assert _cache_stamps(project) == before


def test_commit_restores_each_externally_damaged_cache_file(minimal_project) -> None:
    import shutil

    store, project = _two_track_project(minimal_project)
    directory = project.transcripts_dir()
    expected = {path.name: path.read_bytes() for path in directory.glob("*.json")}
    (directory / "guest.json").write_text("{}", encoding="utf-8")
    (directory / "combined.json").unlink()
    store.commit(project)
    assert {path.name: path.read_bytes() for path in directory.glob("*.json")} == expected
    shutil.rmtree(directory)
    store.commit(project)
    assert {path.name: path.read_bytes() for path in directory.glob("*.json")} == expected
    (directory / "host.json").write_text("{}", encoding="utf-8")
    ProjectStore(minimal_project).commit(project)
    assert {path.name: path.read_bytes() for path in directory.glob("*.json")} == expected


def test_commit_leaves_stale_cache_files_untouched(minimal_project) -> None:
    store, project = _two_track_project(minimal_project)
    stale = {"guest.json": (project.transcripts_dir() / "guest.json").read_bytes()}
    stale["combined.json"] = (project.transcripts_dir() / "combined.json").read_bytes()
    project.transcript_data.per_track[1].words.clear()
    project.transcript_data.combined = None
    store.commit(project)
    for name, content in stale.items():
        assert (project.transcripts_dir() / name).read_bytes() == content


def test_cache_snapshot_fields_are_immutable_values() -> None:
    from podcast_mcp.models import CombinedUtterance, TranscriptWord

    mutable = (list, dict, set, bytearray)
    for model in (
        TranscriptWord(text="a", start=0, end=1, trimmed_from=(0.0, 1.0)),
        CombinedUtterance(track_id="t", speaker="s", start=0, end=1, text="a"),
    ):
        assert not [k for k, v in model.__dict__.items() if isinstance(v, mutable)]
        for name, field in type(model).model_fields.items():
            assert not any(
                tok in str(field.annotation)
                for tok in (
                    "list",
                    "dict",
                    "set",
                    "BaseModel",
                    "Sequence",
                    "Mapping",
                    "Any",
                    "TypedDict",
                    "deque",
                    "bytearray",
                )
            ), name


def _guest_cache_stamp(project) -> bytes:
    return (project.transcripts_dir() / "guest.json").read_bytes()


def test_commit_sees_nested_value_mutated_in_place(minimal_project) -> None:
    store, project = _two_track_project(minimal_project)
    word = project.transcript_data.per_track[1].words[2]
    word.__dict__["trimmed_from"] = [1.0, 2.0]
    store.commit(project)
    word.__dict__["trimmed_from"][0] = 1.5
    store.commit(project)
    on_disk = json.loads(_guest_cache_stamp(project))
    assert on_disk["words"][2]["trimmed_from"] == [1.5, 2.0]


@pytest.mark.parametrize(
    ("field", "before", "after"),
    [("suppressed", False, 0), ("ignored", False, 0)],
)
def test_commit_rewrites_cache_when_only_the_scalar_type_changes(
    minimal_project, field, before, after
) -> None:
    store, project = _two_track_project(minimal_project)
    host = project.transcript_data.per_track[0]
    host.words[2].__dict__[field] = before
    store.commit(project)
    stale = (project.transcripts_dir() / "host.json").read_bytes()
    project.transcript_data.per_track[1].words.pop()
    host.words[2].__dict__[field] = after
    store.commit(project)
    fresh = host.model_dump_json(indent=2, by_alias=True).encode("utf-8")
    assert (project.transcripts_dir() / "host.json").read_bytes() == fresh
    assert fresh != stale


def test_cache_equality_does_not_tell_negative_zero_from_zero(minimal_project) -> None:
    store, project = _two_track_project(minimal_project)
    word = project.transcript_data.per_track[0].words[0]
    word.__dict__["start"] = 0.0
    store.commit(project)
    stale = (project.transcripts_dir() / "host.json").read_bytes()
    word.__dict__["start"] = -0.0
    store.commit(project)
    assert (project.transcripts_dir() / "host.json").read_bytes() == stale


def test_first_commit_repairs_preexisting_transcript_cache(minimal_project) -> None:
    from podcast_mcp.models import Transcript, TranscriptWord

    store = ProjectStore(minimal_project)
    project = store.load()
    project.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="fresh", start=0, end=1)])
    ]
    cache = project.transcripts_dir() / "host.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text("{stale", encoding="utf-8")
    store.commit(project)
    assert json.loads(cache.read_text())["words"][0]["text"] == "fresh"


def test_commit_prunes_history_after_canonical_replace(minimal_project, monkeypatch) -> None:
    store = ProjectStore(minimal_project)
    project = store.load()
    index = history_index_path(project)
    snapshots = history_snapshots_dir(index)
    snapshots.mkdir(parents=True, exist_ok=True)
    entries = []
    for i in range(HISTORY_ENTRY_LIMIT // 2 + 2):
        for prefix in ("before", "after"):
            entry_id = f"{len(entries):012x}"
            path = snapshots / f"{entry_id}.json"
            path.write_text("{}")
            entries.append(
                HistoryEntry(id=entry_id, label=f"{prefix} edit {i}", snapshot_file=str(path))
            )
    project.history = ProjectHistory(cursor=len(entries) - 1, entries=entries)
    pending = snapshots / "pending-before.json"
    pending.write_text("{}")
    original_save = __import__("podcast_mcp.project.store", fromlist=["save_project"]).save_project

    def fail_save(*args, **kwargs):
        raise OSError("canonical replace failed")

    monkeypatch.setattr("podcast_mcp.project.store.save_project", fail_save)
    with pytest.raises(OSError, match="canonical replace failed"):
        store.commit(project)
    assert len(list(snapshots.glob("*.json"))) == len(entries) + 1
    monkeypatch.setattr("podcast_mcp.project.store.save_project", original_save)
    project.history = ProjectHistory(cursor=len(entries) - 1, entries=entries)
    store.commit(project)
    kept = project.history.entries
    assert len(kept) <= HISTORY_ENTRY_LIMIT
    assert kept[0].label.startswith("before ")
    assert kept[-1].label.startswith("after ")
    assert project.history.cursor == len(kept) - 1
    assert {p.stem for p in snapshots.glob("*.json")} == {
        *(entry.id for entry in kept),
        "pending-before",
    }


def test_history_prune_preserves_redo_tail(minimal_project) -> None:
    store = ProjectStore(minimal_project)
    project = store.load()
    entries = [
        HistoryEntry(id=str(i), label=f"step {i}", snapshot_file=f"history/snapshots/{i}.json")
        for i in range(HISTORY_ENTRY_LIMIT + 20)
    ]
    project.history = ProjectHistory(cursor=5, entries=entries)
    store.commit(project)
    assert project.history.cursor == 0
    assert project.history.entries[0].id == "5"
    assert project.history.entries[-1].id == entries[-1].id
    assert len(project.history.entries) > HISTORY_ENTRY_LIMIT


def test_load_repairs_missing_workspace_dir(tmp_path) -> None:
    ws = tmp_path / "fixture_ws"
    ws.mkdir()
    missing = tmp_path / "does_not_exist_yet"
    project = EpisodeProject.create("portable", str(missing))
    path = save_project(project, ws / "episode.sharecut")
    store = ProjectStore(path)
    loaded = store.load()
    assert loaded.workspace_path() == ws.resolve()


def test_load_project_remaps_stale_absolute_workspace_dir(tmp_path) -> None:
    """Committed machine paths must not stick after load."""
    from podcast_mcp.models import load_project

    ws = tmp_path / "episode_ws"
    ws.mkdir()
    project = EpisodeProject.create("stale", "/Users/someone/elsewhere")
    path = save_project(project, ws / "episode.sharecut")
    # Corrupt the on-disk path the way an old fixture might look.
    text = path.read_text(encoding="utf-8").replace(
        str(ws.resolve()),
        "/Users/someone/elsewhere",
    )
    path.write_text(text, encoding="utf-8")
    loaded = load_project(path)
    assert loaded.workspace_path() == ws.resolve()
    assert "/Users/someone" not in loaded.meta.workspace_dir


def test_rollback_history_restores_the_index_and_drops_only_new_snapshots(tmp_path):
    index_path = tmp_path / "history" / "index.json"
    snaps = history_snapshots_dir(index_path)
    snaps.mkdir(parents=True)
    for entry_id in ("old", "new"):
        (snaps / f"{entry_id}.json").write_text("{}", encoding="utf-8")
    index_path.write_text('{"cursor": 1}', encoding="utf-8")
    assert history_snapshot_ids(index_path) == {"old", "new"}
    rollback_history(index_path, {"cursor": 0}, {"new"})
    assert json.loads(index_path.read_text(encoding="utf-8")) == {"cursor": 0}
    assert history_snapshot_ids(index_path) == {"old"}
    rollback_history(index_path, None, set())
    assert not index_path.exists()


def test_history_snapshot_ids_is_empty_without_a_snapshot_dir(tmp_path):
    assert history_snapshot_ids(tmp_path / "history" / "index.json") == set()


def test_history_pruning_skips_untrusted_snapshot_id_after_commit(minimal_project, caplog) -> None:
    store = ProjectStore(minimal_project)
    project = store.load()
    outside = project.workspace_path().parent / "outside.json"
    outside.write_text('{"keep": true}', encoding="utf-8")
    malicious = "../../../outside"
    ids = [malicious, *(f"{index:012x}" for index in range(HISTORY_ENTRY_LIMIT))]
    project.history = ProjectHistory(
        cursor=len(ids) - 1,
        entries=[
            HistoryEntry(
                id=entry_id, label="edit", snapshot_file=f"history/snapshots/{entry_id}.json"
            )
            for entry_id in ids
        ],
    )

    with caplog.at_level("WARNING"):
        store.commit(project)

    assert outside.read_text(encoding="utf-8") == '{"keep": true}'
    assert "Skipping unsafe pruned history snapshot id" in caplog.text
    assert len(store.load().history.entries) == HISTORY_ENTRY_LIMIT


def test_history_pruning_skips_snapshot_symlink_outside_directory(minimal_project, caplog) -> None:
    store = ProjectStore(minimal_project)
    project = store.load()
    outside = project.workspace_path().parent / "outside.json"
    outside.write_text('{"keep": true}', encoding="utf-8")
    snapshots = history_snapshots_dir(history_index_path(project))
    snapshots.mkdir(parents=True)
    (snapshots / "000000000000.json").symlink_to(outside)
    ids = [f"{index:012x}" for index in range(HISTORY_ENTRY_LIMIT + 1)]
    project.history = ProjectHistory(
        cursor=len(ids) - 1,
        entries=[
            HistoryEntry(
                id=entry_id, label="edit", snapshot_file=f"history/snapshots/{entry_id}.json"
            )
            for entry_id in ids
        ],
    )

    with caplog.at_level("WARNING"):
        store.commit(project)

    assert outside.read_text(encoding="utf-8") == '{"keep": true}'
    assert "Skipping pruned history snapshot outside" in caplog.text


def test_history_pruning_skips_snapshot_directory_symlink_outside_workspace(
    minimal_project, caplog
) -> None:
    store = ProjectStore(minimal_project)
    project = store.load()
    snapshots = history_snapshots_dir(history_index_path(project))
    outside = project.workspace_path().parent / "outside_snapshots"
    outside.mkdir()
    outside_snapshot = outside / "000000000000.json"
    outside_snapshot.write_text('{"keep": true}', encoding="utf-8")
    snapshots.parent.mkdir(parents=True, exist_ok=True)
    snapshots.symlink_to(outside, target_is_directory=True)
    ids = [f"{index:012x}" for index in range(HISTORY_ENTRY_LIMIT + 1)]
    project.history = ProjectHistory(
        cursor=len(ids) - 1,
        entries=[
            HistoryEntry(
                id=entry_id, label="edit", snapshot_file=f"history/snapshots/{entry_id}.json"
            )
            for entry_id in ids
        ],
    )

    with caplog.at_level("WARNING"):
        store.commit(project)

    assert outside_snapshot.read_text(encoding="utf-8") == '{"keep": true}'
    assert "Skipping pruned history snapshots outside project workspace" in caplog.text


def _index(*ids: str) -> dict:
    return {"entries": [{"id": i} for i in ids], "cursor": len(ids) - 1}


def _write_index(index_path, payload) -> None:
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(json.dumps(payload))


def _snapshot(index_path, entry_id: str) -> None:
    snaps = history_snapshots_dir(index_path)
    snaps.mkdir(parents=True, exist_ok=True)
    (snaps / f"{entry_id}.json").write_text("{}")


def test_rollback_own_history_restores_an_index_only_this_call_wrote(tmp_path) -> None:
    index_path = tmp_path / "history" / "index.json"
    before, mine = _index("a"), _index("a", "b")
    _write_index(index_path, mine)
    _snapshot(index_path, "b")
    assert rollback_own_history(index_path, before, [mine], ["b"]) is True
    assert json.loads(index_path.read_text()) == before
    assert history_snapshot_ids(index_path) == set()


def test_rollback_own_history_leaves_another_writers_index_alone(tmp_path) -> None:
    index_path = tmp_path / "history" / "index.json"
    other = _index("a", "b", "c")
    _write_index(index_path, other)
    _snapshot(index_path, "b")
    assert rollback_own_history(index_path, _index("a"), [_index("a", "b")], ["b"]) is False
    assert json.loads(index_path.read_text()) == other
    assert history_snapshot_ids(index_path) == {"b"}


def test_rollback_own_history_drops_orphan_snapshots_when_index_unchanged(tmp_path) -> None:
    index_path = tmp_path / "history" / "index.json"
    before = _index("a")
    _write_index(index_path, before)
    _snapshot(index_path, "b")
    assert rollback_own_history(index_path, before, [], ["b"]) is True
    assert history_snapshot_ids(index_path) == set()
    assert rollback_own_history(index_path, before, [], []) is True
    assert json.loads(index_path.read_text()) == before


def test_history_index_to_restore_missing_and_unreadable(tmp_path, caplog) -> None:
    from podcast_mcp.models.history import ProjectHistory

    index_path = tmp_path / "history" / "index.json"
    fallback = ProjectHistory()
    assert history_index_to_restore(index_path, fallback) is None
    index_path.parent.mkdir(parents=True)
    index_path.write_text("{not json")
    with caplog.at_level("WARNING"):
        assert history_index_to_restore(index_path, fallback) == fallback.model_dump(mode="json")
    assert "Unreadable" in caplog.text


def test_read_history_index_missing_valid_and_corrupt(tmp_path) -> None:
    index_path = tmp_path / "history" / "index.json"
    assert read_history_index(index_path) is None
    index_path.parent.mkdir(parents=True)
    index_path.write_text(json.dumps(ProjectHistory().model_dump(mode="json")))
    assert read_history_index(index_path) == ProjectHistory()
    index_path.write_text("{not json")
    with pytest.raises(ValueError):
        read_history_index(index_path)
    index_path.write_text(json.dumps({"entries": "nope"}))
    with pytest.raises(ValueError):
        read_history_index(index_path)


def test_adopt_history_index_raises_on_a_corrupt_index(tmp_path) -> None:
    project = EpisodeProject.create("p", str(tmp_path))
    path = tmp_path / "episode.sharecut"
    save_project(project, path)
    index_path = history_index_path(project)
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text("{not json")
    with pytest.raises(ValueError):
        ProjectStore(path).adopt_history_index(project)


def test_commit_and_history_record_invalidate_transcript_cache_across_edits(
    minimal_project,
) -> None:
    store, project = _two_track_project(minimal_project)
    history = HistoryManager(store)

    def assert_committed_and_snap_exact(label: str) -> None:
        entry = history.record(project, label, force=True)
        store.commit(project)
        portable = project.model_copy(
            update={"meta": project.meta.model_copy(update={"workspace_dir": "."})}
        )
        assert store.project_path.read_bytes() == portable.model_dump_json(
            indent=2, by_alias=True
        ).encode("utf-8")
        snap_path = project.workspace_path() / entry.snapshot_file
        snap = history._read_snapshot(project, entry)
        assert snap_path.read_bytes() == snap.model_dump_json(indent=2, by_alias=True).encode(
            "utf-8"
        )

    assert_committed_and_snap_exact("initial")
    project.transcripts[0].language = "fr"
    assert_committed_and_snap_exact("lang-change")
    project.transcripts[0].audio_sha256 = "e" * 64
    project.transcripts[0].vocabulary_revision = "vocab-2"
    assert_committed_and_snap_exact("meta-change")
    project.transcripts[0].words[0].text = "bonjour café"
    assert_committed_and_snap_exact("word-change")
