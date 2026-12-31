from __future__ import annotations

import json
import shutil
import threading
import zlib
from pathlib import Path

import filelock
import pytest

from history_helpers import snapshot_document
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.models import (
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    HistoryEntry,
    PipelineRun,
    ReviewMixVersion,
    SocialClipCandidate,
    SourceRecording,
    TimelineComment,
    load_project,
    save_project,
)
from podcast_mcp.models.history import ProjectHistory
from podcast_mcp.models.video import MediaStorage, RemoteCopy
from podcast_mcp.project.history import HistoryManager
from podcast_mcp.project.history import rollback as rollback_mod
from podcast_mcp.project.history.manager import (
    apply_snapshot_to_project,
    snapshot_from_project,
    write_snapshot,
)
from podcast_mcp.project.history.session import run_mutation
from podcast_mcp.project.snapshot_objects import snapshot_json_chunks
from podcast_mcp.project.store import (
    HistoryMatch,
    ProjectStore,
    history_index_path,
    history_snapshot_path,
    match_history_to_project,
    read_history_index,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EpisodeService, HistoryService
from podcast_mcp.util import atomic_file
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.coded_error import CodedValueError


def _run(path, project, *args, **kwargs):
    """``run_mutation`` over a store at ``path``, committing through that store."""
    store = ProjectStore(path)
    return run_mutation(store, project, *args, commit=store.commit, **kwargs)


@pytest.mark.parametrize("writer", ["history_manager", "project_store"])
def test_history_index_is_published_atomically(minimal_project, monkeypatch, writer):
    project = load_project(minimal_project)
    manager = HistoryManager(ProjectStore(minimal_project))
    first = manager.record(project, "initial", force=True)
    save_project(project, minimal_project)

    index_path = project.workspace_path() / "history" / "index.json"
    previous = json.loads(index_path.read_text(encoding="utf-8"))
    replace_started = threading.Event()
    release_replace = threading.Event()
    original_replace = atomic_file.os.replace

    def block_index_replace(source: str | Path, destination: str | Path) -> None:
        if Path(destination) == index_path:
            replace_started.set()
            assert release_replace.wait(timeout=5), "index replacement did not release"
        original_replace(source, destination)

    monkeypatch.setattr(atomic_file.os, "replace", block_index_replace)

    if writer == "history_manager":

        def publish() -> None:
            manager.record(project, "next", force=True)

    else:
        history = ProjectHistory(
            entries=[
                *project.history.entries,
                HistoryEntry(
                    id="next",
                    label="next",
                    snapshot_file=first.snapshot_file,
                ),
            ],
            cursor=1,
        )
        project.history = history
        store = ProjectStore(minimal_project)

        def publish() -> None:
            store._sync_history_index_to_project(project)

    errors: list[BaseException] = []

    def run_publish() -> None:
        try:
            publish()
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=run_publish)
    thread.start()
    try:
        assert replace_started.wait(timeout=5), "index publication did not reach os.replace"

        pending = json.loads(index_path.read_text(encoding="utf-8"))
        assert pending == previous
    finally:
        release_replace.set()
        thread.join(timeout=5)

    assert not thread.is_alive()
    assert not errors

    published = json.loads(index_path.read_text(encoding="utf-8"))
    assert len(published["entries"]) == 2
    if writer == "project_store":
        assert published["entries"][-1]["id"] == "next"
    else:
        assert published["entries"][-1]["label"] == "next"


def test_undo_redo_edit_decisions(minimal_project):
    proj = load_project(minimal_project)
    mgr = HistoryManager(ProjectStore(minimal_project))
    mgr.record(proj, "empty", force=True)
    save_project(proj, minimal_project)

    proj = load_project(minimal_project)
    proj.edit_decisions.append(
        EditDecision(
            id="1",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=0.0,
            end=0.5,
            reason="filler:um",
        )
    )
    mgr.record(proj, "with edit")
    save_project(proj, minimal_project)

    ws = ProjectWorkspace.open(minimal_project)
    status = ws.undo()
    assert status.cursor == 0
    assert len(ws.project.edit_decisions) == 0

    ws = ProjectWorkspace.open(minimal_project)
    status = ws.redo()
    assert status.cursor == 1
    assert len(ws.project.edit_decisions) == 1

    proj = load_project(minimal_project)
    proj.edit_decisions.clear()
    mgr.record(proj, "cleared")
    save_project(proj, minimal_project)

    proj = load_project(minimal_project)
    status = mgr.status(proj)
    assert status.total == 3
    assert status.cursor == 2
    assert not status.can_redo


def test_undo_at_start_raises(minimal_project):
    proj = load_project(minimal_project)
    mgr = HistoryManager(ProjectStore(minimal_project))
    mgr.record(proj, "only", force=True)
    save_project(proj, minimal_project)
    proj = load_project(minimal_project)
    with pytest.raises(ValueError, match="Nothing to undo"):
        mgr.apply_undo(proj)


def test_undo_restores_social_clip_candidates(minimal_project):
    proj = load_project(minimal_project)
    mgr = HistoryManager(ProjectStore(minimal_project))
    mgr.record(proj, "no clips", force=True)
    save_project(proj, minimal_project)

    proj = load_project(minimal_project)
    proj.social_clip_candidates.append(
        SocialClipCandidate(
            id="c1",
            track_id="host",
            start=0.0,
            end=20.0,
            score=0.9,
        )
    )
    mgr.record(proj, "with clip")
    save_project(proj, minimal_project)

    proj = load_project(minimal_project)
    mgr.apply_undo(proj)
    assert proj.social_clip_candidates == []


