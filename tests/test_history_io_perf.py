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
