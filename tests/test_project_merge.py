"""Three-way merge of saved projects (#426)."""

from __future__ import annotations

import copy
from collections.abc import Callable
from pathlib import Path

import pytest

from podcast_mcp.models import EpisodeProject, MediaAsset, Track, TrackRole
from podcast_mcp.models.render import PipelineRun
from podcast_mcp.models.video import (
    Camera,
    CameraMedia,
    Director,
    Overlay,
    ProgramOutput,
)
from podcast_mcp.project.merge import (
    RERUN_ADVICE,
    ConflictAdvice,
    ProjectMergeConflict,
    merge_project_data,
    merged_project,
    project_merge_data,
)


def _base(tmp_path: Path) -> dict:
    project = EpisodeProject.create("m", str(tmp_path))
    project.tracks = [
        Track(
            id=tid,
            label=tid,
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        )
        for tid in ("host", "guest")
    ]
    return project_merge_data(project)


def _track(data: dict, track_id: str) -> dict:
    return next(t for t in data["timeline"]["tracks"] if t["id"] == track_id)


def _entry(entry_id: str, created_at: str) -> dict:
    return {
        "id": entry_id,
        "label": entry_id,
        "created_at": created_at,
        "snapshot_file": f"{entry_id}.json",
        "operation": None,
        "params": None,
    }


def test_disjoint_changes_both_survive(tmp_path):
    base = _base(tmp_path)
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    _track(theirs, "host")["fader_db"] = -6.0
    _track(ours, "host")["gain_db"] = 2.0
    host = _track(merge_project_data(base, ours, theirs), "host")
    assert host["fader_db"] == -6.0
    assert host["gain_db"] == 2.0


def test_keyed_lists_union_additions(tmp_path):
    base = _base(tmp_path)
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    theirs["review"]["comments"].append(
        {"id": "c1", "body": "hi", "author": "a", "created_at": "t", "timeline_start": 1.0}
    )
    run = PipelineRun(id="r1", started_at="t").model_dump(mode="json", by_alias=True)
    ours["render"]["pipeline_runs"].append(run)
    merged = merge_project_data(base, ours, theirs)
    assert [c["id"] for c in merged["review"]["comments"]] == ["c1"]
    assert [r["id"] for r in merged["render"]["pipeline_runs"]] == ["r1"]
    EpisodeProject.model_validate(merged)


def test_same_value_changed_both_ways_conflicts(tmp_path):
    base = _base(tmp_path)
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    _track(ours, "host")["gain_db"] = 2.0
    _track(theirs, "host")["gain_db"] = 5.0
    with pytest.raises(ProjectMergeConflict) as exc:
        merge_project_data(base, ours, theirs)
    assert "timeline.tracks[host].gain_db" in exc.value.paths


def test_two_edits_that_reseal_a_waiting_range_do_not_conflict(tmp_path):
    base = _base(tmp_path)
    waiting = {"id": "range", "exact_range": {"media_seals": {"host": "before"}}}
    base["editorial"]["edit_decisions"] = [waiting]
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    for side, seal in ((ours, "room tone added"), (theirs, "take pasted")):
        side["editorial"]["edit_decisions"][0]["exact_range"]["media_seals"]["host"] = seal
    _track(ours, "host")["gain_db"] = 2.0
    merged = merge_project_data(base, ours, theirs)
    assert _track(merged, "host")["gain_db"] == 2.0
    [kept] = merged["editorial"]["edit_decisions"]
    assert kept["exact_range"]["media_seals"] == {"host": "room tone added"}


def test_delete_vs_untouched_deletes_and_delete_vs_edit_conflicts(tmp_path):
    base = _base(tmp_path)
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    ours["timeline"]["tracks"] = [_track(ours, "host")]
    merged = merge_project_data(base, ours, theirs)
    assert [t["id"] for t in merged["timeline"]["tracks"]] == ["host"]
    _track(theirs, "guest")["gain_db"] = 3.0
    with pytest.raises(ProjectMergeConflict):
        merge_project_data(base, ours, theirs)


def test_a_change_to_what_the_other_side_took_out_names_what_changed(tmp_path):
    base = _base(tmp_path)
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    for gone, kept in ((ours, theirs), (theirs, ours)):
        gone["timeline"]["tracks"] = [_track(base, "host")]
        kept["timeline"]["tracks"] = copy.deepcopy(base["timeline"]["tracks"])
        _track(kept, "guest")["gain_db"] = 3.0
        with pytest.raises(ProjectMergeConflict) as exc:
            merge_project_data(base, ours, theirs)
        assert exc.value.paths == ["timeline.tracks[guest].gain_db"]