def test_snapshot_files_persist(minimal_project, tmp_path):
    proj = load_project(minimal_project)
    mgr = HistoryManager(ProjectStore(minimal_project))
    mgr.record(proj, "snap-a", force=True)
    save_project(proj, minimal_project)
    snap_dir = proj.history_dir() / "snapshots"
    assert snap_dir.is_dir()
    assert any(snap_dir.glob("*.json"))


def test_record_skips_unchanged_snapshot(minimal_project):
    proj = load_project(minimal_project)
    mgr = HistoryManager(ProjectStore(minimal_project))
    first = mgr.record(proj, "baseline", force=True)
    save_project(proj, minimal_project)
    proj = load_project(minimal_project)
    second = mgr.record(proj, "baseline again")
    assert second.id == first.id
    assert mgr.status(proj).total == 1


def test_record_skips_progress_cursor_only_change_and_saves_canonical_cursor(minimal_project):
    proj = load_project(minimal_project)
    mgr = HistoryManager(ProjectStore(minimal_project))
    first = mgr.record(proj, "initial", force=True)
    proj.render.last_completed_step = "focus_from_transcript"

    second = mgr.record(proj, "after skipped step")
    assert second.id == first.id
    assert mgr.status(proj).total == 1

    save_project(proj, minimal_project)
    saved = ProjectStore(minimal_project).load()
    assert saved.render.last_completed_step == "focus_from_transcript"
    assert match_history_to_project(saved, saved.history) is HistoryMatch.MATCHES


def test_undo_restores_progress_cursor_captured_with_an_edit(minimal_project):
    proj = load_project(minimal_project)
    mgr = HistoryManager(ProjectStore(minimal_project))
    proj.render.last_completed_step = "before edit"
    mgr.record(proj, "before edit", force=True)
    save_project(proj, minimal_project)

    proj = load_project(minimal_project)
    proj.render.last_completed_step = "after edit"
    proj.comments.append(
        TimelineComment(
            id="edit",
            body="edited",
            author="a",
            created_at="2026-01-01T00:00:00+00:00",
            timeline_start=1.0,
        )
    )
    mgr.record(proj, "after edit")
    save_project(proj, minimal_project)

    restored = load_project(minimal_project)
    mgr.apply_undo(restored)
    assert restored.comments == []
    assert restored.render.last_completed_step == "before edit"

    mgr.apply_redo(restored)
    assert len(restored.comments) == 1
    assert restored.render.last_completed_step == "after edit"


def test_record_truncates_redo_branch(minimal_project):
    proj = load_project(minimal_project)
    mgr = HistoryManager(ProjectStore(minimal_project))
    mgr.record(proj, "v1", force=True)
    save_project(proj, minimal_project)

    proj = load_project(minimal_project)
    proj.edit_decisions.append(
        EditDecision(
            id="1",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=0.0,
            end=0.5,
            reason="cut",
        )
    )
    mgr.record(proj, "v2")
    save_project(proj, minimal_project)

    proj = load_project(minimal_project)
    mgr.apply_undo(proj)
    save_project(proj, minimal_project)

    proj = load_project(minimal_project)
    proj.edit_decisions.append(
        EditDecision(
            id="2",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=1.0,
            end=1.5,
            reason="other",
        )
    )
    mgr.record(proj, "v3")
    save_project(proj, minimal_project)

    proj = load_project(minimal_project)
    status = mgr.status(proj)
    assert status.total == 2
    assert status.cursor == 1
    assert not status.can_redo


def test_redo_at_end_raises(minimal_project):
    proj = load_project(minimal_project)
    mgr = HistoryManager(ProjectStore(minimal_project))
    mgr.record(proj, "only", force=True)
    save_project(proj, minimal_project)
    proj = load_project(minimal_project)
    with pytest.raises(ValueError, match="Nothing to redo"):
        mgr.apply_redo(proj)


def test_goto_history_index(minimal_project):
    proj = load_project(minimal_project)
    mgr = HistoryManager(ProjectStore(minimal_project))
    mgr.record(proj, "start", force=True)
    save_project(proj, minimal_project)

    proj = load_project(minimal_project)
    proj.edit_decisions.append(
        EditDecision(
            id="1",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=0.0,
            end=0.5,
            reason="cut",
        )
    )
    mgr.record(proj, "edited")
    save_project(proj, minimal_project)

    proj = load_project(minimal_project)
    status = mgr.apply_goto(proj, 0)
    assert status.cursor == 0
    assert status.current_label == "start"
    assert len(proj.edit_decisions) == 0


def test_goto_out_of_range(minimal_project):
    proj = load_project(minimal_project)
    mgr = HistoryManager(ProjectStore(minimal_project))
    mgr.record(proj, "only", force=True)
    save_project(proj, minimal_project)
    proj = load_project(minimal_project)
    with pytest.raises(ValueError, match="out of range"):
        mgr.apply_goto(proj, 5)


