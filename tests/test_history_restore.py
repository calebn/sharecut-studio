from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from podcast_mcp.models import Clip, EpisodeProject, Track, TrackRole, load_project
from podcast_mcp.project.history import StaleHistoryError
from podcast_mcp.project.history.manager import SNAPSHOT_UNDELETE_WINDOW, HistoryManager
from podcast_mcp.project.store import (
    ProjectStore,
    WriteGrantKind,
    history_index_path,
    saved_snapshot_path,
    write_grant,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import CommentService, HistoryService, TimelineService
from podcast_mcp.services.document_sync import submit_host_history_command
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.export_marker import merge_base_in_progress, merge_base_marker


@pytest.fixture(autouse=True)
def _dispatcher_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _chapter(project: Path, title: str) -> None:
    at_time = float(len(load_project(project).chapters) + 1)
    TimelineService(ProjectWorkspace.open(project)).add_chapter(at_time, title)


def _titles(project: Path) -> list[str]:
    return [chapter.title for chapter in load_project(project).chapters]


def _head(project: Path) -> str:
    return load_project(project).history.head_id()


def _go_back(project: Path, target: dict[str, str], head: str | None = None) -> dict:
    return submit_host_history_command(
        project,
        "RestoreHistory",
        {"target": target, "expected_head_id": head or _head(project)},
    )


def _service(project: Path) -> HistoryService:
    return HistoryService(ProjectWorkspace.open(project))


def test_go_back_is_one_new_undoable_step(minimal_project: Path) -> None:
    _chapter(minimal_project, "Intro")
    point = _head(minimal_project)
    _chapter(minimal_project, "Outro")
    entries_before = len(load_project(minimal_project).history.entries)

    result = _go_back(minimal_project, {"entry_id": point})

    assert _titles(minimal_project) == ["Intro"]
    assert result["can_undo"] is True
    assert result["can_redo"] is False
    assert result["cleared_undone"] == 0
    assert result["to_label"]
    history = load_project(minimal_project).history
    assert len(history.entries) == entries_before + 1
    last = history.entries[-1]
    assert (last.label, last.operation) == ("after go back", "restore_history")
    assert last.params["to_entry_id"] == point
    assert last.params["cleared_undone"] == 0

    _service(minimal_project).undo()
    assert _titles(minimal_project) == ["Intro", "Outro"]
    _service(minimal_project).redo()
    assert _titles(minimal_project) == ["Intro"]


def test_go_back_clears_undone_steps_and_counts_them(minimal_project: Path) -> None:
    _chapter(minimal_project, "Intro")
    point = _head(minimal_project)
    _chapter(minimal_project, "Middle")
    _chapter(minimal_project, "Outro")
    _service(minimal_project).undo()
    undone = _service(minimal_project)._mgr.undone_steps(load_project(minimal_project))
    assert undone == 1

    result = _go_back(minimal_project, {"entry_id": point})

    assert result["cleared_undone"] == undone
    assert result["can_redo"] is False
    assert _titles(minimal_project) == ["Intro"]


def test_go_back_takes_comments_from_that_point_and_undo_returns_them(
    minimal_project: Path,
) -> None:
    _chapter(minimal_project, "Intro")
    point = _head(minimal_project)
    CommentService(ProjectWorkspace.open(minimal_project)).add(
        body="Tighten this", author="host", timeline_start=1.0
    )
    preview = _service(minimal_project).preview(entry_id=point, snapshot_id=None)
    assert preview.comments_removed == 1
    assert preview.already_here is False
    assert preview.summary

    _go_back(minimal_project, {"entry_id": point})
    assert load_project(minimal_project).review.comments == []

    _service(minimal_project).undo()
    assert [c.body for c in load_project(minimal_project).review.comments] == ["Tighten this"]


def test_a_stale_head_refuses_and_changes_nothing(minimal_project: Path) -> None:
    _chapter(minimal_project, "Intro")
    point = _head(minimal_project)
    stale = _head(minimal_project)
    _chapter(minimal_project, "Outro")
    before = minimal_project.read_bytes()

    with pytest.raises(StaleHistoryError) as refused:
        _go_back(minimal_project, {"entry_id": point}, head=stale)

    assert refused.value.code == "history_stale"
    assert "go back" in str(refused.value)
    assert minimal_project.read_bytes() == before


def test_a_pipeline_run_refuses_go_back(minimal_project: Path) -> None:
    _chapter(minimal_project, "Intro")
    point = _head(minimal_project)
    _chapter(minimal_project, "Outro")

    with merge_base_marker(load_project(minimal_project)):
        with pytest.raises(CodedValueError) as refused:
            _go_back(minimal_project, {"entry_id": point})

    assert refused.value.code == "history_job_running"
    assert str(refused.value) == "Wait for the pipeline run or export to finish, then go back."
    assert _titles(minimal_project) == ["Intro", "Outro"]


def test_going_back_to_the_current_state_refuses(minimal_project: Path) -> None:
    _chapter(minimal_project, "Intro")
    here = _head(minimal_project)
    assert _service(minimal_project).preview(entry_id=here, snapshot_id=None).already_here

    with pytest.raises(CodedValueError) as refused:
        _go_back(minimal_project, {"entry_id": here})

    assert refused.value.code == "history_already_here"
    assert str(refused.value) == "The project already matches this point."


def test_an_unknown_entry_refuses(minimal_project: Path) -> None:
    _chapter(minimal_project, "Intro")
    with pytest.raises(CodedError) as refused:
        _go_back(minimal_project, {"entry_id": "missing"})
    assert refused.value.code == "history_entry_not_found"


def test_a_snapshot_saves_the_current_state_and_adds_no_step(minimal_project: Path) -> None:
    _chapter(minimal_project, "Intro")
    entries = len(load_project(minimal_project).history.entries)

    saved = submit_host_history_command(
        minimal_project, "SaveSnapshot", {"name": "  Before   the cuts "}
    )

    assert saved["name"] == "Before the cuts"
    assert saved["entry_id"] == _head(minimal_project)
    history = load_project(minimal_project).history
    assert len(history.entries) == entries
    assert [s.name for s in history.snapshots] == ["Before the cuts"]
    assert saved_snapshot_path(
        history_index_path(load_project(minimal_project)), saved["id"]
    ).exists()

    _chapter(minimal_project, "Outro")
    result = _go_back(minimal_project, {"snapshot_id": saved["id"]})
    assert _titles(minimal_project) == ["Intro"]
    assert result["to_label"] == 'snapshot "Before the cuts"'
    assert load_project(minimal_project).history.entries[-1].params["snapshot_id"] == saved["id"]


def test_snapshot_names_are_unique_ignoring_case(minimal_project: Path) -> None:
    _service(minimal_project).save_snapshot("Before the cuts")

    with pytest.raises(CodedValueError) as taken:
        _service(minimal_project).save_snapshot("before THE cuts")
    assert taken.value.code == "snapshot_name_taken"

    with pytest.raises(CodedValueError) as blank:
        _service(minimal_project).save_snapshot("   ")
    assert blank.value.code == "snapshot_name_invalid"

    with pytest.raises(CodedValueError) as long:
        _service(minimal_project).save_snapshot("x" * 81)
    assert long.value.code == "snapshot_name_invalid"

    second = _service(minimal_project).save_snapshot("Before the cuts 2")
    with pytest.raises(CodedValueError) as rename_taken:
        _service(minimal_project).rename_snapshot(second.id, "BEFORE the cuts")
    assert rename_taken.value.code == "snapshot_name_taken"
    assert _service(minimal_project).rename_snapshot(second.id, "After").name == "After"


def test_a_deleted_snapshot_hides_frees_its_name_and_comes_back(minimal_project: Path) -> None:
    saved = _service(minimal_project).save_snapshot("Checkpoint")
    _service(minimal_project).delete_snapshot(saved.id)

    assert _service(minimal_project).list_entries().snapshots == []
    with pytest.raises(CodedError) as gone:
        _go_back(minimal_project, {"snapshot_id": saved.id})
    assert gone.value.code == "snapshot_not_found"

    _service(minimal_project).undelete_snapshot(saved.id)
    assert [s.name for s in _service(minimal_project).list_entries().snapshots] == ["Checkpoint"]


def test_an_expired_deleted_snapshot_is_purged_on_the_next_save(minimal_project: Path) -> None:
    saved = _service(minimal_project).save_snapshot("Old")
    _service(minimal_project).delete_snapshot(saved.id)
    ws = ProjectWorkspace.open(minimal_project)
    with ws.transaction() as project:
        project.history.snapshots[0].deleted_at = (
            datetime.now(UTC) - SNAPSHOT_UNDELETE_WINDOW - timedelta(minutes=1)
        ).isoformat()
        ws.save()

    _service(minimal_project).save_snapshot("New")

    assert [s.name for s in load_project(minimal_project).history.snapshots] == ["New"]
    assert not saved_snapshot_path(
        history_index_path(load_project(minimal_project)), saved.id
    ).exists()
    with pytest.raises(CodedValueError) as gone:
        _service(minimal_project).undelete_snapshot(saved.id)
    assert gone.value.code == "snapshot_not_found"


def test_a_snapshot_survives_the_tail_cut_of_its_step(minimal_project: Path) -> None:
    _chapter(minimal_project, "Intro")
    _chapter(minimal_project, "Outro")
    saved = _service(minimal_project).save_snapshot("Both")
    _service(minimal_project).undo()
    _chapter(minimal_project, "Other")

    entry_ids = {entry.id for entry in load_project(minimal_project).history.entries}
    assert saved.entry_id not in entry_ids

    _go_back(minimal_project, {"snapshot_id": saved.id})
    assert _titles(minimal_project) == ["Intro", "Outro"]


def test_a_snapshot_can_bookmark_an_earlier_step(minimal_project: Path) -> None:
    _chapter(minimal_project, "Intro")
    point = _head(minimal_project)
    _chapter(minimal_project, "Outro")

    saved = _service(minimal_project).save_snapshot("Just the intro", entry_id=point)

    assert saved.entry_id == point
    _go_back(minimal_project, {"snapshot_id": saved.id})
    assert _titles(minimal_project) == ["Intro"]


def test_go_back_marks_nothing_stale_when_no_audio_changed(minimal_project: Path) -> None:
    _chapter(minimal_project, "Intro")
    point = _head(minimal_project)
    _chapter(minimal_project, "Outro")
    before = load_project(minimal_project)

    _go_back(minimal_project, {"entry_id": point})

    after = load_project(minimal_project)
    assert after.render.invalidations == before.render.invalidations


def test_the_preview_route_reports_what_going_back_would_change(minimal_project: Path) -> None:
    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app

    _chapter(minimal_project, "Intro")
    point = _head(minimal_project)
    _chapter(minimal_project, "Outro")
    client = TestClient(create_app())

    res = client.get(
        "/api/history/preview", params={"path": str(minimal_project), "entry_id": point}
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["entry_id"] == point
    assert body["already_here"] is False
    assert body["cleared_undone"] == 0

    missing = client.get("/api/history/preview", params={"path": str(minimal_project)})
    assert missing.status_code == 400
    assert missing.headers["X-Sharecut-Error-Code"] == "history_preview_target_required"


def _two_dialogue_tracks(project: Path) -> ProjectWorkspace:
    ws = ProjectWorkspace.open(project)
    with ws.transaction() as loaded:
        for tid in ("host", "guest"):
            loaded.timeline.tracks.append(Track(id=tid, label=tid, role=TrackRole.DIALOGUE))
            loaded.timeline.clips.append(
                Clip(
                    id=f"c_{tid}",
                    track_id=tid,
                    source_start=0.0,
                    source_end=2.0,
                    timeline_start=0.0,
                )
            )
        ws.save()
    return ws


def _trim_host(project: EpisodeProject) -> None:
    next(c for c in project.timeline.clips if c.track_id == "host").source_end = 1.0


def test_go_back_marks_a_changed_track_once_and_leaves_an_unchanged_one_fresh(
    minimal_project: Path,
) -> None:
    _two_dialogue_tracks(minimal_project)
    _chapter(minimal_project, "Intro")
    point = _head(minimal_project)
    ProjectWorkspace.open(minimal_project).mutate(
        "before trim", "after trim", _trim_host, operation="trim_clip"
    )

    _go_back(minimal_project, {"entry_id": point})

    invalidations = load_project(minimal_project).render.invalidations
    assert [inv.track_ids for inv in invalidations] == [["host"]]
    assert invalidations[0].timeline_start is None


def test_go_back_ignores_a_preview_render_that_landed_after_the_head_was_read(
    minimal_project: Path,
) -> None:
    _chapter(minimal_project, "Intro")
    point = _head(minimal_project)
    _chapter(minimal_project, "Outro")
    seen = _head(minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    with ws.transaction() as project:
        HistoryManager(ProjectStore(minimal_project)).record(
            project, "render preview", force=True, operation="render_preview"
        )
        ws.save()
    assert _head(minimal_project) != seen

    _go_back(minimal_project, {"entry_id": point}, head=seen)

    assert _titles(minimal_project) == ["Intro"]


def test_an_export_holds_the_merge_base_so_go_back_waits(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.pipeline import steps as pipeline_steps
    from podcast_mcp.services.pipeline import PipelineService

    seen: list[bool] = []

    def master(project: EpisodeProject, _defaults: object) -> Path:
        seen.append(merge_base_in_progress(project.workspace_path()))
        raise RuntimeError("stop")

    monkeypatch.setattr(pipeline_steps, "ensure_current_master", master)
    with pytest.raises(RuntimeError):
        PipelineService(ProjectWorkspace.open(minimal_project)).export_audio()
    assert seen == [True]
    assert not merge_base_in_progress(minimal_project.parent)


def test_undelete_after_the_window_refuses_even_without_a_later_save(
    minimal_project: Path,
) -> None:
    saved = _service(minimal_project).save_snapshot("Old")
    _service(minimal_project).delete_snapshot(saved.id)
    ws = ProjectWorkspace.open(minimal_project)
    with ws.transaction() as project:
        project.history.snapshots[0].deleted_at = (
            datetime.now(UTC) - SNAPSHOT_UNDELETE_WINDOW - timedelta(minutes=1)
        ).isoformat()
        ws.save()

    with pytest.raises(CodedValueError) as gone:
        _service(minimal_project).undelete_snapshot(saved.id)
    assert gone.value.code == "snapshot_not_found"


def test_a_snapshot_whose_file_is_missing_refuses_with_a_code(minimal_project: Path) -> None:
    _chapter(minimal_project, "Intro")
    saved = _service(minimal_project).save_snapshot("Intro only")
    _chapter(minimal_project, "Outro")
    saved_snapshot_path(history_index_path(load_project(minimal_project)), saved.id).unlink()

    with pytest.raises(CodedError) as missing:
        _go_back(minimal_project, {"snapshot_id": saved.id})
    assert missing.value.code == "snapshot_not_found"
    with pytest.raises(CodedError) as preview:
        _service(minimal_project).preview(entry_id=None, snapshot_id=saved.id)
    assert preview.value.code == "snapshot_not_found"


def test_snapshots_survive_the_history_prune(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.project import store

    monkeypatch.setattr(store, "HISTORY_ENTRY_LIMIT", 3)
    _chapter(minimal_project, "Intro")
    saved = _service(minimal_project).save_snapshot("Intro only")
    for title in ("Two", "Three", "Four", "Five"):
        _chapter(minimal_project, title)

    history = load_project(minimal_project).history
    assert len(history.entries) == 3
    assert saved.entry_id not in {entry.id for entry in history.entries}
    assert [s.name for s in _service(minimal_project).list_entries().snapshots] == ["Intro only"]

    _go_back(minimal_project, {"snapshot_id": saved.id})
    assert _titles(minimal_project) == ["Intro"]


def test_going_back_to_the_first_entry_is_named_the_start(minimal_project: Path) -> None:
    _chapter(minimal_project, "Intro")
    first = load_project(minimal_project).history.entries[0]
    assert first.label.startswith("before ")

    result = _go_back(minimal_project, {"entry_id": first.id})

    assert result["to_label"] == "the start of the episode"
    assert _titles(minimal_project) == []


def test_an_excluded_history_copy_drops_snapshot_only_history(minimal_project: Path) -> None:
    from podcast_mcp.project.io import rewrite_workspace_dir

    _service(minimal_project).save_snapshot("Bare")
    copy = minimal_project.parent.parent / "copy"
    copy.mkdir()
    target = copy / minimal_project.name
    target.write_bytes(minimal_project.read_bytes())

    rewrite_workspace_dir(target, reset_excluded_history=True)

    assert load_project(target).history.snapshots == []


def test_mcp_restore_needs_exactly_one_target(minimal_project: Path) -> None:
    from podcast_mcp.mcp.tools.history import history_restore_tool

    _chapter(minimal_project, "Intro")
    head = _head(minimal_project)
    for kwargs in ({}, {"entry_id": head, "snapshot_id": "abc"}):
        with pytest.raises(CodedValueError) as refused:
            history_restore_tool(str(minimal_project), **kwargs)
        assert refused.value.code == "history_restore_target_required"


def test_a_merge_keeps_snapshot_names_unique_and_both_sides_changes() -> None:
    from podcast_mcp.project.merge import _merge_snapshots

    row = {"id": "a", "name": "Keep", "deleted_at": None}
    base = {"snapshots": [row]}
    ours = {
        "snapshots": [{**row, "name": "Renamed"}, {"id": "b", "name": "Twin", "deleted_at": None}]
    }
    theirs = {
        "snapshots": [
            {**row, "deleted_at": "2026-01-01T00:00:00+00:00"},
            {"id": "c", "name": "twin", "deleted_at": None},
        ]
    }

    merged = _merge_snapshots(base, ours, theirs)

    assert merged[0] == {"id": "a", "name": "Renamed", "deleted_at": "2026-01-01T00:00:00+00:00"}
    assert [r["name"] for r in merged[1:]] == ["Twin", "twin 2"]


def test_a_snapshot_name_is_measured_after_its_spaces_collapse(minimal_project: Path) -> None:
    name = "a" + " " * 6 + "b" * 77
    saved = submit_host_history_command(minimal_project, "SaveSnapshot", {"name": name})
    assert saved["name"] == "a " + "b" * 77