def test_the_transcripts_of_two_recordings_on_one_track_merge(tmp_path):
    base = _base(tmp_path)
    base["transcripts"]["per_track"] = [{"track_id": "host", "source_id": None, "words": []}]
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    ours["transcripts"]["per_track"][0]["words"] = [{"text": "a"}]
    theirs["transcripts"]["per_track"].append({"track_id": "host", "source_id": "b", "words": []})
    rows = merge_project_data(base, ours, theirs)["transcripts"]["per_track"]
    assert [(row["source_id"], len(row["words"])) for row in rows] == [(None, 1), ("b", 0)]


def test_volume_points_from_both_sides_are_in_order(tmp_path):
    base = _base(tmp_path)
    base["mix"]["automation_envelopes"] = [
        {"track_id": "host", "parameter": "volume", "points": [{"id": "a", "time": 9.0}]}
    ]
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    for side, name, at in ((ours, "o", 3.0), (theirs, "t", 12.0)):
        side["mix"]["automation_envelopes"][0]["points"].append({"id": name, "time": at})
    [env] = merge_project_data(base, ours, theirs)["mix"]["automation_envelopes"]
    assert [p["id"] for p in env["points"]] == ["o", "a", "t"]


def _picture(change: Callable[[EpisodeProject], object]) -> dict:
    project = EpisodeProject.create("m", "/shows/m")
    project.meta.created_at = "2026-12-26T00:00:00Z"
    change(project)
    return project_merge_data(project)


def _titles(*names: str) -> Callable[[EpisodeProject], object]:
    rows = [Overlay(id=n, kind="still", ref=n, start=1.0, end=2.0) for n in names]
    return lambda p: setattr(p.timeline.program, "overlays", rows)


def _cameras(*names: str) -> Callable[[EpisodeProject], object]:
    rows = [Camera(id=n, label=n, follows_track_id="host") for n in names]
    return lambda p: setattr(p.timeline, "cameras", rows)


def _files(*names: str) -> Callable[[EpisodeProject], object]:
    camera = Camera(id="a", label="A", follows_track_id="host")
    camera.media = [CameraMedia(id=n, source_id=n) for n in names]
    return lambda p: setattr(p.timeline, "cameras", [camera])


def _formats(*names: str) -> Callable[[EpisodeProject], object]:
    rows = [ProgramOutput(id=n, aspect="16:9") for n in names]
    return lambda p: setattr(p.timeline.program, "outputs", rows)


def _director(**fields: object) -> Callable[[EpisodeProject], object]:
    return lambda p: setattr(p.timeline.program, "director", Director(**fields))


@pytest.mark.parametrize("rows", [_titles, _cameras, _files, _formats])
@pytest.mark.parametrize(
    ("base", "ours", "theirs", "merged"),
    [
        (["old"], [], ["old", "new"], ["new"]),
        (["old"], ["old", "new"], [], ["new"]),
        ([], ["one"], ["two"], ["two", "one"]),
    ],
)
def test_an_empty_list_of_the_picture_merges_like_any_other(rows, base, ours, theirs, merged):
    sides = [_picture(rows(*names)) for names in (base, ours, theirs)]
    assert merge_project_data(*sides) == _picture(rows(*merged))


def test_a_setting_of_the_director_put_back_and_another_one_changed_both_count():
    sides = [
        _picture(_director(enabled=True)),
        _picture(_director()),
        _picture(_director(enabled=True, min_shot_sec=3.0)),
    ]
    assert merge_project_data(*sides) == _picture(_director(min_shot_sec=3.0))


def test_theirs_reorder_kept_when_ours_did_not_reorder(tmp_path):
    base = _base(tmp_path)
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    theirs["timeline"]["tracks"].reverse()
    _track(ours, "host")["gain_db"] = 1.0
    merged = merge_project_data(base, ours, theirs)
    assert [t["id"] for t in merged["timeline"]["tracks"]] == ["guest", "host"]
    assert _track(merged, "host")["gain_db"] == 1.0


def test_envelopes_merge_by_track_and_parameter(tmp_path):
    base = _base(tmp_path)
    base["mix"]["automation_envelopes"] = [
        {"track_id": "host", "parameter": "volume", "points": []}
    ]
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    theirs["mix"]["automation_envelopes"].append(
        {"track_id": "guest", "parameter": "volume", "points": []}
    )
    ours["mix"]["automation_envelopes"][0]["points"] = [{"id": "p1", "time": 1.0, "value": -3.0}]
    merged = merge_project_data(base, ours, theirs)
    envs = {e["track_id"]: e for e in merged["mix"]["automation_envelopes"]}
    assert set(envs) == {"host", "guest"}
    assert len(envs["host"]["points"]) == 1