def test_load_index_from_disk(minimal_project):
    proj = load_project(minimal_project)
    mgr = HistoryManager(ProjectStore(minimal_project))
    mgr.record(proj, "persisted", force=True)
    save_project(proj, minimal_project)

    reloaded = load_project(minimal_project)
    reloaded.history = ProjectHistory()
    entries = mgr.list_entries(reloaded)
    assert len(entries) == 1
    assert entries[0].label == "persisted"


def test_entry_author_and_undone_by_survive_the_index_round_trip(tmp_path):
    index_path = tmp_path / "index.json"
    history = ProjectHistory(
        cursor=1,
        entries=[
            HistoryEntry(id="a" * 12, label="old", snapshot_file="history/snapshots/a.json"),
            HistoryEntry(
                id="b" * 12,
                label="signed",
                snapshot_file="history/snapshots/b.json",
                author="share:abc123",
                undone_by="host",
            ),
        ],
    )
    write_json_atomic(index_path, history.model_dump(mode="json"))

    on_disk = json.loads(index_path.read_text(encoding="utf-8"))["entries"]
    assert [(e["author"], e["undone_by"]) for e in on_disk] == [
        (None, None),
        ("share:abc123", "host"),
    ]
    read = read_history_index(index_path)
    assert read is not None
    assert [(e.label, e.author, e.undone_by) for e in read.entries] == [
        ("old", None, None),
        ("signed", "share:abc123", "host"),
    ]


def test_read_snapshot_invalid_v1_format(minimal_project):
    proj = load_project(minimal_project)
    mgr = HistoryManager(ProjectStore(minimal_project))
    entry = mgr.record(proj, "snap", force=True)
    save_project(proj, minimal_project)

    snap_path = proj.workspace_path() / entry.snapshot_file
    snap_path.write_text(json.dumps({"clips": []}), encoding="utf-8")

    proj = load_project(minimal_project)
    with pytest.raises(ValueError, match="not v2 format"):
        mgr._read_snapshot(
            proj, HistoryEntry(id=entry.id, label="x", snapshot_file=entry.snapshot_file)
        )


def test_status_current_label(minimal_project):
    proj = load_project(minimal_project)
    mgr = HistoryManager(ProjectStore(minimal_project))
    mgr.record(proj, "labeled", force=True)
    save_project(proj, minimal_project)
    proj = load_project(minimal_project)
    status = mgr.status(proj)
    assert status.current_label == "labeled"


def _record_committed(path, label):
    return ProjectWorkspace.open(path).record_snapshot(label, force=True)


def test_record_snapshot_commits_the_entry(minimal_project):
    summary = _record_committed(minimal_project, "via helper")
    proj = load_project(minimal_project)
    assert summary == f"{proj.history.entries[-1].id}: via helper"


def test_status_without_entries(minimal_project):
    proj = load_project(minimal_project)
    mgr = HistoryManager(ProjectStore(minimal_project))
    status = mgr.status(proj)
    assert status.current_label is None
    assert status.cursor == -1


def test_new_project_has_empty_history_object(tmp_path):
    proj = EpisodeProject.create("fresh", str(tmp_path))
    assert proj.history == ProjectHistory()
    assert proj.history.is_empty()
    dumped = proj.model_dump(mode="json", by_alias=True)
    assert dumped["history"] == {"cursor": -1, "entries": [], "snapshots": []}


def test_legacy_null_history_loads_as_empty(minimal_project):
    data = json.loads(minimal_project.read_text(encoding="utf-8"))
    data["history"] = None
    minimal_project.write_text(json.dumps(data), encoding="utf-8")
    proj = load_project(minimal_project)
    assert proj.history == ProjectHistory()
    save_project(proj, minimal_project)
    saved = json.loads(minimal_project.read_text(encoding="utf-8"))
    assert saved["history"] == {"cursor": -1, "entries": [], "snapshots": []}


def test_store_load_prefers_index_over_empty_history(minimal_project):
    proj = load_project(minimal_project)
    HistoryManager(ProjectStore(minimal_project)).record(proj, "indexed", force=True)
    data = json.loads(minimal_project.read_text(encoding="utf-8"))
    data["history"] = {"cursor": -1, "entries": []}
    minimal_project.write_text(json.dumps(data), encoding="utf-8")
    loaded = ProjectStore(minimal_project).load()
    assert [e.label for e in loaded.history.entries] == ["indexed"]


def _comment(body: str) -> TimelineComment:
    return TimelineComment(
        id=body, body=body, author="a", created_at="2026-01-01T00:00:00+00:00", timeline_start=1.0
    )


def _dead_first_commit(path: Path) -> None:
    """What a first commit killed before ``save_project`` leaves on disk (#576).

    ``history/index.json`` and both snapshots are written; episode.sharecut still
    holds the empty history and no comment.
    """
    project = load_project(path)
    mgr = HistoryManager(ProjectStore(path))
    mgr.record(project, "before add comment")
    project.comments = [*project.comments, _comment("crashed")]
    mgr.record(project, "after add comment")


def _not_adopting(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("Not adopting")]


def test_store_load_ignores_an_index_a_dead_commit_left_ahead(minimal_project, caplog):
    _dead_first_commit(minimal_project)
    store = ProjectStore(minimal_project)
    with caplog.at_level("WARNING"):
        loaded = store.load()
    assert loaded.history.is_empty()
    [message] = _not_adopting(caplog)
    assert "a commit that never landed" in message
    assert (
        HistoryManager(ProjectStore(minimal_project)).status(load_project(minimal_project)).total
        == 0
    )
    caplog.clear()
    with caplog.at_level("WARNING"):
        store.commit(loaded)
    assert len(_not_adopting(caplog)) == 1  # one check per commit
    assert read_history_index(history_index_path(loaded)) == ProjectHistory()  # repaired


