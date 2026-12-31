"""Long jobs merge their saves instead of overwriting concurrent edits (#426)."""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import podcast_mcp.services.document.history as history_service_mod
from play_patch import patch_play
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.play_audit import premix_is_stale, write_stem_hash
from podcast_mcp.models import MediaAsset, Track, TrackRole, load_project, save_project
from podcast_mcp.models.history import HistoryEntry, ProjectHistory
from podcast_mcp.pipeline import runner as runner_mod
from podcast_mcp.pipeline import steps
from podcast_mcp.pipeline.runner import PipelineRunner
from podcast_mcp.project import merge as project_merge_mod
from podcast_mcp.project import store as project_store_mod
from podcast_mcp.project.history import HistoryManager
from podcast_mcp.project.history import rollback as rollback_mod
from podcast_mcp.project.history.manager import snapshot_from_project
from podcast_mcp.project.merge import HISTORY_CURSOR_CONFLICT, ProjectMergeConflict
from podcast_mcp.project.store import (
    HISTORY_ENTRY_LIMIT,
    ProjectStore,
    history_index_path,
    history_snapshot_ids,
    history_snapshot_path,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.app.workspace import MERGED_HISTORY_LABEL
from podcast_mcp.services.document import EpisodeService
from podcast_mcp.services.document.history import HistoryRerenderError, HistoryService
from podcast_mcp.services.document.history_results import (
    HistoryMoveRerenderedResult,
    HistoryMoveResult,
)
from podcast_mcp.services.jobs.job import short_fail_message
from podcast_mcp.services.pipeline import PipelineService
from podcast_mcp.util.atomic_json import load_json_object
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.project_state import (
    live_project,
    project_state_lock,
    render_lock_held,
    snapshot_project,
    step_copy,
)


def _two_tracks(minimal_project: Path) -> ProjectWorkspace:
    proj = load_project(minimal_project)
    proj.tracks = [
        Track(
            id=tid,
            label=tid,
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        )
        for tid in ("host", "guest")
    ]
    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def _other_sets_volume(minimal_project: Path, track_id: str = "host", db: float = -6.0) -> None:
    EpisodeService(ProjectWorkspace.open(minimal_project)).set_track_volume(track_id, db)


def test_save_merged_keeps_an_edit_committed_after_checkpoint(minimal_project):
    ws = _two_tracks(minimal_project)
    ws.checkpoint()
    _other_sets_volume(minimal_project)
    ws.project.track_by_id("host").gain_db = 2.0
    ws.save_merged()
    for host in (ws.project.track_by_id("host"), load_project(minimal_project).track_by_id("host")):
        assert host.fader_db == -6.0
        assert host.gain_db == 2.0
    assert ws.project.history.entries[-1].label == MERGED_HISTORY_LABEL


def test_save_merged_keeps_unsaved_edits_made_before_checkpoint(minimal_project):
    ws = _two_tracks(minimal_project)
    ws.project.track_by_id("guest").gain_db = 5.0
    ws.checkpoint()
    _other_sets_volume(minimal_project)
    ws.save_merged()
    for project in (ws.project, load_project(minimal_project)):
        assert project.track_by_id("guest").gain_db == 5.0
        assert project.track_by_id("host").fader_db == -6.0


def test_checkpoint_drops_unsaved_edits_when_another_writer_committed_first(minimal_project):
    ws = _two_tracks(minimal_project)
    ws.project.track_by_id("guest").gain_db = 5.0
    _other_sets_volume(minimal_project)
    ws.checkpoint()
    ws.save_merged()
    saved = load_project(minimal_project)
    assert saved.track_by_id("guest").gain_db == 0.0
    assert saved.track_by_id("host").fader_db == -6.0


def test_checkpoint_bases_the_merge_on_the_read_it_checked(minimal_project, monkeypatch):
    ws = _two_tracks(minimal_project)
    real_load = ws._store.load
    calls: list[int] = []

    def racing_load():
        if not calls:
            calls.append(1)
            # Another writer commits after checkpoint() sampled the file signature.
            _other_sets_volume(minimal_project)
        return real_load()

    monkeypatch.setattr(ws._store, "load", racing_load)
    ws.checkpoint()
    ws.save_merged()
    assert load_project(minimal_project).track_by_id("host").fader_db == -6.0


def test_save_merged_without_other_writers_adds_no_merge_entry(minimal_project):
    ws = _two_tracks(minimal_project)
    ws.checkpoint()
    ws.project.track_by_id("host").gain_db = 2.0
    ws.save_merged()
    saved = load_project(minimal_project)
    assert saved.track_by_id("host").gain_db == 2.0
    assert all(e.label != MERGED_HISTORY_LABEL for e in saved.history.entries)


def test_save_merged_conflict_saves_nothing(minimal_project):
    ws = _two_tracks(minimal_project)
    ws.checkpoint()
    other = ProjectWorkspace.open(minimal_project)
    other.mutate("b", "a", lambda p: setattr(p.track_by_id("host"), "gain_db", 5.0))
    ws.project.track_by_id("host").gain_db = 2.0
    with pytest.raises(ProjectMergeConflict):
        ws.save_merged()
    assert load_project(minimal_project).track_by_id("host").gain_db == 5.0


def test_save_merged_requires_checkpoint(minimal_project):
    ws = _two_tracks(minimal_project)
    with pytest.raises(RuntimeError, match="checkpoint"):
        ws.save_merged()


def test_pipeline_step_keeps_a_volume_saved_mid_step(minimal_project, monkeypatch):
    ws = _two_tracks(minimal_project)

    def step(project, _defaults):
        project.track_by_id("guest").gain_db = 1.5
        _other_sets_volume(minimal_project)
        return "done"

    monkeypatch.setitem(runner_mod._STEP_MAP, "merge_transcript", step)
    PipelineService(ws).run(only_step="merge_transcript")
    saved = load_project(minimal_project)
    assert saved.track_by_id("host").fader_db == -6.0
    assert saved.track_by_id("guest").gain_db == 1.5
    assert saved.last_completed_step == "merge_transcript"
    log = saved.pipeline_runs[-1].steps[0]
    assert log.status == "ok"
    assert log.finished_at
    labels = [e.label for e in saved.history.entries]
    assert {"before pipeline run", "after merge_transcript", MERGED_HISTORY_LABEL} <= set(labels)
    assert load_json_object(history_index_path(saved)) == saved.history.model_dump(mode="json")


def test_pipeline_history_records_only_editable_state_changes(minimal_project):
    ws = _two_tracks(minimal_project)
    ws.record_snapshot("initial", force=True)
    index_path = history_index_path(ws.project)
    assert len(history_snapshot_ids(index_path)) == 1

    for step in ("focus_from_transcript", "tighten_from_transcript"):
        PipelineService(ws).run(
            only_step=step,
            config={"focus": {"auto_apply": False}, "tighten": {"enabled": False}},
        )
        assert len(history_snapshot_ids(index_path)) == 1
        assert load_project(minimal_project).last_completed_step == step

    tracks_dir = ws.project.artifacts_dir() / "tracks"
    tracks_dir.mkdir(parents=True, exist_ok=True)
    rendered = {track.id: str(tracks_dir / f"{track.id}.wav") for track in ws.project.tracks}
    for path in rendered.values():
        Path(path).write_bytes(b"RIFF")
    (ws.project.artifacts_dir() / "track_outputs.json").write_text(json.dumps(rendered))

    engine = MagicMock()

    def mix(_inputs, out, **_kwargs):
        out.write_bytes(b"RIFFMIX")
        return out

    engine.mix_tracks.side_effect = mix
    engine.mix_peak_db.return_value = None
    with patch.object(steps, "ffmpeg", return_value=engine):
        PipelineService(ws).run(only_step="mix_with_music")
    assert len(history_snapshot_ids(index_path)) == 1
    assert load_project(minimal_project).last_completed_step == "mix_with_music"

    PipelineService(ws).run(only_step="clean_audio")
    assert len(history_snapshot_ids(index_path)) == 2

    PipelineService(ws).run(only_step="clean_audio")
    assert len(history_snapshot_ids(index_path)) == 2


def test_pipeline_mix_keeps_a_mid_mix_volume_and_reports_the_premix_stale(minimal_project):
    ws = _two_tracks(minimal_project)
    tracks_dir = ws.project.artifacts_dir() / "tracks"
    tracks_dir.mkdir(parents=True, exist_ok=True)
    rendered = {t.id: str(tracks_dir / f"{t.id}.wav") for t in ws.project.tracks}
    (ws.project.artifacts_dir() / "track_outputs.json").write_text(json.dumps(rendered))
    for track_id, path in rendered.items():
        Path(path).write_bytes(b"RIFF")
        write_stem_hash(ws.project, track_id, defaults=load_defaults())
    ws.save()

    def mix(_inputs, out, **_kw):
        _other_sets_volume(minimal_project)
        out.write_bytes(b"RIFFMIX")
        return out

    eng = MagicMock()
    eng.mix_tracks.side_effect = mix
    eng.mix_peak_db.return_value = None
    with patch.object(steps, "ffmpeg", return_value=eng):
        PipelineService(ws).run(only_step="mix_with_music")
    saved = load_project(minimal_project)
    assert saved.track_by_id("host").fader_db == -6.0
    assert premix_is_stale(saved, defaults=load_defaults()) is True


def test_render_preview_renders_the_saved_project(minimal_project):
    ws = _two_tracks(minimal_project)
    EpisodeService(ProjectWorkspace.open(minimal_project)).set_track_mute("guest", True)
    seen: list[bool] = []

    def fake(project, progress=None, **_kw):
        seen.append(project.track_by_id("guest").muted)
        return {"ok": True, "path": None, "edit_count": 0}

    with patch("podcast_mcp.services.pipeline.service.rerender_preview", fake):
        PipelineService(ws).render_preview()
    assert seen == [True]
    assert load_project(minimal_project).track_by_id("guest").muted is True


def test_play_premix_rerender_keeps_an_edit_saved_mid_render(minimal_project):
    from podcast_mcp.services.document import PlayService

    ws = _two_tracks(minimal_project)
    svc = PlayService(ws)

    def fake(project, progress=None, **_kw):
        _other_sets_volume(minimal_project)
        premix = project.artifacts_dir() / "premix.wav"
        premix.parent.mkdir(parents=True, exist_ok=True)
        premix.write_bytes(b"RIFF")
        return {"ok": True}

    with patch_play("rerender_preview", fake):
        svc._ensure_premix(rerender=True)
    assert load_project(minimal_project).track_by_id("host").fader_db == -6.0
    assert svc.project is ws.project


def test_mutate_adopts_a_newer_saved_project_in_place(minimal_project):
    ws = _two_tracks(minimal_project)
    before = ws.project
    _other_sets_volume(minimal_project)
    ws.project.track_by_id("guest").gain_db = 5.0
    ws.mutate("before", "after", lambda _p: None)
    assert ws.project is before
    assert ws.project.track_by_id("guest").gain_db == 0.0
    assert ws.project.track_by_id("host").fader_db == -6.0


def test_stale_workspace_mutate_keeps_another_writers_commit(minimal_project):
    _two_tracks(minimal_project)
    a = ProjectWorkspace.open(minimal_project)
    b = ProjectWorkspace.open(minimal_project)
    b.mutate("b", "b", lambda p: setattr(p.track_by_id("host"), "fader_db", -6.0))
    a.mutate("a", "a", lambda p: setattr(p.track_by_id("guest"), "gain_db", 3.0))
    saved = load_project(minimal_project)
    assert saved.track_by_id("host").fader_db == -6.0
    assert saved.track_by_id("guest").gain_db == 3.0


def test_mutate_after_own_commit_does_not_reload(minimal_project, monkeypatch):
    ws = _two_tracks(minimal_project)
    ws.mutate("one", "one", lambda _p: None)
    loads = {"n": 0}
    original = ProjectStore.load

    def counting(self):
        loads["n"] += 1
        return original(self)

    monkeypatch.setattr(ProjectStore, "load", counting)
    ws.mutate("two", "two", lambda _p: None)
    ws.mutate("three", "three", lambda _p: None)
    assert loads["n"] == 0


def test_export_audio_keeps_an_edit_saved_during_export(minimal_project, tmp_path):
    ws = _two_tracks(minimal_project)

    def master(_project, _defaults):
        _other_sets_volume(minimal_project)
        return tmp_path / "mastered.wav"

    with (
        patch("podcast_mcp.services.pipeline.service.pipeline_steps.ensure_current_master", master),
        patch("podcast_mcp.export.episode.export_episode_deliverables", return_value=[]),
        patch("podcast_mcp.services.pipeline.service.ffmpeg", return_value=MagicMock()),
    ):
        PipelineService(ws).export_audio([{"ext": "mp3"}])
    assert load_project(minimal_project).track_by_id("host").fader_db == -6.0


def _record_checkpoint_lock(monkeypatch) -> list[bool]:
    seen: list[bool] = []
    original = ProjectWorkspace.checkpoint

    def wrapper(self):
        seen.append(render_lock_held(self.project))
        return original(self)

    monkeypatch.setattr(ProjectWorkspace, "checkpoint", wrapper)
    return seen


def test_export_audio_checkpoints_inside_the_render_lock(minimal_project, tmp_path, monkeypatch):
    ws = _two_tracks(minimal_project)
    seen = _record_checkpoint_lock(monkeypatch)
    with (
        patch(
            "podcast_mcp.services.pipeline.service.pipeline_steps.ensure_current_master",
            return_value=tmp_path / "mastered.wav",
        ),
        patch("podcast_mcp.export.episode.export_episode_deliverables", return_value=[]),
        patch("podcast_mcp.services.pipeline.service.ffmpeg", return_value=MagicMock()),
    ):
        PipelineService(ws).export_audio([{"ext": "mp3"}])
    assert seen == [True]


def test_render_final_checkpoints_inside_the_render_lock(minimal_project, monkeypatch):
    ws = _two_tracks(minimal_project)
    seen = _record_checkpoint_lock(monkeypatch)
    with patch("podcast_mcp.services.pipeline.service.PipelineRunner") as runner:
        PipelineService(ws).render_final()
    assert seen == [True]
    runner.return_value.run.assert_called_once()
    assert runner.return_value.run.call_args.kwargs["from_step"] == "master_loudness"


def _index_matches_file(minimal_project: Path) -> None:
    saved = load_project(minimal_project)
    assert load_json_object(history_index_path(saved)) == saved.history.model_dump(mode="json")


def _snapshots(ws: ProjectWorkspace) -> set[str]:
    return history_snapshot_ids(history_index_path(ws.project))


def test_pipeline_step_conflict_leaves_history_index_matching_the_file(
    minimal_project, monkeypatch
):
    ws = _two_tracks(minimal_project)
    snaps_at_step: set[str] = set()

    def step(project, _defaults):
        snaps_at_step.update(_snapshots(ws))
        project.track_by_id("host").gain_db = 2.0
        other = ProjectWorkspace.open(minimal_project)
        other.mutate("b", "a", lambda p: setattr(p.track_by_id("host"), "gain_db", 5.0))
        return "done"

    monkeypatch.setitem(runner_mod._STEP_MAP, "merge_transcript", step)
    with pytest.raises(ProjectMergeConflict):
        PipelineService(ws).run(only_step="merge_transcript")
    _index_matches_file(minimal_project)
    saved = load_project(minimal_project)
    assert "after merge_transcript" not in [e.label for e in saved.history.entries]
    assert "after merge_transcript" not in [e.label for e in ws.project.history.entries]
    referenced = {Path(e.snapshot_file).stem for e in saved.history.entries}
    assert _snapshots(ws) - snaps_at_step <= referenced


def test_save_merged_commit_failure_adopts_nothing(minimal_project, monkeypatch):
    ws = _two_tracks(minimal_project)
    ws.checkpoint()
    _other_sets_volume(minimal_project)
    ws.project.track_by_id("host").gain_db = 2.0
    index_path = history_index_path(ws.project)
    index_before = load_json_object(index_path)
    history_before = ws.project.history.model_copy(deep=True)
    snaps_before = _snapshots(ws)

    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(ws._store, "commit", boom)
    with pytest.raises(OSError):
        ws.save_merged(history_label="after step")
    assert load_json_object(index_path) == index_before
    assert ws.project.history == history_before
    assert _snapshots(ws) == snaps_before
    assert ws.project.track_by_id("host").fader_db == 0.0
    monkeypatch.undo()
    ws.save_merged()
    saved = load_project(minimal_project)
    assert saved.track_by_id("host").fader_db == -6.0
    assert saved.track_by_id("host").gain_db == 2.0


def test_save_merged_adopts_the_file_when_only_the_pruning_failed(minimal_project, monkeypatch):
    ws = _two_tracks(minimal_project)
    ws.checkpoint()
    _other_sets_volume(minimal_project)
    ws.project.track_by_id("host").gain_db = 2.0

    def boom(*_a, **_k):
        raise OSError("pruning")

    monkeypatch.setattr(ws._store, "_remove_pruned_snapshots", boom)
    with pytest.raises(OSError):
        ws.save_merged()
    assert ws.project.track_by_id("host").fader_db == -6.0
    _index_matches_file(minimal_project)


def test_save_merged_merges_cleanly_when_another_writer_undid_unrelated_edit(minimal_project):
    ws = _two_tracks(minimal_project)
    _other_sets_volume(minimal_project)
    ws.checkpoint()
    other = ProjectWorkspace.open(minimal_project)
    other.undo()
    ws.project.track_by_id("guest").gain_db = 1.0
    ws.save_merged(history_label="after step", required_facets=frozenset({"audio"}))
    saved = load_project(minimal_project)
    assert saved.track_by_id("host").fader_db == 0.0
    assert saved.track_by_id("guest").gain_db == 1.0
    # Undoing the merged step returns to the undone state and never resurrects fader_db=-6.0.
    after_undo = ProjectWorkspace.open(minimal_project)
    after_undo.undo()
    reverted = load_project(minimal_project)
    assert reverted.track_by_id("host").fader_db == 0.0
    assert reverted.track_by_id("guest").gain_db == 0.0
    _index_matches_file(minimal_project)


def test_save_merged_conflicts_when_another_writer_undid_a_dependent_facet(minimal_project):
    ws = _two_tracks(minimal_project)
    _other_sets_volume(minimal_project)
    ws.checkpoint()
    other = ProjectWorkspace.open(minimal_project)
    other.undo()
    ws.project.track_by_id("guest").gain_db = 1.0
    with pytest.raises(ProjectMergeConflict) as exc:
        ws.save_merged(history_label="after step", required_facets=frozenset({"mix_levels"}))
    assert exc.value.paths == ["history.lineage"]
    _index_matches_file(minimal_project)


def test_save_merged_never_resurrects_edit_added_and_undone_during_run(minimal_project):
    ws = _two_tracks(minimal_project)
    ws.record_snapshot("initial", force=True)
    ws.save()
    ws.checkpoint()
    base_ids = [e.id for e in ws.project.history.entries]

    other = ProjectWorkspace.open(minimal_project)
    other.mutate(
        "before fader", "after fader", lambda p: setattr(p.track_by_id("host"), "fader_db", -9.0)
    )
    added_id = load_project(minimal_project).history.entries[-1].id
    other.undo()

    # Case (a): active step recorded -> merged history drops t1 and Undo lands on e0.
    ws.project.track_by_id("guest").gain_db = 1.5
    ws.save_merged(history_label="after step", required_facets=frozenset({"audio"}))
    saved = load_project(minimal_project)
    assert added_id not in [e.id for e in saved.history.entries]
    assert len(saved.history.entries) == len(base_ids) + 1
    assert saved.history.cursor == len(saved.history.entries) - 1
    assert saved.track_by_id("host").fader_db == 0.0
    assert saved.track_by_id("guest").gain_db == 1.5

    ProjectWorkspace.open(minimal_project).undo()
    reverted = load_project(minimal_project)
    assert reverted.track_by_id("host").fader_db == 0.0
    assert reverted.track_by_id("guest").gain_db == 0.0
    _index_matches_file(minimal_project)


def test_save_merged_without_history_label_keeps_cursor_on_e0_after_add_and_undo(minimal_project):
    ws = _two_tracks(minimal_project)
    ws.record_snapshot("initial", force=True)
    ws.save()
    ws.checkpoint()
    base_head = ws.project.history.head_id()

    other = ProjectWorkspace.open(minimal_project)
    other.mutate(
        "before fader", "after fader", lambda p: setattr(p.track_by_id("host"), "fader_db", -9.0)
    )
    other.undo()

    # Case (b): history_label=None (e.g. render_preview metadata save) keeps cursor on e0.
    ws.project.render.last_completed_step = "mix_with_music"
    ws.save_merged(history_label=None)
    saved = load_project(minimal_project)
    assert saved.history.head_id() == base_head
    assert saved.history.cursor == 0
    assert saved.track_by_id("host").fader_db == 0.0
    _index_matches_file(minimal_project)


def test_history_rerender_and_play_premix_block_dependent_undo_but_allow_independent_undo(
    minimal_project,
):
    from podcast_mcp.models import TimelineComment
    from podcast_mcp.services.document import PlayService

    # 1. HistoryService.undo(rerender=True): dependent fader undo during rerender conflicts.
    ws = _two_tracks(minimal_project)
    ws.mutate("b1", "a1", lambda p: setattr(p.track_by_id("host"), "fader_db", -4.0))
    ws.mutate("b2", "a2", lambda p: setattr(p.track_by_id("guest"), "gain_db", 2.0))

    def fake_rerender_conflict(project, **_kw):
        ProjectWorkspace.open(minimal_project).undo()
        return {"ok": True, "path": None, "edit_count": 0}

    with (
        patch.object(history_service_mod, "rerender_preview", fake_rerender_conflict),
        patch.object(history_service_mod, "render_preview_result", return_value='{"ok": true}'),
    ):
        with pytest.raises(ProjectMergeConflict) as exc:
            HistoryService(ProjectWorkspace.open(minimal_project)).undo(rerender=True)
    assert exc.value.paths == ["history.lineage"]

    # 2. HistoryService.undo(rerender=True): independent comment undo during rerender merges.
    ws2 = _two_tracks(minimal_project)
    ws2.mutate(
        "bc",
        "ac",
        lambda p: p.review.comments.append(
            TimelineComment(
                id="c1",
                body="note",
                author="host",
                created_at="2026-01-01T00:00:00Z",
                timeline_start=1.0,
            )
        ),
    )
    ws2.mutate("bg", "ag", lambda p: setattr(p.track_by_id("guest"), "gain_db", 1.0))

    def fake_rerender_ok(project, **_kw):
        ProjectWorkspace.open(minimal_project).undo()
        return {"ok": True, "path": None, "edit_count": 0}

    with (
        patch.object(history_service_mod, "rerender_preview", fake_rerender_ok),
        patch.object(history_service_mod, "render_preview_result", return_value='{"ok": true}'),
    ):
        res = HistoryService(ProjectWorkspace.open(minimal_project)).undo(rerender=True)
    assert isinstance(res, HistoryMoveRerenderedResult)
    assert load_project(minimal_project).review.comments == []

    # 3. PlayService._ensure_premix(rerender=True): dependent fader undo conflicts; comment undo merges.
    ws3 = _two_tracks(minimal_project)
    ws3.mutate("bf", "af", lambda p: setattr(p.track_by_id("host"), "fader_db", -5.0))
    svc_conflict = PlayService(ProjectWorkspace.open(minimal_project))

    def fake_premix_undo(project, **_kw):
        ProjectWorkspace.open(minimal_project).undo()
        premix = project.artifacts_dir() / "premix.wav"
        premix.parent.mkdir(parents=True, exist_ok=True)
        premix.write_bytes(b"RIFF")
        return {"ok": True}

    with patch_play("rerender_preview", fake_premix_undo):
        with pytest.raises(ProjectMergeConflict) as exc3:
            svc_conflict._ensure_premix(rerender=True)
    assert exc3.value.paths == ["history.lineage"]

    ws4 = _two_tracks(minimal_project)
    ws4.mutate(
        "bc2",
        "ac2",
        lambda p: p.review.comments.append(
            TimelineComment(
                id="c2",
                body="note",
                author="host",
                created_at="2026-01-01T00:00:00Z",
                timeline_start=2.0,
            )
        ),
    )
    svc_ok = PlayService(ProjectWorkspace.open(minimal_project))
    with patch_play("rerender_preview", fake_premix_undo):
        svc_ok._ensure_premix(rerender=True)
    assert load_project(minimal_project).review.comments == []


def test_save_merged_conflicts_when_its_base_cursor_was_pruned(minimal_project):
    seeded = load_project(minimal_project)
    entries = []
    snapshot = snapshot_from_project(seeded).model_dump_json(indent=2, by_alias=True)
    index = history_index_path(seeded)
    for i in range(HISTORY_ENTRY_LIMIT + 2):
        entry_id = f"step-{i}"
        path = history_snapshot_path(index, entry_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(snapshot, encoding="utf-8")
        entries.append(
            HistoryEntry(
                id=entry_id,
                label=f"step {i}",
                snapshot_file=path.relative_to(seeded.workspace_path()).as_posix(),
            )
        )
    seeded.history = ProjectHistory(cursor=0, entries=entries)
    save_project(seeded, minimal_project)
    ProjectStore(minimal_project)._sync_history_index_to_project(seeded)

    ws = ProjectWorkspace.open(minimal_project)
    ws.checkpoint()
    other = ProjectStore(minimal_project).load()
    other.history.cursor = len(entries) - 1
    ProjectStore(minimal_project).commit(other)
    assert entries[0].id not in {
        entry.id for entry in load_project(minimal_project).history.entries
    }

    ws.project.name = "long job edit"
    with pytest.raises(ProjectMergeConflict) as exc:
        ws.save_merged(history_label="after step")
    assert exc.value.paths == ["history.lineage"]
    saved = load_project(minimal_project)
    assert saved.name != "long job edit"
    assert entries[0].id not in {entry.id for entry in saved.history.entries}
    _index_matches_file(minimal_project)


def test_save_merged_raises_the_commit_error_when_rollback_fails(minimal_project, monkeypatch):
    ws = _two_tracks(minimal_project)
    ws.checkpoint()
    ws.project.track_by_id("host").gain_db = 2.0

    def commit_boom(*_a, **_k):
        raise OSError("disk full")

    def rollback_boom(*_a, **_k):
        raise OSError("rollback failed")

    monkeypatch.setattr(ws._store, "commit", commit_boom)
    monkeypatch.setattr(rollback_mod, "rollback_history", rollback_boom)
    with pytest.raises(OSError, match="disk full"):
        ws.save_merged(history_label="after step")
    assert "after step" not in [e.label for e in ws.project.history.entries]


def test_save_merged_removes_a_snapshot_left_by_a_failed_record(minimal_project, monkeypatch):
    ws = _two_tracks(minimal_project)
    ws.checkpoint()
    ws.project.track_by_id("host").gain_db = 2.0
    index_path = history_index_path(ws.project)
    index_before = load_json_object(index_path)
    snaps_before = _snapshots(ws)

    def boom(*_a, **_k):
        raise OSError("index write failed")

    monkeypatch.setattr(HistoryManager, "_save_index", boom)
    with pytest.raises(OSError, match="index write failed"):
        ws.save_merged(history_label="after step")
    assert _snapshots(ws) == snaps_before
    assert load_json_object(index_path) == index_before


def test_save_merged_rewrites_a_corrupt_history_index(minimal_project):
    ws = _two_tracks(minimal_project)
    _other_sets_volume(minimal_project)
    ws.checkpoint()
    history_index_path(ws.project).write_text("{", encoding="utf-8")
    ws.project.track_by_id("guest").gain_db = 1.0
    ws.save_merged(history_label="after step")
    _index_matches_file(minimal_project)


def test_save_merged_conflict_restores_a_corrupt_index_from_the_file(minimal_project):
    ws = _two_tracks(minimal_project)
    _other_sets_volume(minimal_project)
    ws.checkpoint()
    ws.project.track_by_id("host").fader_db = 3.0
    _other_sets_volume(minimal_project, db=-9.0)
    history_index_path(ws.project).write_text("{", encoding="utf-8")
    with pytest.raises(ProjectMergeConflict):
        ws.save_merged(history_label="after step")
    _index_matches_file(minimal_project)


def test_save_merged_invalid_merge_rolls_back_history(minimal_project, monkeypatch):
    ws = _two_tracks(minimal_project)
    ws.checkpoint()
    _other_sets_volume(minimal_project)
    ws.project.track_by_id("host").gain_db = 2.0
    index_path = history_index_path(ws.project)
    index_before = load_json_object(index_path)
    history_before = ws.project.history.model_copy(deep=True)
    snaps_before = _snapshots(ws)
    monkeypatch.setattr(
        project_merge_mod,
        "merge_project_data",
        lambda _base, _ours, theirs, **_advice: {**theirs, "history": 5},
    )
    with pytest.raises(ProjectMergeConflict, match="Run it again") as exc:
        ws.save_merged(history_label="after step")
    assert exc.value.paths == ["(merged project is invalid)"]
    assert load_json_object(index_path) == index_before
    assert ws.project.history == history_before
    assert _snapshots(ws) == snaps_before


def test_pipeline_run_reports_a_dependent_undo_before_the_first_step(minimal_project, monkeypatch):
    ws = _two_tracks(minimal_project)
    other = ProjectWorkspace.open(minimal_project)
    other.mutate(
        "before rename",
        "after rename",
        lambda p: setattr(p.track_by_id("host"), "label", "Host Renamed"),
    )
    real_checkpoint = ws.checkpoint

    def checkpoint_then_undo():
        project = real_checkpoint()
        project.track_by_id("guest").gain_db = 1.0  # the run's own unsaved change
        ProjectWorkspace.open(minimal_project).undo()
        return project

    ran: list[str] = []

    def step(_project, _defaults):
        ran.append("merge_transcript")
        return "done"

    monkeypatch.setattr(ws, "checkpoint", checkpoint_then_undo)
    monkeypatch.setitem(runner_mod._STEP_MAP, "merge_transcript", step)
    with pytest.raises(ProjectMergeConflict, match="undo or redo") as exc:
        PipelineService(ws).run(only_step="merge_transcript")
    assert "history.lineage" in exc.value.paths
    assert ran == []
    assert "Run it again" in (short_fail_message(str(exc.value)) or "")
    _index_matches_file(minimal_project)


def test_save_merged_keeps_snapshots_when_the_file_cannot_be_statted(minimal_project, monkeypatch):
    ws = _two_tracks(minimal_project)
    ws.checkpoint()
    ws.project.track_by_id("host").gain_db = 2.0
    history_before = ws.project.history.model_copy(deep=True)

    def revision(_project):
        raise PermissionError("stat denied")

    def prune_boom(*_a, **_k):
        raise OSError("pruning")

    monkeypatch.setattr(project_store_mod, "project_file_revision", revision)
    monkeypatch.setattr(ws._store, "_remove_pruned_snapshots", prune_boom)
    with pytest.raises(OSError, match="pruning"):
        ws.save_merged(history_label="after step")
    assert ws.project.history == history_before
    saved = load_project(minimal_project)
    assert "after step" in [e.label for e in saved.history.entries]
    for entry in saved.history.entries:
        assert (saved.workspace_path() / entry.snapshot_file).is_file()
    _index_matches_file(minimal_project)


def test_pipeline_step_commit_failure_does_not_mark_the_step_done(minimal_project, monkeypatch):
    ws = _two_tracks(minimal_project)
    before = ws.project.last_completed_step

    def boom(*_a, **_k):
        raise OSError("disk full")

    def step(_project, _defaults):
        monkeypatch.setattr(ws._store, "commit", boom)
        return "done"

    monkeypatch.setitem(runner_mod._STEP_MAP, "merge_transcript", step)
    with pytest.raises(OSError, match="disk full"):
        PipelineService(ws).run(only_step="merge_transcript")
    assert ws.project.last_completed_step == before
    assert load_project(minimal_project).last_completed_step == before


def _with_undoable_gain(minimal_project: Path) -> ProjectWorkspace:
    ws = _two_tracks(minimal_project)
    ws.mutate(
        "before gain",
        "after gain",
        lambda proj: setattr(proj.track_by_id("guest"), "gain_db", 3.0),
    )
    return ws


def _move_history_with_rerender(
    ws: ProjectWorkspace, move: str
) -> HistoryMoveResult | HistoryMoveRerenderedResult:
    svc = HistoryService(ws)
    if move == "undo":
        return svc.undo(rerender=True)
    if move == "redo":
        svc.undo()
        return svc.redo(rerender=True)
    return svc.goto(0, rerender=True)


@pytest.mark.parametrize(("move", "guest_gain"), [("undo", 0.0), ("redo", 3.0), ("goto", 0.0)])
def test_history_move_rerender_keeps_an_edit_saved_mid_render(minimal_project, move, guest_gain):
    ws = _with_undoable_gain(minimal_project)

    def fake_render(project, **_):
        project.track_by_id("guest").fader_db = -2.0  # the render's own change
        _other_sets_volume(minimal_project)

    with patch("podcast_mcp.services.document.history.rerender_preview", fake_render):
        out = _move_history_with_rerender(ws, move)

    saved = load_project(minimal_project)
    for proj in (ws.project, saved):
        assert proj.track_by_id("host").fader_db == -6.0
        assert proj.track_by_id("guest").gain_db == guest_gain
    assert saved.reconciliation_stale is True
    assert saved.history.entries[-1].label == MERGED_HISTORY_LABEL
    assert out.cursor == saved.history.cursor
    assert isinstance(out, HistoryMoveRerenderedResult)
    _index_matches_file(minimal_project)


@pytest.mark.parametrize(("move", "guest_gain"), [("undo", 0.0), ("redo", 3.0), ("goto", 0.0)])
def test_history_move_rerender_conflict_keeps_the_move_and_says_not_to_repeat_it(
    minimal_project, move, guest_gain
):
    ws = _with_undoable_gain(minimal_project)

    def fake_render(project, **_):
        project.track_by_id("host").fader_db = -3.0
        _other_sets_volume(minimal_project)

    with patch("podcast_mcp.services.document.history.rerender_preview", fake_render):
        with pytest.raises(
            ProjectMergeConflict, match=f"The {move} is saved. .*instead of repeating the {move}"
        ) as exc:
            _move_history_with_rerender(ws, move)

    assert "timeline.tracks[host].fader_db" in exc.value.paths
    assert "Run it again" not in str(exc.value)
    saved = load_project(minimal_project)
    assert saved.track_by_id("guest").gain_db == guest_gain
    assert saved.track_by_id("host").fader_db == -6.0
    _index_matches_file(minimal_project)


@pytest.mark.parametrize(("move", "guest_gain"), [("undo", 0.0), ("redo", 3.0), ("goto", 0.0)])
def test_history_move_render_failure_keeps_the_move_and_says_not_to_repeat_it(
    minimal_project, move, guest_gain, caplog
):
    ws = _with_undoable_gain(minimal_project)

    def failing_render(_project, **_):
        raise OSError("ffmpeg failed reading /Users/host/private/raw/host.wav")

    with (
        patch("podcast_mcp.services.document.history.rerender_preview", failing_render),
        caplog.at_level("WARNING", logger="podcast_mcp.services.document.history"),
    ):
        with pytest.raises(HistoryRerenderError, match=f"instead of repeating the {move}") as exc:
            _move_history_with_rerender(ws, move)

    # The refusal reaches agents (owner MCP, guest MCP, the document plane's 409), so the
    # render's own error stays on the host: in the log and as the cause, never the message.
    assert "ffmpeg failed" not in str(exc.value)
    assert "/Users/host" not in str(exc.value)
    assert isinstance(exc.value.__cause__, OSError)
    assert any(r.exc_info and r.exc_info[1] is exc.value.__cause__ for r in caplog.records)
    saved = load_project(minimal_project)
    assert saved.track_by_id("guest").gain_db == guest_gain
    assert saved.reconciliation_stale is True


def test_history_move_render_failure_leaves_the_workspace_matching_the_file(minimal_project):
    ws = _with_undoable_gain(minimal_project)

    def partial_render(project):
        project.track_by_id("host").fader_db = -3.0  # the render's partial change
        raise OSError("ffmpeg failed")

    with patch("podcast_mcp.services.document.history.rerender_preview", partial_render):
        with pytest.raises(HistoryRerenderError):
            HistoryService(ws).undo(rerender=True)

    saved_fader = load_project(minimal_project).track_by_id("host").fader_db
    assert saved_fader != -3.0
    assert ws.reload().track_by_id("host").fader_db == saved_fader
    ws.save()  # reusing the workspace must not persist the failed render
    assert load_project(minimal_project).track_by_id("host").fader_db == saved_fader
    with pytest.raises(RuntimeError, match="needs checkpoint"):
        ws.save_merged()


def test_discard_changes_drops_unsaved_edits_and_the_checkpoint(minimal_project):
    ws = _two_tracks(minimal_project)
    ws.checkpoint()
    ws.project.track_by_id("host").gain_db = 9.0
    project = ws.discard_changes()
    assert project is ws.project
    assert (
        ws.project.track_by_id("host").gain_db
        == load_project(minimal_project).track_by_id("host").gain_db
    )
    with pytest.raises(RuntimeError, match="needs checkpoint"):
        ws.save_merged()


def test_history_move_rerender_cursor_clash_says_to_check_history_status(
    minimal_project, monkeypatch
):
    ws = _with_undoable_gain(minimal_project)

    def cursor_clash(_base, _ours, _theirs, *, advice):
        raise ProjectMergeConflict([HISTORY_CURSOR_CONFLICT], advice=advice)

    monkeypatch.setattr(project_merge_mod, "merge_project_data", cursor_clash)

    def fake_render(_project, **_):
        _other_sets_volume(minimal_project)  # the file moves, so save_merged merges

    with patch("podcast_mcp.services.document.history.rerender_preview", fake_render):
        with pytest.raises(ProjectMergeConflict, match="Check history status") as exc:
            HistoryService(ws).undo(rerender=True)

    assert "is saved" not in str(exc.value)
    assert str(exc.value).startswith("An undo or redo changed the project")


def test_history_move_saves_its_stale_marks_before_another_commit(minimal_project):
    ws = _with_undoable_gain(minimal_project)
    other = threading.Thread(target=_other_sets_volume, args=(minimal_project,))
    real_mark = history_service_mod.mark_history_move_stale

    def mark_while_another_request_commits(project, before, **_kw):
        other.start()
        other.join(timeout=0.2)
        assert other.is_alive(), "the other commit must wait until the move is saved"
        real_mark(project, before, **_kw)

    try:
        with patch.object(
            history_service_mod, "mark_history_move_stale", mark_while_another_request_commits
        ):
            HistoryService(ws).undo()
    finally:
        if other.ident is not None:
            other.join(timeout=5)
    assert not other.is_alive()
    saved = load_project(minimal_project)
    assert saved.track_by_id("guest").gain_db == 0.0
    assert saved.track_by_id("host").fader_db == -6.0
    _index_matches_file(minimal_project)


def test_history_rerender_errors_are_the_saved_move_errors():
    from podcast_mcp.services.document import HISTORY_RERENDER_ERRORS

    assert set(HISTORY_RERENDER_ERRORS) == {ProjectMergeConflict, HistoryRerenderError}


def test_transcribe_step_conflicts_with_a_correction_saved_during_asr(minimal_project, monkeypatch):
    from podcast_mcp.engines import TranscriptionEngine
    from podcast_mcp.models import Transcript, TranscriptWord
    from podcast_mcp.services.document import TranscriptService
    from podcast_mcp.services.pipeline.config import transcribe_run_config

    ws = _two_tracks(minimal_project)
    ws.project.transcripts = [
        Transcript(track_id=tid, words=[TranscriptWord(text="teh", start=0.0, end=0.5)])
        for tid in ("host", "guest")
    ]
    ws.save()

    def asr_while_studio_corrects(self, audio_path, **_kw):
        TranscriptService(ProjectWorkspace.open(minimal_project)).correct_word("host", 0, "the")
        return Transcript(track_id="", words=[TranscriptWord(text="tea", start=0.0, end=0.5)])

    monkeypatch.setattr(TranscriptionEngine, "transcribe_file", asr_while_studio_corrects)
    monkeypatch.setattr(
        "podcast_mcp.services.pipeline.config.ensure_whisper_cached_for_run", lambda **_: None
    )
    monkeypatch.delenv("PODCAST_BATCH", raising=False)
    with pytest.raises(ProjectMergeConflict):
        PipelineService(ws).run(
            only_step="transcribe_tracks", config=transcribe_run_config(None, force=True)
        )
    host = load_project(minimal_project).transcript_for_track("host")
    assert host is not None
    assert host.words[0].text == "the"
    assert host.user_edited is True


def _gains(project) -> tuple[float, float]:
    return (
        project.track_by_id("host").gain_db,
        project.track_by_id("guest").gain_db,
    )


def _run_step_with_concurrent_edit(ws, monkeypatch, edit) -> dict:
    """Run a step that sets both gains to 3.0 with ``edit`` applied to the live project midway."""
    halfway, snapped = threading.Event(), threading.Event()
    seen: dict = {}

    def step(work, _defaults):
        work.track_by_id("host").gain_db = 3.0
        halfway.set()
        assert snapped.wait(5)
        work.track_by_id("guest").gain_db = 3.0
        return "ok"

    def observer() -> None:
        assert halfway.wait(5)
        seen["snapshot"] = _gains(snapshot_project(ws.project))
        with project_state_lock(ws.project):
            edit(ws.project)
        snapped.set()

    monkeypatch.setitem(runner_mod._STEP_MAP, "balance_tracks", step)
    thread = threading.Thread(target=observer)
    thread.start()
    try:
        PipelineRunner(defaults={}).run(ws.project, only_step="balance_tracks")
    finally:
        snapped.set()
        thread.join(5)
    return seen


def test_a_render_snapshot_during_a_mutating_step_sees_it_whole_or_not_at_all(
    minimal_project, monkeypatch
) -> None:
    ws = _two_tracks(minimal_project)
    seen = _run_step_with_concurrent_edit(
        ws, monkeypatch, lambda live: setattr(live.track_by_id("host"), "fader_db", -6.0)
    )
    assert seen["snapshot"] == (0.0, 0.0)
    assert _gains(ws.project) == (3.0, 3.0)
    assert ws.project.track_by_id("host").fader_db == -6.0


def test_a_step_conflicting_with_a_concurrent_edit_publishes_nothing(
    minimal_project, monkeypatch
) -> None:
    ws = _two_tracks(minimal_project)
    with pytest.raises(ProjectMergeConflict):
        _run_step_with_concurrent_edit(
            ws, monkeypatch, lambda live: setattr(live.track_by_id("guest"), "gain_db", -1.0)
        )
    assert _gains(ws.project) == (0.0, -1.0)
    assert ws.project.pipeline_runs[-1].steps[-1].status == "error"


def test_a_failed_step_still_publishes_its_partial_changes(minimal_project, monkeypatch) -> None:
    ws = _two_tracks(minimal_project)

    def step(work, _defaults):
        work.track_by_id("host").gain_db = 3.0
        raise RuntimeError("boom")

    monkeypatch.setitem(runner_mod._STEP_MAP, "balance_tracks", step)
    with pytest.raises(RuntimeError):
        PipelineRunner(defaults={}).run(ws.project, only_step="balance_tracks")
    assert ws.project.track_by_id("host").gain_db == 3.0


def test_a_step_conflict_after_writing_artifacts_keeps_them_and_fails_the_step(
    minimal_project, monkeypatch
) -> None:
    ws = _two_tracks(minimal_project)
    out = ws.project.artifacts_dir() / "step_output.txt"

    def step(work, _defaults):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("rendered")
        work.track_by_id("guest").gain_db = 3.0
        with project_state_lock(ws.project):
            ws.project.track_by_id("guest").gain_db = -1.0
        return "ok"

    monkeypatch.setitem(runner_mod._STEP_MAP, "balance_tracks", step)
    with pytest.raises(ProjectMergeConflict):
        PipelineRunner(defaults={}).run(ws.project, only_step="balance_tracks")
    assert out.read_text() == "rendered"
    assert _gains(ws.project) == (0.0, -1.0)
    assert ws.project.pipeline_runs[-1].steps[-1].status == "error"


def test_a_failed_publish_after_a_failed_step_keeps_the_steps_error(
    minimal_project, monkeypatch, caplog
) -> None:
    ws = _two_tracks(minimal_project)

    def step(_work, _defaults):
        raise RuntimeError("boom")

    def broken_publish(*_a, **_k):
        raise ValueError("publish broke")

    monkeypatch.setitem(runner_mod._STEP_MAP, "balance_tracks", step)
    monkeypatch.setattr(runner_mod, "publish_step", broken_publish)
    with (
        caplog.at_level(logging.ERROR, logger="podcast_mcp.pipeline.runner"),
        pytest.raises(RuntimeError, match="boom"),
    ):
        PipelineRunner(defaults={}).run(ws.project, only_step="balance_tracks")
    assert "publishing its partial changes failed" in caplog.text
    assert ws.project.pipeline_runs[-1].steps[-1].message == "boom"


def test_a_cancelled_step_publishes_its_partial_changes(minimal_project, monkeypatch) -> None:
    ws = _two_tracks(minimal_project)

    def step(work, _defaults):
        work.track_by_id("host").gain_db = 3.0
        raise CancelledProgress("cancelled")

    monkeypatch.setitem(runner_mod._STEP_MAP, "balance_tracks", step)
    with pytest.raises(CancelledProgress):
        PipelineRunner(defaults={}).run(ws.project, only_step="balance_tracks")
    assert ws.project.track_by_id("host").gain_db == 3.0


def test_a_cancelled_steps_conflicting_changes_are_dropped_with_a_warning(
    minimal_project, monkeypatch, caplog
) -> None:
    ws = _two_tracks(minimal_project)

    def step(work, _defaults):
        work.track_by_id("guest").gain_db = 3.0
        with project_state_lock(ws.project):
            ws.project.track_by_id("guest").gain_db = -1.0
        raise CancelledProgress("cancelled")

    monkeypatch.setitem(runner_mod._STEP_MAP, "balance_tracks", step)
    with (
        caplog.at_level(logging.WARNING, logger="podcast_mcp.pipeline.runner"),
        pytest.raises(CancelledProgress),
    ):
        PipelineRunner(defaults={}).run(ws.project, only_step="balance_tracks")
    assert "were dropped" in caplog.text
    assert _gains(ws.project) == (0.0, -1.0)


def _replace_runs(live) -> None:
    # What adopt_project_state does when a concurrent save_merged adopts the saved runs.
    with project_state_lock(live):
        live.pipeline_runs = [r.model_copy(deep=True) for r in live.pipeline_runs]


def test_the_step_log_follows_pipeline_runs_replaced_during_the_step(
    minimal_project, monkeypatch
) -> None:
    ws = _two_tracks(minimal_project)

    def step(_work, _defaults):
        _replace_runs(ws.project)
        return "done"

    monkeypatch.setitem(runner_mod._STEP_MAP, "balance_tracks", step)
    PipelineRunner(defaults={}).run(ws.project, only_step="balance_tracks")
    log = ws.project.pipeline_runs[-1].steps[-1]
    assert log.message == "done"
    assert log.finished_at is not None


def test_a_failed_steps_log_follows_replaced_pipeline_runs(minimal_project, monkeypatch) -> None:
    ws = _two_tracks(minimal_project)

    def step(_work, _defaults):
        _replace_runs(ws.project)
        raise RuntimeError("boom")

    monkeypatch.setitem(runner_mod._STEP_MAP, "balance_tracks", step)
    with pytest.raises(RuntimeError):
        PipelineRunner(defaults={}).run(ws.project, only_step="balance_tracks")
    log = ws.project.pipeline_runs[-1].steps[-1]
    assert (log.status, log.message) == ("error", "boom")
    assert log.finished_at is not None


def test_live_project_resolves_only_the_marked_step_copy(minimal_project):
    live = load_project(minimal_project)
    work = live.model_copy(deep=True)
    assert live_project(work) is work
    with step_copy(live, work):
        assert live_project(work) is live
        assert live_project(live) is live
    assert live_project(work) is work


def test_a_published_step_shares_no_mutable_state_with_its_copy(minimal_project, monkeypatch):
    ws = _two_tracks(minimal_project)
    kept = {}

    def step(work, _defaults):
        work.track_by_id("host").gain_db = 3.0
        kept["work"] = work
        return "done"

    monkeypatch.setitem(runner_mod._STEP_MAP, "merge_transcript", step)
    PipelineService(ws).run(only_step="merge_transcript")
    assert ws.project.track_by_id("host").gain_db == 3.0
    kept["work"].track_by_id("host").gain_db = 9.0
    assert ws.project.track_by_id("host").gain_db == 3.0


def test_failed_noop_merge_preserves_a_preexisting_adopted_snapshot(minimal_project, monkeypatch):
    ws = ProjectWorkspace.open(minimal_project)
    ws.checkpoint()
    other = ProjectWorkspace.open(minimal_project)
    other.record_snapshot("other writer baseline", force=True)
    index_path = history_index_path(ws.project)
    index_before = load_json_object(index_path)
    snapshots_before = history_snapshot_ids(index_path)

    def fail_commit(_project):
        raise OSError("commit failed")

    monkeypatch.setattr(ws._store, "commit", fail_commit)
    with pytest.raises(OSError, match="commit failed"):
        ws.save_merged(history_label="after unchanged step")

    assert load_json_object(index_path) == index_before
    assert history_snapshot_ids(index_path) == snapshots_before
    assert snapshots_before
    saved = ProjectStore(minimal_project).load()
    assert [entry.label for entry in saved.history.entries] == ["other writer baseline"]
    HistoryManager(ProjectStore(minimal_project)).record(saved, "same state")
    assert len(saved.history.entries) == 1