def test_history_entries_union_sorted_and_cursor_at_tip(tmp_path):
    base = _base(tmp_path)
    base["history"] = {"cursor": 0, "entries": [_entry("e0", "2026-01-01T00:00:00")]}
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    ours["history"]["entries"].append(_entry("ours", "2026-01-01T00:00:03"))
    theirs["history"]["entries"].append(_entry("theirs", "2026-01-01T00:00:02"))
    ours["history"]["cursor"] = theirs["history"]["cursor"] = 1
    history = merge_project_data(base, ours, theirs)["history"]
    assert [e["id"] for e in history["entries"]] == ["e0", "theirs", "ours"]
    assert history["cursor"] == 2


def test_history_cursor_follows_the_side_that_moved(tmp_path):
    base = _base(tmp_path)
    base["history"] = {
        "cursor": 1,
        "entries": [_entry("e0", "2026-01-01T00:00:00"), _entry("e1", "2026-01-01T00:00:01")],
    }
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    theirs["history"]["cursor"] = 0
    _track(ours, "host")["gain_db"] = 1.0
    history = merge_project_data(base, ours, theirs)["history"]
    assert history["entries"][history["cursor"]]["id"] == "e0"


def _two_entry_history(base: dict, cursor: int) -> dict:
    base["history"] = {
        "cursor": cursor,
        "entries": [_entry("e0", "2026-01-01T00:00:00"), _entry("e1", "2026-01-01T00:00:01")],
    }
    return base


def _assert_lineage_conflict(base, ours, theirs):
    with pytest.raises(ProjectMergeConflict) as exc:
        merge_project_data(base, ours, theirs)
    assert "history.lineage" in exc.value.paths


def test_history_truncates_undone_tail_when_theirs_undid_and_ours_recorded(tmp_path):
    base = _two_entry_history(_base(tmp_path), 1)
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    theirs["history"]["cursor"] = 0
    ours["history"]["entries"].append(_entry("s1", "2026-01-01T00:00:02"))
    ours["history"]["cursor"] = 2
    history = merge_project_data(base, ours, theirs)["history"]
    assert [e["id"] for e in history["entries"]] == ["e0", "s1"]
    assert history["cursor"] == 1


def test_history_conflicts_when_theirs_undid_then_recorded(tmp_path):
    base = _two_entry_history(_base(tmp_path), 1)
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    theirs["history"] = {
        "cursor": 1,
        "entries": [_entry("e0", "2026-01-01T00:00:00"), _entry("t1", "2026-01-01T00:00:03")],
    }
    ours["history"]["entries"].append(_entry("s1", "2026-01-01T00:00:02"))
    ours["history"]["cursor"] = 2
    _assert_lineage_conflict(base, ours, theirs)


def test_history_truncates_undone_tail_when_ours_undid_and_theirs_recorded(tmp_path):
    base = _two_entry_history(_base(tmp_path), 1)
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    ours["history"]["cursor"] = 0
    theirs["history"]["entries"].append(_entry("s1", "2026-01-01T00:00:02"))
    theirs["history"]["cursor"] = 2
    history = merge_project_data(base, ours, theirs)["history"]
    assert [e["id"] for e in history["entries"]] == ["e0", "s1"]
    assert history["cursor"] == 1


def test_history_redo_tail_truncated_by_ours_merges_as_deletion(tmp_path):
    base = _two_entry_history(_base(tmp_path), 0)
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    ours["history"] = {
        "cursor": 1,
        "entries": [_entry("e0", "2026-01-01T00:00:00"), _entry("s1", "2026-01-01T00:00:02")],
    }
    history = merge_project_data(base, ours, theirs)["history"]
    assert [e["id"] for e in history["entries"]] == ["e0", "s1"]
    assert history["cursor"] == 1


def test_history_drops_undone_added_entry_when_ours_records_step(tmp_path):
    base = _base(tmp_path)
    base["history"] = {"cursor": 0, "entries": [_entry("e0", "2026-01-01T00:00:00")]}
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    theirs["history"] = {
        "cursor": 0,
        "entries": [
            _entry("e0", "2026-01-01T00:00:00"),
            _entry("t1", "2026-01-01T00:00:01"),
        ],
    }
    ours["history"] = {
        "cursor": 1,
        "entries": [
            _entry("e0", "2026-01-01T00:00:00"),
            _entry("s1", "2026-01-01T00:00:02"),
        ],
    }
    history = merge_project_data(base, ours, theirs)["history"]
    assert [e["id"] for e in history["entries"]] == ["e0", "s1"]
    assert history["cursor"] == 1