def test_retry_after_a_dead_first_commit_records_no_phantom_entry(minimal_project):
    _dead_first_commit(minimal_project)
    ws = ProjectWorkspace.open(minimal_project)

    def add(project):
        project.comments = [*project.comments, _comment("retry")]

    ws.mutate("before add comment", "after add comment", add)
    saved = load_project(minimal_project)
    assert [e.label for e in saved.history.entries] == ["before add comment", "after add comment"]
    assert [c.body for c in saved.comments] == ["retry"]
    assert read_history_index(history_index_path(saved)) == saved.history


def _no_lock(_project):
    raise filelock.Timeout("lock")


def test_unlocked_rollback_does_not_adopt_an_index_a_dead_commit_left_ahead(
    minimal_project, monkeypatch, caplog
):
    _dead_first_commit(minimal_project)
    proj = load_project(minimal_project)
    phantom = read_history_index(history_index_path(proj))

    def save_index(_self, _project):
        raise RuntimeError("boom")

    monkeypatch.setattr(HistoryManager, "_save_index", save_index)
    monkeypatch.setattr(rollback_mod, "project_commit_lock", _no_lock)
    with caplog.at_level("WARNING"), pytest.raises(RuntimeError, match="boom"):
        _run(
            minimal_project,
            proj,
            "before add comment",
            "after add comment",
            lambda p: None,
            defaults=load_defaults(),
        )

    assert proj.history.is_empty()
    assert _not_adopting(caplog)
    assert read_history_index(history_index_path(proj)) == phantom  # left for the next commit


@pytest.mark.parametrize("error", [OSError("unreadable"), ValueError("invalid")])
def test_unlocked_rollback_keeps_empty_history_when_the_saved_project_is_unreadable(
    minimal_project, monkeypatch, caplog, error: Exception
):
    _dead_first_commit(minimal_project)
    proj = load_project(minimal_project)
    phantom = read_history_index(history_index_path(proj))

    def save_index(_self, _project):
        raise RuntimeError("boom")

    def unreadable(_path):
        raise error

    monkeypatch.setattr(HistoryManager, "_save_index", save_index)
    monkeypatch.setattr(rollback_mod, "project_commit_lock", _no_lock)
    monkeypatch.setattr(rollback_mod, "load_project", unreadable)
    with caplog.at_level("WARNING"), pytest.raises(RuntimeError, match="boom"):
        _run(
            minimal_project,
            proj,
            "before add comment",
            "after add comment",
            lambda p: None,
            defaults=load_defaults(),
        )

    assert proj.history.is_empty()
    assert any(
        r.getMessage().startswith("Could not read the saved project to check")
        for r in caplog.records
    )
    # checkpoint + record each adopt once; the rollback fallback returns before a third
    # history_index_adoptable check, unlike the sibling test where load_project succeeds.
    assert len(_not_adopting(caplog)) == 2
    assert read_history_index(history_index_path(proj)) == phantom  # left for the next commit


def test_failed_first_mutation_keeps_an_index_another_writer_committed(minimal_project):
    proj = load_project(minimal_project)

    def other_writer_commits_then_fail(_p):
        _record_committed(minimal_project, "other writer")
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        _run(
            minimal_project,
            proj,
            "before",
            "after",
            other_writer_commits_then_fail,
            defaults=load_defaults(),
        )

    assert proj.history == load_project(minimal_project).history
    assert proj.history.entries[-1].label == "other writer"


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        ("missing", "snapshot is missing or unreadable"),
        ("corrupt", "snapshot is missing or unreadable"),
        ("no_cursor", "no current entry"),
    ],
)
def test_store_load_does_not_adopt_an_index_without_a_readable_current_snapshot(
    minimal_project, caplog, damage, reason
):
    proj = load_project(minimal_project)
    entry = HistoryManager(ProjectStore(minimal_project)).record(proj, "indexed", force=True)
    index_path = history_index_path(proj)
    snapshot = history_snapshot_path(index_path, entry.id)
    if damage == "missing":
        snapshot.unlink()
    elif damage == "corrupt":
        snapshot.write_text("{broken", encoding="utf-8")
    else:
        write_json_atomic(index_path, {**proj.history.model_dump(mode="json"), "cursor": -1})
    with caplog.at_level("WARNING"):
        loaded = ProjectStore(minimal_project).load()
    assert loaded.history.is_empty()
    [message] = _not_adopting(caplog)
    assert reason in message
    assert "never landed" not in message


@pytest.mark.parametrize("fixture", ["synthetic_bleed_60s", "ami_bleed_60s"])
def test_a_saved_snapshot_matches_the_project_it_came_from(tmp_path, fixture):
    """Every editable field survives the snapshot file's JSON round trip (#589)."""
    source = Path(__file__).parent / "fixtures" / fixture / "episode.sharecut"
    shutil.copy(source, tmp_path / "episode.sharecut")
    shutil.copytree(source.parent / "objects", tmp_path / "objects")
    project = load_project(tmp_path / "episode.sharecut")
    rel = write_snapshot(project, snapshot_from_project(project), "roundtrip")
    history = ProjectHistory(
        cursor=0, entries=[HistoryEntry(id="roundtrip", label="x", snapshot_file=rel)]
    )
    assert match_history_to_project(project, history) is HistoryMatch.MATCHES
    project.comments = [*project.comments, _comment("changed")]
    assert match_history_to_project(project, history) is HistoryMatch.STATE_DIFFERS


