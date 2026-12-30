from __future__ import annotations

import json
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.models import EditDecision, EditDecisionType
from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.project import store as store_mod
from podcast_mcp.project.history import HistoryManager, run_mutation
from podcast_mcp.project.invariants import ProjectInvariantError
from podcast_mcp.project.store import (
    HistoryMatch,
    WriteGrantKind,
    history_index_path,
    history_snapshot_ids,
    match_history_to_project,
    read_history_index,
    write_grant,
)
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic


@pytest.fixture(autouse=True)
def _dispatcher_write_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _decision(id_: str) -> EditDecision:
    return EditDecision(id=id_, track_id="host", type=EditDecisionType.REMOVE, start=0, end=1)


def _spy_history_io(monkeypatch: pytest.MonkeyPatch, index_path: Path) -> dict[str, int]:
    counts = {"index_reads": 0, "index_writes": 0, "snapshot_reads": 0}
    real_load = load_json_object
    real_write = write_json_atomic
    real_read_snapshot = store_mod.read_history_snapshot

    def spy_load(path: Path):
        if Path(path) == index_path:
            counts["index_reads"] += 1
        return real_load(path)

    def spy_write(path: Path, payload: dict) -> None:
        if Path(path) == index_path:
            counts["index_writes"] += 1
        real_write(path, payload)

    def spy_read_snapshot(project, entry):
        counts["snapshot_reads"] += 1
        return real_read_snapshot(project, entry)

    monkeypatch.setattr(store_mod, "load_json_object", spy_load)
    monkeypatch.setattr(store_mod, "write_json_atomic", spy_write)
    monkeypatch.setattr(store_mod, "read_history_snapshot", spy_read_snapshot)
    return counts


def test_run_mutation_coalesces_index_writes_and_avoids_redundant_reads_when_pruning(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store_mod, "HISTORY_ENTRY_LIMIT", 4)
    ws = ProjectWorkspace.open(minimal_project)
    defaults = load_defaults()

    # Seed 4 unpaired entries up to the limit so every subsequent mutation prunes.
    ws.record_snapshot("seed", force=True)
    for i in range(3):
        ws.mutate(
            f"before {i}",
            f"after {i}",
            lambda p, idx=i: setattr(p, "name", f"ep-{idx}"),
            operation="rename",
        )
    assert len(ws.project.history.entries) == 4

    index_path = history_index_path(ws.project)
    counts = _spy_history_io(monkeypatch, index_path)

    for step in range(4, 7):
        run_mutation(
            ws._store,
            ws.project,
            f"before {step}",
            f"after {step}",
            lambda p, idx=step: setattr(p, "name", f"ep-{idx}"),
            operation="rename",
            commit=ws._store.commit,
            defaults=defaults,
        )

    assert len(ws.project.history.entries) == 4
    # Exactly 1 index write per mutation (no pre-trim + post-trim double write)
    assert counts["index_writes"] == 3
    # Zero redundant index.json reads and zero snapshot disk re-reads on warm mutations
    assert counts["index_reads"] == 0
    assert counts["snapshot_reads"] == 0
    assert match_history_to_project(ws.project, ws.project.history) is HistoryMatch.MATCHES
    assert counts["snapshot_reads"] == 0


def test_record_snapshot_coalesces_index_writes_when_pruning(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store_mod, "HISTORY_ENTRY_LIMIT", 3)
    ws = ProjectWorkspace.open(minimal_project)
    for i in range(3):
        ws.record_snapshot(f"snap-{i}", force=True)

    index_path = history_index_path(ws.project)
    counts = _spy_history_io(monkeypatch, index_path)
    ws.record_snapshot("snap-3", force=True)

    assert len(ws.project.history.entries) == 3
    assert counts["index_writes"] == 1
    assert counts["index_reads"] == 0


