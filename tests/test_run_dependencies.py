"""Tests for #7501: dependency-aware undo/redo during pipeline, render and export runs."""

from __future__ import annotations

import copy
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.edits.timeline_moves import CutOut
from podcast_mcp.models import (
    ChapterMarker,
    Clip,
    EpisodeProject,
    TimelineComment,
    Track,
    TrackRole,
    load_project,
)
from podcast_mcp.models.actor import HostPerson
from podcast_mcp.pipeline import runner as runner_mod
from podcast_mcp.pipeline.run_dependencies import (
    NON_PIPELINE_RUN_FACETS,
    STEP_INPUT_FACETS,
    changed_project_facets,
    run_input_facets,
    step_input_facets,
)
from podcast_mcp.pipeline.step_defs import STEP_DEFS
from podcast_mcp.pipeline.step_publish import publish_step
from podcast_mcp.project.merge import (
    HISTORY_LINEAGE_CONFLICT,
    ProjectMergeConflict,
    history_has_base_id,
    merge_project_data,
    project_merge_data,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.document.history_results import HistoryMoveResult, InvalidatedRunNotice
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.handlers.history import _host_only_fields
from podcast_mcp.services.jobs.job import StepTiming
from podcast_mcp.services.jobs.manager import shared_job_manager
from podcast_mcp.services.pipeline import PipelineService
from podcast_mcp.util.export_marker import (
    ActiveRunScope,
    active_merge_runs,
    merge_base_marker,
    merge_base_markers_dir,
)
from podcast_mcp.util.file_locks import exclusive_file_lock


def _two_tracks(project_path: Path) -> ProjectWorkspace:
    ws = ProjectWorkspace.open(project_path)
    ws.project.tracks = [
        Track(id="host", label="Host", role=TrackRole.DIALOGUE),
        Track(id="guest", label="Guest", role=TrackRole.DIALOGUE),
    ]
    ws.project.clips = [
        Clip(id="c-host", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0),
        Clip(id="c-guest", track_id="guest", source_start=0.0, source_end=10.0, timeline_start=0.0),
    ]
    ws.project.timeline.duration_sec = 10.0
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.save()
        ws.record_snapshot("initial two tracks", force=True)
    return ws


def _mutate(ws: ProjectWorkspace, label: str, fn: Any) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate(f"before {label}", f"after {label}", fn)


def _undo(project_path: Path) -> Any:
    with write_grant(WriteGrantKind.DISPATCHER):
        return HistoryService(ProjectWorkspace.open(project_path)).undo()


def _redo(project_path: Path) -> Any:
    with write_grant(WriteGrantKind.DISPATCHER):
        return HistoryService(ProjectWorkspace.open(project_path)).redo()


def _entry(entry_id: str, created_at: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": entry_id,
        "label": f"step {entry_id}",
        "created_at": created_at,
        "snapshot_file": f"history/snapshots/{entry_id}.json",
        **extra,
    }


def _minimal_merge_dict() -> dict[str, Any]:
    return {
        "version": "2.42",
        "meta": {"name": "Ep 1", "workspace_dir": "/tmp/ws", "created_at": "2026-01-01T00:00:00"},
        "sources": [],
        "timeline": {
            "duration_sec": 10.0,
            "tracks": [
                {"id": "host", "name": "Host", "role": "dialogue", "fader_db": 0.0, "gain_db": 0.0},
                {"id": "music", "name": "Music", "role": "music", "fader_db": 0.0, "gain_db": 0.0},
            ],
            "clips": [],
            "cameras": [],
            "program": {},
        },
        "editorial": {
            "edit_decisions": [],
            "edit_log": [],
            "chapters": [],
            "sound_actions": [],
        },
        "transcripts": {"tracks": []},
        "mix": {"processing_chains": [], "automation_envelopes": []},
        "render": {"last_completed_step": None, "pipeline_runs": [], "invalidations": []},
        "social": {"clip_candidates": []},
        "feed": {"show_id": None, "pins": {}},
        "review": {"comments": [], "versions": [], "active_version_id": None},
        "history": {"cursor": 0, "entries": [_entry("e0", "2026-01-01T00:00:00")]},
        "document_sync": {},
        "setup": {},
    }


def test_step_input_facets_covers_every_step_def() -> None:
    assert set(STEP_INPUT_FACETS) == set(STEP_DEFS)
    for audio_only in ("ingest_tracks", "fill_gate_holes", "compress_tracks"):
        assert STEP_INPUT_FACETS[audio_only] == frozenset({"media", "audio"})
    for audio_transcripts in ("clean_audio", "balance_tracks"):
        assert STEP_INPUT_FACETS[audio_transcripts] == frozenset({"media", "audio", "transcripts"})
    for stem_step in ("render_dialogue_stems", "assemble_timeline"):
        assert STEP_INPUT_FACETS[stem_step] == frozenset(
            {"media", "audio", "transcripts", "decisions"}
        )
    mix_expected = frozenset({"media", "audio", "mix_levels", "transcripts", "decisions"})
    assert STEP_INPUT_FACETS["mix_with_music"] == mix_expected
    assert STEP_INPUT_FACETS["master_loudness"] == mix_expected
    assert NON_PIPELINE_RUN_FACETS["render_preview"] == mix_expected
    assert NON_PIPELINE_RUN_FACETS["export"] == STEP_INPUT_FACETS["export_deliverables"]
    assert NON_PIPELINE_RUN_FACETS["render_final"] == STEP_INPUT_FACETS["export_deliverables"]
    assert {"transcripts", "decisions", "chapters", "podcast", "speaker_context", "mix_levels"} <= (
        NON_PIPELINE_RUN_FACETS["render_final"]
    )
    assert "audio" in step_input_facets("unknown_step_name")
    assert run_input_facets("pipeline", []) == frozenset()
    assert run_input_facets("pipeline", ["balance_tracks"]) == frozenset(
        {"media", "audio", "transcripts"}
    )
    assert "export_deliverables" in STEP_INPUT_FACETS
    assert STEP_INPUT_FACETS["export_deliverables"] <= run_input_facets("pipeline", None)
    assert run_input_facets("export") == STEP_INPUT_FACETS["export_deliverables"]
    assert "video" in run_input_facets("unknown_run_kind")


def test_changed_project_facets_classifies_sections() -> None:
    base = _minimal_merge_dict()
    assert changed_project_facets(base, copy.deepcopy(base)) == frozenset()

    # Non-editable metadata changes produce no facets.
    meta_only = copy.deepcopy(base)
    meta_only["history"]["cursor"] = -1
    meta_only["meta"]["created_at"] = "2026-02-02T00:00:00"
    meta_only["render"]["last_completed_step"] = "balance_tracks"
    meta_only["render"]["pipeline_runs"].append({"id": "r1"})
    meta_only["review"]["versions"].append({"id": "v1"})
    meta_only["document_sync"]["last_command"] = {"id": "c1"}
    meta_only["version"] = "2.99"
    assert changed_project_facets(base, meta_only) == frozenset()

    # Track fader / pan -> mix_levels only.
    fader = copy.deepcopy(base)
    fader["timeline"]["tracks"][0]["fader_db"] = -4.0
    assert changed_project_facets(base, fader) == frozenset({"mix_levels"})

    # Track rename -> speaker_context only.
    renamed = copy.deepcopy(base)
    renamed["timeline"]["tracks"][0]["name"] = "Alice"
    assert changed_project_facets(base, renamed) == frozenset({"speaker_context"})

    # Track gain_db -> audio.
    gain = copy.deepcopy(base)
    gain["timeline"]["tracks"][0]["gain_db"] = 2.0
    assert changed_project_facets(base, gain) == frozenset({"audio"})

    # Track reorder / add -> audio + speaker_context + transcripts.
    reordered = copy.deepcopy(base)
    reordered["timeline"]["tracks"].reverse()
    assert changed_project_facets(base, reordered) == frozenset(
        {"audio", "speaker_context", "transcripts"}
    )

    # Sources -> media + audio.
    src = copy.deepcopy(base)
    src["sources"].append({"id": "s1", "path": "a.wav"})
    assert changed_project_facets(base, src) == frozenset({"media", "audio"})

    # Video cameras / program -> video only.
    vid = copy.deepcopy(base)
    vid["timeline"]["cameras"].append({"id": "cam1"})
    assert changed_project_facets(base, vid) == frozenset({"video"})

    # Mix automation envelopes: volume (any rendered track) -> audio + mix_levels; pan -> mix_levels.
    dial_env = copy.deepcopy(base)
    dial_env["mix"]["automation_envelopes"].append(
        {"track_id": "host", "parameter": "volume", "points": []}
    )
    assert changed_project_facets(base, dial_env) == frozenset({"audio", "mix_levels"})

    music_env = copy.deepcopy(base)
    music_env["mix"]["automation_envelopes"].append(
        {"track_id": "music", "parameter": "volume", "points": []}
    )
    assert changed_project_facets(base, music_env) == frozenset({"audio", "mix_levels"})

    pan_env = copy.deepcopy(base)
    pan_env["mix"]["automation_envelopes"].append(
        {"track_id": "music", "parameter": "pan", "points": []}
    )
    assert changed_project_facets(base, pan_env) == frozenset({"mix_levels"})

    # Processing chains on any rendered track -> audio + mix_levels.
    music_chain = copy.deepcopy(base)
    music_chain["mix"]["processing_chains"].append({"track_id": "music", "effects": []})
    assert changed_project_facets(base, music_chain) == frozenset({"audio", "mix_levels"})

    # Extra unknown mix keys -> mix_levels only.
    mix_other = copy.deepcopy(base)
    mix_other["mix"]["custom_bus_trim"] = -2.0
    assert changed_project_facets(base, mix_other) == frozenset({"mix_levels"})

    # Transcripts, chapters, decisions, setup, podcast, review, social, unknown.
    tr = copy.deepcopy(base)
    tr["transcripts"]["tracks"].append({"track_id": "host"})
    assert changed_project_facets(base, tr) == frozenset({"transcripts"})

    chap = copy.deepcopy(base)
    chap["editorial"]["chapters"].append({"time": 0.0, "title": "Intro"})
    assert changed_project_facets(base, chap) == frozenset({"chapters"})

    dec = copy.deepcopy(base)
    dec["editorial"]["edit_decisions"].append({"id": "d1"})
    assert changed_project_facets(base, dec) == frozenset({"decisions"})

    beds = copy.deepcopy(base)
    beds["editorial"]["room_tone_beds"] = [{"id": "b1"}]
    assert changed_project_facets(base, beds) == frozenset({"audio"})

    setup = copy.deepcopy(base)
    setup["setup"]["notes"] = "guest bio"
    assert changed_project_facets(base, setup) == frozenset({"speaker_context"})

    pod = copy.deepcopy(base)
    pod["feed"]["show_id"] = "show-1"
    assert changed_project_facets(base, pod) == frozenset({"podcast"})

    title = copy.deepcopy(base)
    title["meta"]["name"] = "Renamed Episode"
    assert changed_project_facets(base, title) == frozenset({"podcast"})

    rev = copy.deepcopy(base)
    rev["review"]["comments"].append({"id": "c1", "text": "nice"})
    assert changed_project_facets(base, rev) == frozenset({"review"})

    soc = copy.deepcopy(base)
    soc["social"]["clip_candidates"].append({"id": "sc1"})
    assert changed_project_facets(base, soc) == frozenset({"social"})

    unk = copy.deepcopy(base)
    unk["brand_new_section"] = {"x": 1}
    assert changed_project_facets(base, unk) == frozenset({"audio", "mix_levels"})


def test_changed_project_facets_defensive_branches() -> None:
    base = _minimal_merge_dict()

    # Non-mapping top-level sections fall back conservatively.
    for section, expected in (
        ("timeline", frozenset({"audio"})),
        ("mix", frozenset({"audio", "mix_levels"})),
        ("editorial", frozenset({"audio"})),
        ("render", frozenset({"audio"})),
        ("review", frozenset({"review"})),
        ("meta", frozenset()),
    ):
        mutated = copy.deepcopy(base)
        mutated[section] = "unexpected"
        assert changed_project_facets(base, mutated) == expected

    # Timeline non-tracks audio key (e.g. clips) and non-list/malformed tracks.
    clips = copy.deepcopy(base)
    clips["timeline"]["clips"].append({"id": "c1"})
    assert changed_project_facets(base, clips) == frozenset({"audio"})

    bad_tracks = copy.deepcopy(base)
    bad_tracks["timeline"]["tracks"] = "not-a-list"
    assert changed_project_facets(base, bad_tracks) == frozenset(
        {"audio", "speaker_context", "transcripts"}
    )

    no_id_tracks = copy.deepcopy(base)
    no_id_tracks["timeline"]["tracks"] = [{"name": "orphan"}]
    assert changed_project_facets(base, no_id_tracks) == frozenset(
        {"audio", "speaker_context", "transcripts"}
    )

    # Non-list / non-mapping automation_envelopes and unchanged envelope entry alongside changed one.
    bad_env_list = copy.deepcopy(base)
    bad_env_list["mix"]["automation_envelopes"] = "not-a-list"
    assert changed_project_facets(base, bad_env_list) == frozenset({"audio", "mix_levels"})

    bad_env_item = copy.deepcopy(base)
    bad_env_item["mix"]["automation_envelopes"] = ["not-a-mapping"]
    assert changed_project_facets(base, bad_env_item) == frozenset({"audio", "mix_levels"})

    same_and_changed = copy.deepcopy(base)
    same_and_changed["mix"]["automation_envelopes"] = [
        {"track_id": "host", "parameter": "volume", "points": []},
        {"track_id": "music", "parameter": "pan", "points": []},
    ]
    after_pan = copy.deepcopy(same_and_changed)
    after_pan["mix"]["automation_envelopes"][1]["points"] = [
        {"id": "p1", "time": 0.0, "value": 0.5}
    ]
    assert changed_project_facets(same_and_changed, after_pan) == frozenset({"mix_levels"})

    # Render non-bookkeeping key -> audio.
    render_setting = copy.deepcopy(base)
    render_setting["render"]["sample_rate"] = 48000
    assert changed_project_facets(base, render_setting) == frozenset({"audio"})


def test_merge_history_handles_undo_redo_and_pruning() -> None:
    base = _minimal_merge_dict()
    base["history"] = {
        "cursor": 1,
        "entries": [_entry("e0", "2026-01-01T00:00:00"), _entry("e1", "2026-01-01T00:00:01")],
    }
    assert history_has_base_id(base["history"], base["history"])
    assert history_has_base_id({"cursor": -1, "entries": []}, base["history"])

    # Concurrent Undo: theirs moved cursor back to e0 while ours added s1.
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    theirs["history"]["cursor"] = 0
    theirs["history"]["entries"][1]["undone_by"] = "host"
    ours["history"]["entries"].append(_entry("s1", "2026-01-01T00:00:02"))
    ours["history"]["cursor"] = 2
    merged = merge_project_data(base, ours, theirs)["history"]
    assert [e["id"] for e in merged["entries"]] == ["e0", "s1"]
    assert merged["cursor"] == 1

    # Concurrent Redo: base cursor at e0 with e1 in redo tail; ours recorded s1 (truncating e1)
    # while theirs redid e1.
    redo_base = _minimal_merge_dict()
    redo_base["history"] = {
        "cursor": 0,
        "entries": [
            _entry("e0", "2026-01-01T00:00:00"),
            _entry("e1", "2026-01-01T00:00:01", undone_by="host"),
            _entry("e2", "2026-01-01T00:00:02", undone_by="host"),
        ],
    }
    redo_ours, redo_theirs = copy.deepcopy(redo_base), copy.deepcopy(redo_base)
    redo_ours["history"] = {
        "cursor": 1,
        "entries": [_entry("e0", "2026-01-01T00:00:00"), _entry("s1", "2026-01-01T00:00:03")],
    }
    redo_theirs["history"]["cursor"] = 1
    redo_theirs["history"]["entries"][1]["params"] = {"note": "redone"}
    redo_merged = merge_project_data(redo_base, redo_ours, redo_theirs)["history"]
    assert [e["id"] for e in redo_merged["entries"]] == ["e0", "e1", "s1"]
    assert redo_merged["cursor"] == 2
    assert redo_merged["entries"][1]["params"] == {"note": "redone"}

    # Pruned/truncated base_id still conflicts with history.lineage.
    pruned_theirs = copy.deepcopy(base)
    pruned_theirs["history"] = {
        "cursor": 0,
        "entries": [_entry("e0", "2026-01-01T00:00:00")],
    }
    assert not history_has_base_id(base["history"], pruned_theirs["history"])
    with pytest.raises(ProjectMergeConflict) as exc:
        merge_project_data(base, ours, pruned_theirs)
    assert HISTORY_LINEAGE_CONFLICT in exc.value.paths


def test_publish_step_allows_unrelated_undo_and_blocks_dependent_undo(
    minimal_project: Path,
) -> None:
    # Non-cutting step (moves=[]): unrelated fader undo during render_dialogue_stems succeeds.
    ws = _two_tracks(minimal_project)
    _mutate(ws, "fader", lambda p: setattr(p.track_by_id("host"), "fader_db", -5.0))
    base = project_merge_data(ws.project)
    work = ws.project.model_copy(deep=True)
    work.track_by_id("guest").gain_db = 2.0
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    publish_step(ws.project, base, work, [], step_name="render_dialogue_stems")
    assert ws.project.track_by_id("host").fader_db == 0.0
    assert ws.project.track_by_id("guest").gain_db == 2.0

    # Non-cutting step (moves=[]): dependent audio undo during render_dialogue_stems conflicts.
    ws2 = _two_tracks(minimal_project)
    _mutate(ws2, "gain", lambda p: setattr(p.track_by_id("host"), "gain_db", 4.0))
    base2 = project_merge_data(ws2.project)
    work2 = ws2.project.model_copy(deep=True)
    work2.track_by_id("guest").gain_db = 1.5
    with write_grant(WriteGrantKind.DISPATCHER):
        ws2.undo()
    with pytest.raises(ProjectMergeConflict) as exc:
        publish_step(ws2.project, base2, work2, [], step_name="render_dialogue_stems")
    assert exc.value.paths == [HISTORY_LINEAGE_CONFLICT]

    # Cutting step (moves non-empty): unrelated comment undo during tighten_from_transcript succeeds.
    ws3 = _two_tracks(minimal_project)
    _mutate(
        ws3,
        "comment",
        lambda p: p.review.comments.append(
            TimelineComment(
                id="cm1",
                body="check",
                author="host",
                created_at="2026-01-01T00:00:00Z",
                timeline_start=1.0,
            )
        ),
    )
    base3 = project_merge_data(ws3.project)
    work3 = ws3.project.model_copy(deep=True)
    for clip in work3.clips:
        clip.source_end = 8.0
    work3.timeline.duration_sec = 8.0
    with write_grant(WriteGrantKind.DISPATCHER):
        ws3.undo()
    moves = [CutOut(spans=((8.0, 10.0),), track_ids=("host", "guest"))]
    publish_step(ws3.project, base3, work3, moves, step_name="tighten_from_transcript")
    assert ws3.project.review.comments == []
    assert ws3.project.clips[0].source_end == 8.0

    # Cutting step: dependent chapter undo during focus_from_transcript conflicts.
    ws4 = _two_tracks(minimal_project)
    _mutate(
        ws4,
        "chapter",
        lambda p: p.editorial.chapters.append(ChapterMarker(time=0.0, title="Intro")),
    )
    base4 = project_merge_data(ws4.project)
    work4 = ws4.project.model_copy(deep=True)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws4.undo()
    with pytest.raises(ProjectMergeConflict) as exc4:
        publish_step(ws4.project, base4, work4, moves, step_name="focus_from_transcript")
    assert exc4.value.paths == [HISTORY_LINEAGE_CONFLICT]


def test_pipeline_survives_unrelated_undo_and_post_run_undo_never_resurrects(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _two_tracks(minimal_project)
    other = ProjectWorkspace.open(minimal_project)
    _mutate(
        other,
        "comment",
        lambda p: p.review.comments.append(
            TimelineComment(
                id="cm1",
                body="note",
                author="host",
                created_at="2026-01-01T00:00:00Z",
                timeline_start=2.0,
            )
        ),
    )
    ws.reload()

    def balance_step(work: EpisodeProject, _defaults: dict[str, Any]) -> str:
        _undo(minimal_project)
        work.track_by_id("guest").gain_db = 2.5
        return "balanced"

    monkeypatch.setitem(runner_mod._STEP_MAP, "balance_tracks", balance_step)
    PipelineService(ws).run(only_step="balance_tracks")

    saved = load_project(minimal_project)
    assert saved.review.comments == []
    assert saved.track_by_id("guest").gain_db == 2.5
    assert saved.last_completed_step == "balance_tracks"

    # Undo after the run reverts balance_tracks and never resurrects the undone comment.
    _undo(minimal_project)
    after_undo = load_project(minimal_project)
    assert after_undo.review.comments == []
    assert after_undo.track_by_id("guest").gain_db == 0.0


def test_pipeline_survives_unrelated_redo_and_keeps_redone_state(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _two_tracks(minimal_project)
    other = ProjectWorkspace.open(minimal_project)
    _mutate(other, "fader", lambda p: setattr(p.track_by_id("host"), "fader_db", -4.0))
    _undo(minimal_project)
    ws.reload()

    def balance_step(work: EpisodeProject, _defaults: dict[str, Any]) -> str:
        _redo(minimal_project)
        work.track_by_id("guest").gain_db = 1.5
        return "balanced"

    monkeypatch.setitem(runner_mod._STEP_MAP, "balance_tracks", balance_step)
    PipelineService(ws).run(only_step="balance_tracks")

    saved = load_project(minimal_project)
    assert saved.track_by_id("host").fader_db == -4.0
    assert saved.track_by_id("guest").gain_db == 1.5

    # Undo reverts balance_tracks while preserving the redone fader.
    _undo(minimal_project)
    after_undo = load_project(minimal_project)
    assert after_undo.track_by_id("host").fader_db == -4.0
    assert after_undo.track_by_id("guest").gain_db == 0.0


def test_pipeline_rejects_external_dependent_undo_safely(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _two_tracks(minimal_project)
    other = ProjectWorkspace.open(minimal_project)
    _mutate(other, "gain", lambda p: setattr(p.track_by_id("host"), "gain_db", 3.0))
    ws.reload()

    def balance_step(work: EpisodeProject, _defaults: dict[str, Any]) -> str:
        _undo(minimal_project)
        work.track_by_id("guest").gain_db = 2.0
        return "balanced"

    monkeypatch.setitem(runner_mod._STEP_MAP, "balance_tracks", balance_step)
    with pytest.raises(ProjectMergeConflict) as exc:
        PipelineService(ws).run(only_step="balance_tracks")
    assert exc.value.paths == [HISTORY_LINEAGE_CONFLICT]

    saved = load_project(minimal_project)
    assert saved.track_by_id("host").gain_db == 0.0
    assert saved.track_by_id("guest").gain_db == 0.0
    assert saved.last_completed_step != "balance_tracks"


def test_active_merge_runs_tracks_scope_progress_and_fallback(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    workspace = ws.project.workspace_path()
    assert active_merge_runs(workspace) == []

    scope = ActiveRunScope(
        kind="pipeline",
        steps=["clean_audio", "balance_tracks"],
        completed_steps=0,
        job_id="job-1",
        from_step="clean_audio",
    )
    with merge_base_marker(ws.project, scope=scope) as handle:
        runs = active_merge_runs(workspace)
        assert len(runs) == 1
        assert runs[0]["kind"] == "pipeline"
        assert runs[0]["completed_steps"] == 0
        assert runs[0]["job_id"] == "job-1"
        handle.mark_step_completed()
        assert active_merge_runs(workspace)[0]["completed_steps"] == 1
    assert active_merge_runs(workspace) == []

    # Held .lock without sibling .json falls back conservatively to pipeline/None.
    lock_path = merge_base_markers_dir(workspace) / "bare.lock"
    lock = exclusive_file_lock(lock_path)
    lock.acquire(timeout=2)
    try:
        runs = active_merge_runs(workspace)
        assert runs == [{"kind": "pipeline", "steps": None}]
    finally:
        lock.release()
        lock_path.unlink(missing_ok=True)


def test_live_job_cancelled_immediately_on_dependent_undo_and_redo_but_not_unrelated_undo(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _two_tracks(minimal_project)
    _mutate(ws, "fader", lambda p: setattr(p.track_by_id("host"), "fader_db", -6.0))
    _mutate(ws, "gain", lambda p: setattr(p.track_by_id("host"), "gain_db", 3.0))

    entered = threading.Event()
    release = threading.Event()

    def slow_balance(_work: EpisodeProject, _defaults: dict[str, Any]) -> str:
        entered.set()
        release.wait(timeout=5)
        return "done"

    monkeypatch.setitem(runner_mod._STEP_MAP, "balance_tracks", slow_balance)
    jobs = shared_job_manager(reset=True)
    job = jobs.start(minimal_project, only_step="balance_tracks", unattended=True)
    assert entered.wait(timeout=5)

    try:
        # Dependent Undo (host.gain_db -> audio) cancels live job immediately.
        undo_res = _undo(minimal_project)
        assert isinstance(undo_res, HistoryMoveResult)
        assert isinstance(undo_res.invalidated_run, InvalidatedRunNotice)
        assert undo_res.invalidated_run.kind == "pipeline"
        assert undo_res.invalidated_run.job_id == job.id
        assert undo_res.invalidated_run.only_step == "balance_tracks"
        assert undo_res.invalidated_run.can_rerun is True
        assert "Undid a change the running processing used" in undo_res.invalidated_run.message
        assert job.cancel_requested is True
        assert job.invalidated_reason == undo_res.invalidated_run.message
        assert job.cancelled_message() == undo_res.invalidated_run.message
    finally:
        release.set()
        jobs.wait(job, timeout=5)
    assert job.status == "cancelled"
    assert job.message == undo_res.invalidated_run.message

    # Start another balance_tracks job; dependent Redo cancels it with "Redid".
    entered.clear()
    release.clear()
    job_redo = jobs.start(minimal_project, only_step="balance_tracks", unattended=True)
    assert entered.wait(timeout=5)
    try:
        redo_res = _redo(minimal_project)
        assert redo_res.invalidated_run is not None
        assert "Redid a change the running processing used" in redo_res.invalidated_run.message
        assert job_redo.cancel_requested is True
    finally:
        release.set()
        jobs.wait(job_redo, timeout=5)
    assert job_redo.status == "cancelled"

    # Undo gain_db while no job is running, leaving fader_db at tip; then run balance_tracks
    # and undo fader_db (mix_levels) -> job must stay alive and complete cleanly!
    _undo(minimal_project)
    entered.clear()
    release.clear()
    job_ok = jobs.start(minimal_project, only_step="balance_tracks", unattended=True)
    assert entered.wait(timeout=5)
    try:
        unrelated = _undo(minimal_project)
        assert unrelated.invalidated_run is None
        assert "invalidated_run" not in unrelated.model_dump()
        assert job_ok.cancel_requested is False
    finally:
        release.set()
        jobs.wait(job_ok, timeout=5)
    assert job_ok.status == "ok"


def test_completed_steps_do_not_invalidate_later_audio_only_steps(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _two_tracks(minimal_project)
    _mutate(ws, "rename", lambda p: setattr(p.track_by_id("host"), "label", "Host 2"))

    entered = threading.Event()
    release = threading.Event()

    def slow_run(_self: PipelineService, **_kwargs: Any) -> Any:
        entered.set()
        release.wait(timeout=5)
        from podcast_mcp.services.pipeline import PipelineRunResult

        return PipelineRunResult(last_step="balance_tracks", steps=[])

    monkeypatch.setattr(PipelineService, "run", slow_run)
    jobs = shared_job_manager(reset=True)
    # Run from merge_transcript, skipping everything except merge_transcript + balance_tracks.
    skip = [
        name for name in runner_mod.STEP_NAMES if name not in {"merge_transcript", "balance_tracks"}
    ]
    job = jobs.start(
        minimal_project, from_step="merge_transcript", skip_steps=skip, unattended=True
    )
    assert entered.wait(timeout=5)
    try:
        # Mark merge_transcript already completed; only balance_tracks remains.
        with job._lock:
            job.steps.append(
                StepTiming(name="merge_transcript", started_at=time.monotonic(), status="ok")
            )
        res = _undo(minimal_project)
        assert res.invalidated_run is None
        assert job.cancel_requested is False
    finally:
        release.set()
        jobs.wait(job, timeout=5)
    assert job.status == "ok"


def test_external_run_marker_reports_needs_rerun_and_host_only_stripping(
    minimal_project: Path,
) -> None:
    ws = _two_tracks(minimal_project)
    _mutate(ws, "fader", lambda p: setattr(p.track_by_id("host"), "fader_db", -3.0))
    shared_job_manager(reset=True)
    scope = ActiveRunScope(kind="export")
    with merge_base_marker(ws.project, scope=scope):
        doc = DocumentSyncService.open(minimal_project)
        head = doc.project.history.head_id()
        reply = doc.submit(
            DocumentCommand(
                command_id="cmd-undo-ext",
                client_id="host-ui",
                client_seq=1,
                role="host",
                type="UndoHistory",
                payload={"expected_head_id": head, "rerender": False},
            ),
            actor=HostPerson("studio", "host-ui"),
        )
        assert reply["ok"] is True
        inv = reply.get("invalidated_run")
        assert isinstance(inv, dict)
        assert inv["kind"] == "export"
        assert "needs to be run again." in inv["message"]

    # Guests never receive invalidated_run.
    guest_ws = ProjectWorkspace.open(minimal_project, share_author="share:g1")
    assert "invalidated_run" in _host_only_fields(guest_ws)
    assert "invalidated_run" not in _host_only_fields(ws)


def test_cli_undo_and_redo_echo_invalidated_run_message(minimal_project: Path) -> None:
    from typer.testing import CliRunner

    from podcast_mcp.cli.main import app

    ws = _two_tracks(minimal_project)
    _mutate(ws, "fader", lambda p: setattr(p.track_by_id("host"), "fader_db", -3.0))
    shared_job_manager(reset=True)
    runner = CliRunner()
    with merge_base_marker(ws.project, scope=ActiveRunScope(kind="export")):
        undo_out = runner.invoke(app, ["undo", "--project", str(minimal_project)])
        assert undo_out.exit_code == 0, undo_out.output
        assert "The running export used this change and needs to be run again." in undo_out.output
        redo_out = runner.invoke(app, ["redo", "--project", str(minimal_project)])
        assert redo_out.exit_code == 0, redo_out.output
        assert "The running export used this change and needs to be run again." in redo_out.output