def test_snapshot_file_uses_the_shared_layout(minimal_project):
    proj = load_project(minimal_project)
    entry = HistoryManager(ProjectStore(minimal_project)).record(proj, "snap", force=True)
    assert entry.snapshot_file == f"history/snapshots/{entry.id}.json"
    assert history_snapshot_path(history_index_path(proj), entry.id).is_file()


def test_record_snapshot_rolls_back_when_the_commit_fails(minimal_project, monkeypatch):
    import json

    from podcast_mcp.models import load_project
    from podcast_mcp.project.store import ProjectStore, history_index_path, history_snapshot_ids

    _record_committed(minimal_project, "initial")
    index_path = history_index_path(load_project(minimal_project))
    index_before = json.loads(index_path.read_text())
    ids_before = history_snapshot_ids(index_path)

    def commit(self, project):
        raise RuntimeError("boom")

    monkeypatch.setattr(ProjectStore, "commit", commit)
    with pytest.raises(RuntimeError, match="boom"):
        _record_committed(minimal_project, "manual")
    assert json.loads(index_path.read_text()) == index_before
    assert history_snapshot_ids(index_path) == ids_before


def test_record_snapshot_rolls_back_when_the_index_write_fails(minimal_project, monkeypatch):
    import json

    from podcast_mcp.models import load_project
    from podcast_mcp.project.store import history_index_path, history_snapshot_ids

    _record_committed(minimal_project, "initial")
    index_path = history_index_path(load_project(minimal_project))
    index_before = json.loads(index_path.read_text())
    ids_before = history_snapshot_ids(index_path)

    def save_index(self, project):
        raise RuntimeError("boom")

    monkeypatch.setattr(HistoryManager, "_save_index", save_index)
    with pytest.raises(RuntimeError, match="boom"):
        _record_committed(minimal_project, "manual")
    assert json.loads(index_path.read_text()) == index_before
    assert history_snapshot_ids(index_path) == ids_before


def test_write_snapshot_round_trips_through_read(minimal_project):
    proj = load_project(minimal_project)
    rel = write_snapshot(proj, snapshot_from_project(proj), "shared-writer")
    assert rel == "history/snapshots/shared-writer.json"
    entry = HistoryEntry(id="shared-writer", label="snap", snapshot_file=rel)
    restored = HistoryManager(ProjectStore(minimal_project))._read_snapshot(proj, entry)
    assert restored.model_dump() == snapshot_from_project(proj).model_dump()


def _review_comment(comment_id: str) -> TimelineComment:
    return TimelineComment(
        id=comment_id,
        body="a note",
        author="guest",
        created_at="2026-01-01T00:00:00Z",
        timeline_start=1.0,
    )


def _version(version_id: str) -> ReviewMixVersion:
    return ReviewMixVersion(
        id=version_id,
        label="v1",
        created_at="2026-01-01T00:00:00Z",
        audio_relpath=f"artifacts/review/{version_id}/mix.wav",
    )


def _history_with_a_publish_step(
    project_path: Path, *, edit_after_publish: bool = True
) -> HistoryManager:
    """The old publish saved its after entry when its before matched the preceding edit."""
    mgr = HistoryManager(ProjectStore(project_path))
    proj = load_project(project_path)
    mgr.record(proj, "start")
    proj.review.comments = [_review_comment("c1")]
    mgr.record(proj, "after add first comment")
    mgr.record(proj, "before publish review version")
    proj.review.versions = [_version("ver-1")]
    proj.review.active_version_id = "ver-1"
    mgr.record(proj, "after publish review version", force=True)
    if edit_after_publish:
        proj.review.comments.append(_review_comment("c2"))
        mgr.record(proj, "after add second comment")
    save_project(proj, project_path)
    return mgr


def _review_state(project: EpisodeProject) -> tuple[list[str], str | None, list[str]]:
    return (
        [v.id for v in project.review.versions],
        project.review.active_version_id,
        [c.id for c in project.review.comments],
    )


def test_undo_and_redo_keep_the_review_versions_and_follow_the_comments(minimal_project):
    _history_with_a_publish_step(minimal_project)
    ws = ProjectWorkspace.open(minimal_project)

    ws.undo(expected_head_id=ws.project.history.head_id())
    assert _review_state(load_project(minimal_project)) == (["ver-1"], "ver-1", ["c1"])
    ws.undo(expected_head_id=ws.project.history.head_id())
    assert _review_state(load_project(minimal_project)) == (["ver-1"], "ver-1", [])
    ws.redo(expected_head_id=ws.project.history.head_id())
    assert _review_state(load_project(minimal_project)) == (["ver-1"], "ver-1", ["c1"])
    ws.redo(expected_head_id=ws.project.history.head_id())
    assert _review_state(load_project(minimal_project)) == (["ver-1"], "ver-1", ["c1", "c2"])