def test_history_keeps_cursor_on_e0_when_only_inactive_redo_tail_added(tmp_path):
    base = _base(tmp_path)
    base["history"] = {"cursor": 0, "entries": [_entry("e0", "2026-01-01T00:00:00")]}
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    theirs["history"] = {
        "cursor": 0,
        "entries": [
            _entry("e0", "2026-01-01T00:00:00"),
            _entry("t1", "2026-01-01T00:00:01"),
        ],
    }
    history = merge_project_data(base, ours, theirs)["history"]
    assert [e["id"] for e in history["entries"]] == ["e0", "t1"]
    assert history["cursor"] == 0

    # Symmetric: ours added and undid o1 while theirs stayed at e0.
    sym = merge_project_data(base, theirs, ours)["history"]
    assert [e["id"] for e in sym["entries"]] == ["e0", "t1"]
    assert sym["cursor"] == 0

    # Both sides added-and-undid separate branches: drop ambiguous inactive redo tails.
    ours_undone = copy.deepcopy(base)
    ours_undone["history"] = {
        "cursor": 0,
        "entries": [
            _entry("e0", "2026-01-01T00:00:00"),
            _entry("o1", "2026-01-01T00:00:02"),
        ],
    }
    both = merge_project_data(base, ours_undone, theirs)["history"]
    assert [e["id"] for e in both["entries"]] == ["e0"]
    assert both["cursor"] == 0

    # Undone past entry 0 (cursor=-1) never snaps cursor to the inactive entry.
    past_zero = copy.deepcopy(theirs)
    past_zero["history"]["cursor"] = -1
    at_root = merge_project_data(base, ours, past_zero)["history"]
    assert at_root["cursor"] == -1
    assert [e["id"] for e in at_root["entries"]] == ["e0", "t1"]


def test_unkeyed_lists_conflict_as_a_whole():
    base = {"words": [{"text": "a", "start": 0.0}, {"text": "b", "start": 1.0}]}
    ours = copy.deepcopy(base)
    ours["words"][0]["suppressed"] = True
    theirs = copy.deepcopy(base)
    theirs["words"][1]["text"] = "B"
    with pytest.raises(ProjectMergeConflict) as exc:
        merge_project_data(base, ours, theirs)
    assert exc.value.paths == ["words"]


@pytest.mark.parametrize(
    ("paths", "said"),
    [
        (["timeline.program.shots[shot-0102].end"], "The video changed"),
        (["timeline.clips[c1].timeline_start", "timeline.duration_sec"], "The cuts changed"),
        (["timeline.tracks[host].gain_db"], "A track's settings changed"),
        (["timeline.tracks[host]"], "The tracks changed"),
        (
            ["timeline.clips[c1].gain_db", "timeline.clips[c1].fade_in_ms"],
            "A clip's settings changed",
        ),
        (["timeline.clips[c1]"], "The cuts changed"),
        (["transcripts.per_track[host].words"], "The transcript changed"),
        (["timeline.clips[c1].gain", "mix.automation_envelopes[a/volume]"], "The project changed"),
        (["(merged project is invalid)"], "The project changed"),
        (["timeline.clips[c1].gain", "history.lineage"], "An undo or redo changed the project"),
        (["history.cursor"], "An undo or redo changed the project"),
    ],
)
def test_a_conflict_says_what_changed_and_what_to_do_without_ids(paths, said):
    exc = ProjectMergeConflict(paths)
    assert str(exc) == f"{said} while this was running, so its result wasn't saved. Run it again."
    assert exc.paths == paths


def test_conflict_message_ends_with_the_retry_advice():
    msg = str(ProjectMergeConflict(["mix"], advice=ConflictAdvice(retry="Render it again.")))
    assert msg.endswith("wasn't saved. Render it again.")


def test_undo_redo_advice_replaces_the_retry_only_for_undo_redo_conflicts():
    advice = ConflictAdvice(retry="Render it.", undo_redo="Look first.")
    for path, said in (
        ("history.cursor", "Look first."),
        ("history.lineage", "Look first."),
        ("timeline.tracks[host].gain_db", "Render it."),
    ):
        assert str(ProjectMergeConflict([path], advice=advice)).endswith(f"saved. {said}")
    only_retry = ConflictAdvice(retry="Render it.")
    assert str(ProjectMergeConflict(["history.cursor"], advice=only_retry)).endswith("Render it.")