def test_snapshot_match_cache_fails_closed_when_snapshot_deleted_or_replaced(
    minimal_project: Path,
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    ws.mutate(
        "before edit",
        "after edit",
        lambda p: p.edit_decisions.append(_decision("d1")),
    )
    entry = ws.project.history.entries[-1]
    snap_path = ws.project.workspace_path() / entry.snapshot_file
    assert match_history_to_project(ws.project, ws.project.history) is HistoryMatch.MATCHES

    # Deleting the head snapshot on disk must immediately invalidate the cache.
    snap_path.unlink()
    assert (
        match_history_to_project(ws.project, ws.project.history) is HistoryMatch.SNAPSHOT_UNREADABLE
    )

    # Re-recording with force=False when head file is missing writes a fresh snapshot cleanly.
    recorded = HistoryManager(ws._store).record(ws.project, "repair")
    assert recorded.id != entry.id
    assert (ws.project.workspace_path() / recorded.snapshot_file).is_file()


def test_read_history_index_cache_isolates_in_memory_mutations(minimal_project: Path) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    ws.record_snapshot("one", force=True)
    index_path = history_index_path(ws.project)

    first = read_history_index(index_path)
    assert first is not None
    first.cursor = -1
    first.entries[0].label = "mutated-in-memory"
    first.entries.clear()

    second = read_history_index(index_path)
    assert second is not None
    assert second.cursor == 0
    assert [e.label for e in second.entries] == ["one"]


def test_snapshot_match_cache_preserves_source_carry_forward(minimal_project: Path) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    ws.mutate(
        "before edit",
        "after edit",
        lambda p: p.edit_decisions.append(_decision("d1")),
    )
    # Adding a src_-prefixed source without any timeline/track change is carried forward
    # as "no edit made" by without_rows_no_edit_made; cached matches must still match.
    before = ws.project.history.head_id()
    ws.project.sources.append(SourceRecording(id="src_extra", path="raw/extra.wav"))
    head = HistoryManager(ws._store).record(ws.project, "should-noop")
    assert head.id == before


def test_deferred_index_rolls_back_cleanly_on_invariant_and_save_failures(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store_mod, "HISTORY_ENTRY_LIMIT", 4)
    ws = ProjectWorkspace.open(minimal_project)
    ws.record_snapshot("seed", force=True)
    for i in range(3):
        ws.mutate(
            f"before {i}",
            f"after {i}",
            lambda p, idx=i: setattr(p, "name", f"ep-{idx}"),
        )

    index_path = history_index_path(ws.project)
    index_before = json.loads(index_path.read_text(encoding="utf-8"))
    ids_before = history_snapshot_ids(index_path)

    # 1. Failure inside store.commit BEFORE _sync_history_index_to_project
    with pytest.raises(ProjectInvariantError):
        ws.mutate(
            "before bad",
            "after bad",
            lambda p: p.edit_decisions.append(
                EditDecision(id="", track_id="host", type=EditDecisionType.REMOVE, start=0, end=1)
            ),
        )
    assert json.loads(index_path.read_text(encoding="utf-8")) == index_before
    assert history_snapshot_ids(index_path) == ids_before

    # 2. Failure inside store.commit AFTER _trim_history + _sync_history_index_to_project
    monkeypatch.setattr(
        store_mod, "save_project", lambda *_a, **_k: (_ for _ in ()).throw(OSError("disk full"))
    )
    with pytest.raises(OSError, match="disk full"):
        ws.mutate(
            "before fail-save",
            "after fail-save",
            lambda p: setattr(p, "name", "never-landed"),
        )
    assert json.loads(index_path.read_text(encoding="utf-8")) == index_before
    assert history_snapshot_ids(index_path) == ids_before
    assert ws.project.name == "ep-2"
    assert len(ws.project.history.entries) == 4


def test_history_json_dict_matches_model_dump_across_all_shapes() -> None:
    from podcast_mcp.models.history import HistoryEntry, ProjectHistory, SavedSnapshot
    from podcast_mcp.models.project_format import history_json_dict
    from podcast_mcp.models.timeline import FadeCurve

    empty = ProjectHistory()
    assert history_json_dict(empty) == empty.model_dump(mode="json")

    populated = ProjectHistory(
        cursor=1,
        entries=[
            HistoryEntry(
                id="000000000001",
                label="initial",
                created_at="2026-01-01T00:00:00+00:00",
                snapshot_file="history/snapshots/000000000001.json",
            ),
            HistoryEntry(
                id="000000000002",
                label="after edit",
                created_at="2026-01-01T00:01:00+00:00",
                snapshot_file="history/snapshots/000000000002.json",
                operation="cut_range",
                params={
                    "start": 1.5,
                    "flags": [True, False, None],
                    "span": (1.0, 2.0),
                    "curve": FadeCurve.EQUAL_POWER,
                    "path": Path("raw/host.wav"),
                    "nested": {"a": 1, "b": (3, 4)},
                    "int_keys": {1: "one", 2: "two"},
                },
                author="host",
                undone_by="guest",
            ),
        ],
        snapshots=[
            SavedSnapshot(
                id="aaaaaaaaaaaa",
                name="Before intro cut",
                created_at="2026-01-01T00:02:00+00:00",
                author="host",
                entry_id="000000000002",
                snapshot_file="history/saved/aaaaaaaaaaaa.json",
            ),
            SavedSnapshot(
                id="bbbbbbbbbbbb",
                name="Deleted one",
                created_at="2026-01-01T00:03:00+00:00",
                author=None,
                entry_id="000000000001",
                snapshot_file="history/saved/bbbbbbbbbbbb.json",
                deleted_at="2026-01-01T00:04:00+00:00",
            ),
        ],
    )
    dumped = history_json_dict(populated)
    assert dumped == populated.model_dump(mode="json")

    # Returned dicts must not alias entry.params in memory.
    dumped["entries"][1]["params"]["nested"]["a"] = 999
    assert populated.entries[1].params is not None
    assert populated.entries[1].params["nested"]["a"] == 1


def test_commit_artifact_reuse_eliminates_duplicate_post_mutate_pack_and_never_serves_stale(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.models import project_format as fmt_mod
    from podcast_mcp.models.project_format import (
        pack_project,
        reuse_commit_artifacts,
        snapshot_editable_state,
    )
    from podcast_mcp.project import transcript_objects as tx_mod

    ws = ProjectWorkspace.open(minimal_project)
    defaults = load_defaults()
    ws.record_snapshot("seed", force=True)

    # Direct parity and single-use consumption check inside reuse_commit_artifacts.
    uncached = pack_project(ws.project)
    with reuse_commit_artifacts(ws.project):
        snapshot_editable_state(ws.project)
        reused = pack_project(ws.project)
        assert reused.data == uncached.data
        assert reused.objects == uncached.objects
        # Second pack_project after an in-place edit must NOT reuse the consumed artifact.
        ws.project.timeline.duration_sec = 99.5
        fresh = pack_project(ws.project)
        assert fresh.data != reused.data
        assert json.loads(fresh.data)["timeline"]["duration_sec"] == 99.5

    # Call-count guard across run_mutation with native store.commit:
    # pre_mutate takes 1 call, record(after)+commit shares 1 call (2 total, not 3).
    counts = {"timeline": 0, "pack_section": 0}
    real_timeline = fmt_mod.timeline_json_dict
    real_pack_section = tx_mod.pack_section

    def spy_timeline(timeline):
        counts["timeline"] += 1
        return real_timeline(timeline)

    def spy_pack_section(section):
        counts["pack_section"] += 1
        return real_pack_section(section)

    monkeypatch.setattr(fmt_mod, "timeline_json_dict", spy_timeline)
    monkeypatch.setattr(tx_mod, "pack_section", spy_pack_section)

    run_mutation(
        ws._store,
        ws.project,
        "before reuse",
        "after reuse",
        lambda p: setattr(p, "name", "reused-name"),
        operation="rename",
        commit=ws._store.commit,
        defaults=defaults,
    )
    assert counts["timeline"] == 2
    assert counts["pack_section"] == 2

    # Custom commit must NOT share commit artifacts (runs uncached pack_project -> 3 calls).
    counts["timeline"] = 0
    counts["pack_section"] = 0
    run_mutation(
        ws._store,
        ws.project,
        "before custom",
        "after custom",
        lambda p: setattr(p, "name", "custom-name"),
        operation="rename",
        commit=lambda p: ws._store.commit(p),
        defaults=defaults,
    )
    assert counts["timeline"] == 3
    assert counts["pack_section"] == 3


def test_dialogue_render_hashes_invalidates_ignored_word_memo_and_matches_rich_clips(
    minimal_project: Path,
) -> None:
    from podcast_mcp.engines.play_audit import dialogue_render_hashes
    from podcast_mcp.models import (
        Clip,
        ClipJoinMode,
        ClipMuteRegion,
        FadeCurve,
        MediaAsset,
        Track,
        TrackRole,
        Transcript,
        TranscriptWord,
    )

    ws = ProjectWorkspace.open(minimal_project)
    defaults = load_defaults()
    proj = ws.project
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=20.0),
        )
    ]
    proj.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=5.0, timeline_start=0.0),
        Clip(
            id="c2",
            track_id="host",
            source_start=5.0,
            source_end=10.0,
            timeline_start=5.0,
            fade_in_ms=10,
            fade_out_ms=10,
            fade_in_curve=FadeCurve.EQUAL_POWER,
            gain_db=-1.5,
            join_in_mode=ClipJoinMode.CROSSFADE,
            mute_regions=[ClipMuteRegion(start_s=6.0, end_s=6.5)],
            auto_reduction=False,
        ),
    ]
    proj.transcript_data.per_track = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="hello", start=1.0, end=1.5)],
        )
    ]

    h_before = dialogue_render_hashes(proj, defaults=defaults)
    assert h_before == dialogue_render_hashes(proj, defaults=defaults)

    # Flipping word.ignored in place must invalidate IgnoredWordRegions's transcript memo.
    proj.transcript_data.per_track[0].words[0].ignored = True
    h_after = dialogue_render_hashes(proj, defaults=defaults)
    assert h_after["host"] != h_before["host"]