def test_a_publish_label_with_an_edit_still_undoes_and_redoes(minimal_project):
    project = load_project(minimal_project)
    mgr = HistoryManager(ProjectStore(minimal_project))
    mgr.record(project, "before publish review version")
    project.review.versions = [_version("ver-1")]
    project.review.active_version_id = "ver-1"
    project.review.comments = [_review_comment("c1")]
    mgr.record(project, "after publish review version")
    save_project(project, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)

    assert ws.undo().current_label == "before publish review version"
    assert _review_state(ws.project) == (["ver-1"], "ver-1", [])
    assert ws.redo().current_label == "after publish review version"
    assert _review_state(ws.project) == (["ver-1"], "ver-1", ["c1"])


def test_legacy_undo_and_redo_with_only_the_publication_after_an_edit(minimal_project):
    _history_with_a_publish_step(minimal_project, edit_after_publish=False)
    ws = ProjectWorkspace.open(minimal_project)

    assert ws.undo().cursor == 0
    assert _review_state(ws.project) == (["ver-1"], "ver-1", [])
    redone = ws.redo()
    assert redone.cursor == 1
    assert not redone.can_redo
    with pytest.raises(CodedValueError) as refused:
        ws.redo(expected_head_id=redone.head_id)
    assert refused.value.code == "nothing_to_redo"
    assert load_project(minimal_project).history.head_id() == redone.head_id


def test_an_unreadable_legacy_publication_is_not_skipped(minimal_project):
    _history_with_a_publish_step(minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    entry = ws.project.history.entries[2]
    at_first_edit = ws.goto(1)
    (ws.project.workspace_path() / entry.snapshot_file).unlink()
    before = minimal_project.read_bytes()

    with pytest.raises(CodedValueError) as refused:
        ws.redo(expected_head_id=at_first_edit.head_id)
    assert refused.value.code == "history_step_missing"
    assert ws.project.history.head_id() == at_first_edit.head_id
    assert minimal_project.read_bytes() == before


def test_goto_keeps_the_review_versions_and_follows_the_comments(minimal_project):
    mgr = _history_with_a_publish_step(minimal_project)

    proj = load_project(minimal_project)
    mgr.apply_goto(proj, 0)
    assert _review_state(proj) == (["ver-1"], "ver-1", [])
    mgr.apply_goto(proj, 2)
    assert _review_state(proj) == (["ver-1"], "ver-1", ["c1"])
    assert proj.history.entries[proj.history.cursor].label == "after publish review version"
    mgr.apply_goto(proj, 3)
    assert _review_state(proj) == (["ver-1"], "ver-1", ["c1", "c2"])


def test_a_history_move_keeps_the_versions_whatever_shape_the_snapshot_holds(minimal_project):
    mgr = HistoryManager(ProjectStore(minimal_project))
    proj = load_project(minimal_project)
    old = snapshot_from_project(proj)
    old.review = {"comments": [], "versions": [{"unknown": "shape"}], "active_version_id": 7}
    mgr.record(proj, "older shape", force=True, snapshot=old)
    proj.review.versions = [_version("ver-1")]
    proj.review.active_version_id = "ver-1"
    mgr.record(proj, "with a version", force=True)
    save_project(proj, minimal_project)

    proj = load_project(minimal_project)
    mgr.apply_undo(proj)
    assert _review_state(proj) == (["ver-1"], "ver-1", [])


def test_restoring_after_a_failed_commit_brings_the_whole_review_section_back(minimal_project):
    proj = load_project(minimal_project)
    proj.review.versions = [_version("ver-1")]
    proj.review.active_version_id = "ver-1"
    snap = snapshot_from_project(proj)
    proj.review.versions = []
    proj.review.active_version_id = None

    apply_snapshot_to_project(proj, snap)

    assert _review_state(proj) == (["ver-1"], "ver-1", [])


def test_nothing_to_undo_and_nothing_to_redo_are_coded_refusals(minimal_project):
    mgr = HistoryManager(ProjectStore(minimal_project))
    proj = load_project(minimal_project)
    mgr.record(proj, "only", force=True)
    save_project(proj, minimal_project)
    proj = load_project(minimal_project)

    with pytest.raises(CodedValueError, match="Nothing to undo") as undo:
        mgr.apply_undo(proj)
    with pytest.raises(CodedValueError, match="Nothing to redo") as redo:
        mgr.apply_redo(proj)

    assert undo.value.code == "nothing_to_undo"
    assert redo.value.code == "nothing_to_redo"


def test_a_refused_undo_leaves_the_cursor_where_it_was(minimal_project):
    mgr = HistoryManager(ProjectStore(minimal_project))
    proj = load_project(minimal_project)
    mgr.record(proj, "start", force=True)
    mgr.record(proj, "render", force=True, operation="render_preview")
    save_project(proj, minimal_project)
    proj = load_project(minimal_project)
    assert proj.history.cursor == 1

    with pytest.raises(ValueError, match="Nothing to undo"):
        mgr.apply_undo(proj)

    assert proj.history.cursor == 1


def test_a_refused_redo_leaves_the_cursor_where_it_was(minimal_project):
    mgr = HistoryManager(ProjectStore(minimal_project))
    proj = load_project(minimal_project)
    mgr.record(proj, "start", force=True)
    mgr.record(proj, "edit", force=True)
    save_project(proj, minimal_project)
    proj = load_project(minimal_project)
    assert proj.history.cursor == 1

    with pytest.raises(ValueError, match="Nothing to redo"):
        mgr.apply_redo(proj)

    assert proj.history.cursor == 1


def test_history_snapshot_cache_invalidates_on_disk_modify_corrupt_and_delete(minimal_project):
    from datetime import UTC, datetime

    from podcast_mcp.models.history import ProjectStateSnapshot
    from podcast_mcp.project.store import (
        read_history_snapshot,
        snapshots_equal,
    )

    store = ProjectStore(minimal_project)
    mgr = HistoryManager(store)
    proj = load_project(minimal_project)
    entry = mgr.record(proj, "initial", force=True)
    save_project(proj, minimal_project)
    snap_path = history_snapshot_path(history_index_path(proj), entry.id)

    # Warm match hits cache and agrees with project.
    assert match_history_to_project(proj, proj.history) is HistoryMatch.MATCHES
    assert read_history_snapshot(proj, entry).meta["name"] == proj.name

    # Out-of-band modification of the snapshot file invalidates cache -> STATE_DIFFERS.
    disk_data = snapshot_document(snap_path)
    disk_data["meta"]["name"] = "tampered-on-disk"
    write_json_atomic(snap_path, disk_data)
    assert match_history_to_project(proj, proj.history) is HistoryMatch.STATE_DIFFERS

    # Out-of-band corruption invalidates cache -> SNAPSHOT_UNREADABLE.
    snap_path.write_text("{not valid json", encoding="utf-8")
    assert match_history_to_project(proj, proj.history) is HistoryMatch.SNAPSHOT_UNREADABLE

    # Re-populate cache with a valid snapshot, then delete -> SNAPSHOT_UNREADABLE.
    write_snapshot(proj, snapshot_from_project(proj), entry.id)
    assert match_history_to_project(proj, proj.history) is HistoryMatch.MATCHES
    snap_path.unlink()
    assert match_history_to_project(proj, proj.history) is HistoryMatch.SNAPSHOT_UNREADABLE

    # Manually constructed snapshots with Python types (datetime/tuple) still compare equal to JSON.
    ts = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)
    py_snap = ProjectStateSnapshot(timeline={"ts": ts, "pair": (1, 2)})
    json_snap = ProjectStateSnapshot.model_validate(json.loads(py_snap.model_dump_json()))
    assert snapshots_equal(py_snap, json_snap) is True