def test_merge_project_data_puts_the_retry_advice_on_its_conflict(tmp_path):
    base = _base(tmp_path)
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    _track(ours, "host")["gain_db"] = 2.0
    _track(theirs, "host")["gain_db"] = 5.0
    with pytest.raises(ProjectMergeConflict, match=r"\. Render it\.$"):
        merge_project_data(base, ours, theirs, advice=ConflictAdvice(retry="Render it."))


def test_default_conflict_advice_is_to_run_it_again():
    assert ConflictAdvice() == RERUN_ADVICE
    assert RERUN_ADVICE.for_paths(["history.cursor"]) == "Run it again."


def test_history_cursor_moved_both_ways_conflicts_as_undo_redo(tmp_path):
    base = _base(tmp_path)
    base["history"] = {
        "cursor": 2,
        "entries": [
            _entry("e0", "2026-01-01T00:00:00"),
            _entry("e1", "2026-01-01T00:00:01"),
            _entry("e2", "2026-01-01T00:00:02"),
        ],
    }
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    ours["history"]["cursor"] = 0
    theirs["history"]["cursor"] = 1
    with pytest.raises(ProjectMergeConflict) as exc:
        merge_project_data(base, ours, theirs)
    assert "history.cursor" in exc.value.paths
    assert str(exc.value).startswith("An undo or redo changed the project")


def test_merged_project_validates_disjoint_changes(tmp_path):
    base = _base(tmp_path)
    ours, theirs = copy.deepcopy(base), copy.deepcopy(base)
    _track(theirs, "host")["fader_db"] = -6.0
    _track(ours, "host")["gain_db"] = 2.0
    project = merged_project(base, ours, theirs)
    assert isinstance(project, EpisodeProject)
    assert project.track_by_id("host").fader_db == -6.0
    assert project.track_by_id("host").gain_db == 2.0


def test_merged_project_rejects_an_invalid_merge(tmp_path, monkeypatch):
    from podcast_mcp.project import merge as project_merge

    base = _base(tmp_path)
    monkeypatch.setattr(
        project_merge, "merge_project_data", lambda _b, _o, theirs, **_kw: {**theirs, "history": 5}
    )
    with pytest.raises(ProjectMergeConflict, match="The project changed") as exc:
        merged_project(base, copy.deepcopy(base), copy.deepcopy(base))
    assert exc.value.paths == ["(merged project is invalid)"]


@pytest.fixture
def merged_write_scope():
    from podcast_mcp.project.store import WriteGrantKind, write_grant

    with write_grant(WriteGrantKind.DISPATCHER):
        yield


@pytest.mark.parametrize("concurrent", [False, True])
def test_merged_workspace_save_certifies_its_persisted_revision(
    tmp_path, concurrent, merged_write_scope
):
    from podcast_mcp.models import load_project, save_project
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.util.project_state import file_revision

    project = EpisodeProject.create("revision", str(tmp_path))
    project.tracks = [
        Track(
            id="host", label="Host", role=TrackRole.DIALOGUE, media=MediaAsset(path="raw/host.wav")
        )
    ]
    project.ensure_dirs()
    path = save_project(project)
    workspace = ProjectWorkspace.open(path)
    workspace.checkpoint()
    if concurrent:
        other = ProjectWorkspace.open(path)
        with other.transaction():
            other.project.tracks[0].fader_db = -6
            other.save()
    workspace.project.tracks[0].gain_db = 2
    revision = workspace.save_merged()
    assert revision == file_revision(path)
    assert workspace.loaded_file_revision is None
    assert load_project(path).tracks[0].gain_db == 2
    assert workspace.project.tracks[0].fader_db == (-6 if concurrent else 0)


@pytest.mark.parametrize("landed", [False, True])
def test_failed_merged_workspace_save_does_not_certify_a_revision(
    tmp_path, monkeypatch, landed, merged_write_scope
):
    from podcast_mcp.models import save_project
    from podcast_mcp.project.store import ProjectStore
    from podcast_mcp.services.app import ProjectWorkspace

    project = EpisodeProject.create("revision", str(tmp_path))
    project.ensure_dirs()
    path = save_project(project)
    workspace = ProjectWorkspace.open(path)
    workspace.checkpoint()

    def fail_phase(_store, *_args):
        raise RuntimeError("controlled commit failure")

    phase = "_remove_pruned_snapshots" if landed else "_sync_history_index_to_project"
    monkeypatch.setattr(ProjectStore, phase, fail_phase)
    with pytest.raises(RuntimeError, match="controlled commit failure"):
        workspace.save_merged()
    assert workspace.loaded_file_revision is None