def test_write_snapshot_bit_for_bit_parity_and_invalidation(tmp_path):
    from datetime import UTC, datetime

    from podcast_mcp.models.clip_timing import ClipTiming, QuietSpan, TimingStep
    from podcast_mcp.models.history import ProjectStateSnapshot
    from podcast_mcp.models.timeline import (
        Clip,
        ClipBleedRestore,
        ClipJoinMode,
        ClipMuteRegion,
        FadeCurve,
        MediaAsset,
        SegmentRef,
        SourceSpan,
        Track,
    )
    from podcast_mcp.models.transcript import (
        ArchivedTranscriptWord,
        CombinedTranscript,
        CombinedUtterance,
        Transcript,
        TranscriptWord,
    )

    project = EpisodeProject.create("Snapshot Café 🎙️", str(tmp_path))
    project.tracks = [Track(id="host", label="Host", media=MediaAsset(path="raw/host.wav"))]
    project.timeline.join_fade_max_ms = 35
    project.clips = [
        Clip(id="c0", track_id="host", source_start=0.0, source_end=4.0, timeline_start=0.0),
        Clip.model_validate(
            {
                "id": "c1",
                "track_id": "host",
                "source_start": 4.0,
                "source_end": 8.0,
                "timeline_start": 4.0,
                "bleed_restore": None,
            }
        ),
        Clip(
            id="c2",
            track_id="host",
            source_start=8.0,
            source_end=14.0,
            timeline_start=8.0,
            gain_db=-2.0,
            fade_in_curve=FadeCurve.EQUAL_POWER,
            fade_out_curve=FadeCurve.S,
            join_in_mode=ClipJoinMode.CROSSFADE,
            mute_regions=[ClipMuteRegion(start_s=9.0, end_s=9.5)],
            bleed_restore=ClipBleedRestore(
                source_sha256="a" * 64, regions=[SourceSpan(start_s=10.0, end_s=10.5)]
            ),
            timing=ClipTiming(
                steps=[
                    TimingStep(
                        at=11.0,
                        delta_sec=-0.1,
                        quiet=QuietSpan(start_s=10.8, end_s=11.3),
                    )
                ]
            ),
            segment_ref=SegmentRef(segment_id="seg", version=1, content_sha256="d" * 64),
        ),
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            language="en",
            vocabulary_revision="rev1",
            words=[TranscriptWord(text="café 日本語", start=0.0, end=0.5, trimmed_from=(0.0, 0.6))],
            archived_words=[
                ArchivedTranscriptWord(
                    ordinal=1, word=TranscriptWord(text="old", start=0.5, end=0.6)
                )
            ],
        )
    ]
    project.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(track_id="host", speaker="Host", start=0.0, end=0.5, text="café")
        ]
    )

    # Cold + warm write_snapshot write the compact stored form, version first.
    for entry_id in ("cold00000001", "warm00000002"):
        snap = snapshot_from_project(project)
        rel = write_snapshot(project, snap, entry_id)
        assert zlib.decompress((tmp_path / rel).read_bytes()) == b"".join(
            snapshot_json_chunks(snap)
        )
        assert zlib.decompress((tmp_path / rel).read_bytes()).startswith(b'{"version":"2.45",')

    # Snapshot taken BEFORE mutating transcript still writes the pre-mutation state.
    snap_before = snapshot_from_project(project)
    project.transcripts[0].words[0].text = "after-word"
    project.transcripts[0].language = "de"
    rel_before = write_snapshot(project, snap_before, "before000003")
    assert zlib.decompress((tmp_path / rel_before).read_bytes()) == b"".join(
        snapshot_json_chunks(snap_before)
    )
    assert (
        snapshot_document(tmp_path / rel_before)["transcripts"]["per_track"][0]["language"] == "en"
    )

    # Mutating a snapshot dict's scalar metadata is written as it stands.
    snap_mutated = snapshot_from_project(project)
    snap_mutated.transcripts["per_track"][0]["language"] = "ja"
    rel_mut = write_snapshot(project, snap_mutated, "mut000000004")
    assert zlib.decompress((tmp_path / rel_mut).read_bytes()) == b"".join(
        snapshot_json_chunks(snap_mutated)
    )
    assert snapshot_document(tmp_path / rel_mut)["transcripts"]["per_track"][0]["language"] == "ja"

    # Non-normalized manual snapshot with Python types still falls back cleanly.
    ts = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)
    manual = ProjectStateSnapshot(timeline={"ts": ts, "pair": (1, 2)})
    rel_manual = write_snapshot(project, manual, "manual000005")
    assert snapshot_document(tmp_path / rel_manual)["timeline"] == {
        "ts": "2026-05-01T12:00:00Z",
        "pair": [1, 2],
    }


def test_track_proxy_cache_excluded_from_history_match_and_restore(minimal_project):
    from podcast_mcp.models.timeline import Track, TrackProxy
    from podcast_mcp.project.store import snapshots_equal
    from podcast_mcp.services.app import ProjectWorkspace

    ws = ProjectWorkspace.open(minimal_project)
    ws.project.timeline.tracks = [Track(id="host", label="Host")]
    ws.save()
    ws.mutate(
        "before edit",
        "after edit",
        lambda p: setattr(p.timeline.tracks[0], "fader_db", -3.0),
    )
    assert len(ws.project.history.entries) == 2
    assert match_history_to_project(ws.project, ws.project.history) is HistoryMatch.MATCHES

    before_snap = snapshot_from_project(ws.project)
    ws.project.timeline.tracks[0].proxy = TrackProxy(
        hash="a" * 64,
        chunk_count=1,
        duration_sec=1.0,
    )
    ws.save()
    after_snap = snapshot_from_project(ws.project)
    assert snapshots_equal(before_snap, after_snap) is True
    assert match_history_to_project(ws.project, ws.project.history) is HistoryMatch.MATCHES

    # A subsequent mutation records only one new step, never a spurious extra "before" entry.
    ws.mutate(
        "before second edit",
        "after second edit",
        lambda p: setattr(p.timeline.tracks[0], "fader_db", -6.0),
    )
    assert [e.label for e in ws.project.history.entries] == [
        "before edit",
        "after edit",
        "after second edit",
    ]

    # Object-store upload metadata remains tracked as a snapshot change.
    uploaded = before_snap.model_copy(deep=True)
    uploaded.timeline["tracks"][0]["proxy"] = TrackProxy(
        hash="a" * 64,
        chunk_count=1,
        duration_sec=1.0,
        object_store_prefix="proxies/host",
        object_store_uploaded_at="2026-12-13T00:00:00Z",
    ).model_dump(mode="json")
    assert snapshots_equal(after_snap, uploaded) is False


def test_undo_and_redo_leave_pipeline_run_logs_alone(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    ws.mutate("before edit", "after edit", lambda p: setattr(p, "name", "edited"))

    def log_a_run(project):
        project.pipeline_runs = [PipelineRun(id="run-1", started_at="2026-01-01T00:00:00Z")]

    ws.mutate("before run", "after run", log_a_run)
    HistoryService(ws).undo()

    assert load_project(minimal_project).name != "edited"
    assert [run.id for run in load_project(minimal_project).pipeline_runs] == ["run-1"]
    HistoryService(ws).redo()
    assert [run.id for run in load_project(minimal_project).pipeline_runs] == ["run-1"]


def test_a_removed_track_step_records_the_name_of_the_track(minimal_project, sample_wav):
    episode = EpisodeService(ProjectWorkspace.open(minimal_project))
    episode.add_track("guest", str(sample_wav), label="Guest")

    episode.remove_track("guest")

    assert load_project(minimal_project).history.entries[-1].asked["track_label"] == "Guest"


def test_a_row_with_a_bucket_copy_that_the_step_lacks_is_not_an_edit(
    minimal_project: Path,
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    ws.record_snapshot("base", force=True)
    before = ws.project.history.head_id()
    remote = RemoteCopy(
        profile="mine",
        key="raw/carried.wav",
        sha256="0" * 64,
        size_bytes=1,
        verified_at="2026-01-01T00:00:00+00:00",
    )
    ws.project.sources.append(
        SourceRecording(
            id="carried",
            path="raw/carried.wav",
            storage=MediaStorage(mode="copy", remote=remote),
        )
    )

    head = HistoryManager(ws._store).record(ws.project, "should-noop")

    assert head.id == before
