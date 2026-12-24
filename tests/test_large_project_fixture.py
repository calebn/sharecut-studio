from __future__ import annotations

import json
import logging
import re
import wave
from itertools import pairwise
from pathlib import Path
from types import ModuleType

import jsonschema
import pytest

from history_helpers import snapshot_document
from podcast_mcp.models import load_project
from podcast_mcp.project.store import (
    _GENERATED_SNAPSHOT_ID,
    HISTORY_ENTRY_LIMIT,
    ProjectStore,
    history_index_path,
    history_snapshot_path,
    history_snapshots_dir,
)
from script_loader import load_script

REPO = Path(__file__).resolve().parents[1]
SCHEMA = REPO / "schemas" / "episode.project.schema.json"


def _load_fixture_builder() -> ModuleType:
    return load_script("build_large_project_fixture")


def _assert_benchmark_shape(
    project_path: Path,
    *,
    duration: int,
    clip_count: int,
    utterance_count: int,
    history_steps: int | None = None,
) -> None:
    raw = json.loads(project_path.read_text(encoding="utf-8"))
    jsonschema.validate(instance=raw, schema=json.loads(SCHEMA.read_text(encoding="utf-8")))
    project = load_project(project_path)

    assert project.meta.name == "large-project benchmark (disposable)"
    assert project.meta.ingest_alignment is None
    assert project.render.last_completed_step is None
    assert project.render.pipeline_runs == []
    assert project.meta.created_at != "2026-05-23T08:13:47.933166+00:00"
    if history_steps is not None:
        assert len(project.history.entries) == 2 * history_steps

    clips = project.timeline.clips
    words = [word for track in project.transcript_data.per_track for word in track.words]
    assert project.transcript_data.combined is not None
    utterances = project.transcript_data.combined.utterances
    assert len(clips) == clip_count
    assert len(words) == utterance_count
    assert len(utterances) == utterance_count
    assert {row.speaker for row in utterances} == {"reference", "guest"}
    assert all(left.speaker != right.speaker for left, right in pairwise(utterances))
    assert all(left.end <= right.start for left, right in pairwise(utterances))
    assert all(row.start < row.end for row in utterances)
    assert len({clip.id for clip in clips}) == len(clips)
    assert len({word.text for word in words}) == len(words)
    assert {clip.track_id for clip in clips} == {"reference", "guest"}
    assert {track.track_id for track in project.transcript_data.per_track} == {
        "reference",
        "guest",
    }
    assert all(
        track.media is not None and track.media.duration_sec == duration
        for track in project.timeline.tracks
    )
    for track_id in ("reference", "guest"):
        track_clips = [clip for clip in clips if clip.track_id == track_id]
        assert track_clips[0].source_start == 0
        assert track_clips[-1].source_end == duration
        assert all(clip.source_start < clip.source_end for clip in track_clips)
        assert all(left.source_end == right.source_start for left, right in pairwise(track_clips))
    assert max(word.end for word in words) <= duration

    workspace = project_path.parent
    for track_id in ("reference", "guest"):
        for folder in ("raw", "sources"):
            with wave.open(str(workspace / folder / f"{track_id}.wav")) as audio:
                assert audio.getframerate() == 48_000
                assert audio.getnframes() == duration * 48_000
        assert len(list((workspace / "artifacts" / "peaks").glob(f"track-{track_id}.*.wfpk"))) == 1
    assert not list((workspace / "artifacts" / "peaks").glob("*.json"))  # no legacy overview
    assert [path.name for path in workspace.parent.iterdir()] == [workspace.name]


def test_large_project_fixture_has_distributed_unique_data(tmp_path):
    project_path = _load_fixture_builder().build_project(
        tmp_path / "large-project",
        duration=120,
        clip_count=40,
        utterance_count=101,
    )
    _assert_benchmark_shape(project_path, duration=120, clip_count=40, utterance_count=101)


def test_large_project_fixture_odd_count_alternates_to_the_last_turn(tmp_path):
    project_path = _load_fixture_builder().build_project(
        tmp_path / "odd", duration=10, clip_count=2, utterance_count=5
    )
    combined = load_project(project_path).transcript_data.combined
    assert combined is not None
    assert [row.speaker for row in combined.utterances] == [
        "reference",
        "guest",
        "reference",
        "guest",
        "reference",
    ]


@pytest.mark.e2e_real
def test_large_project_fixture_default_two_hour_shape(tmp_path):
    builder = _load_fixture_builder()
    assert 2 * builder.DEFAULT_HISTORY_STEPS == HISTORY_ENTRY_LIMIT
    project_path = builder.build_project(tmp_path / "large-project")
    _assert_benchmark_shape(
        project_path,
        duration=builder.DEFAULT_DURATION,
        clip_count=builder.DEFAULT_CLIPS,
        utterance_count=builder.DEFAULT_UTTERANCES,
        history_steps=builder.DEFAULT_HISTORY_STEPS,
    )


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"clip_count": 3}, "divisible"),
        ({"clip_count": 1}, "at least two"),
        ({"duration": 0}, "positive finite"),
        ({"duration": float("nan")}, "positive finite"),
        ({"duration": float("inf")}, "positive finite"),
        ({"duration": 50_000}, "too long"),
        ({"duration": 1, "clip_count": 2_000}, "too many clips"),
        ({"duration": 10, "utterance_count": 100_000}, "too many utterances"),
        ({"track_count": 1}, "at least 2"),
        ({"waveform": "loud"}, "waveform must be"),
        ({"clip_count": 4, "track_count": 3}, "divisible"),
        ({"history_steps": -1}, "history steps"),
    ],
)
def test_large_project_fixture_rejects_invalid_arguments(tmp_path, kwargs, match):
    with pytest.raises(ValueError, match=match):
        _load_fixture_builder().build_project(tmp_path / "invalid", **kwargs)
    assert list(tmp_path.iterdir()) == []


def test_large_project_fixture_default_history_reaches_the_virtualized_list():
    # large-project.spec.ts only profiles the virtualized History list when
    # historyEntries / 2 >= VIRTUALIZE_ON_ROWS and silently skips it otherwise.
    ts = (REPO / "gui/web/src/hooks/virtualRowThresholds.ts").read_text(encoding="utf-8")
    match = re.search(r"export const VIRTUALIZE_ON_ROWS = (\d+);", ts)
    assert match
    assert int(match.group(1)) <= _load_fixture_builder().DEFAULT_HISTORY_STEPS


def test_large_project_fixture_rejects_history_over_commit_cap(tmp_path):
    builder = _load_fixture_builder()
    with pytest.raises(ValueError, match="history steps"):
        builder.build_project(
            tmp_path / "toobig",
            duration=10,
            clip_count=2,
            utterance_count=2,
            history_steps=builder.MAX_HISTORY_STEPS + 1,
        )
    assert list(tmp_path.iterdir()) == []


def test_large_project_fixture_refuses_committed_fixture_tree(tmp_path):
    builder = _load_fixture_builder()
    with pytest.raises(ValueError, match="refusing"):
        builder.build_project(builder.FIXTURES_ROOT / "large-project-should-not-exist")
    assert not (builder.FIXTURES_ROOT / "large-project-should-not-exist").exists()


def test_large_project_fixture_refuses_existing_output(tmp_path):
    (tmp_path / "exists").mkdir()
    with pytest.raises(FileExistsError):
        _load_fixture_builder().build_project(tmp_path / "exists")


def test_large_project_fixture_removes_staging_on_failure(tmp_path, monkeypatch):
    builder = _load_fixture_builder()

    def fail(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(builder, "write_synthetic_pyramid", fail)
    with pytest.raises(OSError, match="disk full"):
        builder.build_project(tmp_path / "partial", duration=10, clip_count=2, utterance_count=2)
    assert list(tmp_path.iterdir()) == []


def _pyramids(workspace: Path) -> dict[str, Path]:
    return {
        path.name.split(".")[0]: path for path in (workspace / "artifacts" / "peaks").glob("*.wfpk")
    }


def test_large_project_fixture_extra_tracks_and_synthetic_waveforms(tmp_path):
    from podcast_mcp.engines.waveform_pyramid import read_bins, read_meta
    from podcast_mcp.services.media.waveform import media_index, waveform_status

    project_path = _load_fixture_builder().build_project(
        tmp_path / "wide", duration=30, clip_count=30, utterance_count=10, track_count=3
    )
    project = load_project(project_path)
    assert [t.id for t in project.timeline.tracks] == ["reference", "guest", "t2"]
    t2 = project.track_by_id("t2")
    assert t2 is not None and t2.media is not None and t2.media.duration_sec == 30
    assert sum(1 for clip in project.timeline.clips if clip.track_id == "t2") == 10
    assert {t.track_id for t in project.transcript_data.per_track} == {"reference", "guest"}

    pyramids = _pyramids(project_path.parent)
    assert set(pyramids) == {"track-reference", "track-guest", "track-t2"}
    for path in pyramids.values():
        meta = read_meta(path)
        assert meta.total_frames == 30 * 48_000
        assert any(read_bins(path, meta, 0, 0, meta.levels[0].bins))
    # The pyramids sit under the keys the viewer asks for, so status is ready at once.
    index = media_index(project_path)
    status = waveform_status(project_path, "raw").media
    for ref in ("track:reference", "track:guest", "track:t2"):
        assert ref in index.refs
        assert status[ref].status == "ready"


def test_large_project_fixture_silent_waveforms(tmp_path):
    from podcast_mcp.engines.waveform_pyramid import read_bins, read_meta

    project_path = _load_fixture_builder().build_project(
        tmp_path / "quiet", duration=10, clip_count=2, utterance_count=2, waveform="silent"
    )
    for path in _pyramids(project_path.parent).values():
        meta = read_meta(path)
        assert not any(read_bins(path, meta, 0, 0, meta.levels[0].bins))


def test_large_project_fixture_seeds_shared_snapshot_history(tmp_path):
    from podcast_mcp.project.history.diff import diff_snapshots
    from podcast_mcp.project.history.manager import HistoryManager, snapshot_from_project
    from podcast_mcp.services.document.history import _group_history_entries

    project_path = _load_fixture_builder().build_project(
        tmp_path / "hist", duration=10, clip_count=4, utterance_count=8, history_steps=3
    )
    project = load_project(project_path)
    history = project.history
    assert len(history.entries) == 6
    assert history.cursor == 5
    ids = [e.id for e in history.entries]
    assert all(_GENERATED_SNAPSHOT_ID.fullmatch(entry_id) for entry_id in ids)
    assert len(set(ids)) == len(ids)
    assert [e.label.split(" ")[0] for e in history.entries] == ["before", "after"] * 3
    files = {e.snapshot_file for e in history.entries}
    assert len(files) == 2
    assert all((project_path.parent / rel).is_file() for rel in files)
    assert (project_path.parent / "history" / "index.json").is_file()
    assert project.timeline.clips[0].fade_in_ms == 0
    cursor_file = project_path.parent / history.entries[history.cursor].snapshot_file
    assert snapshot_document(cursor_file) == json.loads(
        snapshot_from_project(project).model_dump_json(by_alias=True)
    )
    assert len(_group_history_entries(history.entries)) == 3

    manager = HistoryManager(ProjectStore(project_path))
    snaps = [manager._read_snapshot(project, e) for e in history.entries[:2]]
    assert diff_snapshots(snaps[0], snaps[1])
    status = manager.apply_undo(project)
    assert status.cursor == 4
    assert project.history.can_redo()
    assert project.timeline.clips[0].fade_in_ms == 10


@pytest.mark.parametrize(
    ("extra_pairs", "cursor_back", "expected_pruned"),
    [
        pytest.param(1, 0, 2, id="one-pair-over-cursor-at-end"),
        pytest.param(3, 0, 6, id="three-pairs-over-cursor-at-end"),
        pytest.param(1, 1, 2, id="one-pair-over-redo-pending"),
        pytest.param(1, 400, 0, id="deep-undo-keeps-pairs-whole"),
    ],
)
def test_large_project_fixture_history_prunes_cleanly_past_the_cap(
    tmp_path, caplog, extra_pairs, cursor_back, expected_pruned
):
    builder = _load_fixture_builder()
    project_path = builder.build_project(
        tmp_path / "prune",
        duration=10,
        clip_count=2,
        utterance_count=2,
        history_steps=builder.MAX_HISTORY_STEPS,
    )
    store = ProjectStore(project_path)
    project = store.load()
    history = project.history
    assert len(history.entries) == HISTORY_ENTRY_LIMIT

    last_before, last_after = history.entries[-2], history.entries[-1]
    extra = []
    for _ in range(extra_pairs):
        next_id = len(history.entries) + len(extra)
        extra.append(last_before.model_copy(update={"id": f"{next_id:012x}"}))
        extra.append(last_after.model_copy(update={"id": f"{next_id + 1:012x}"}))
    history.entries = [*history.entries, *extra]
    history.cursor = len(history.entries) - 1 - cursor_back
    cursor_id = history.entries[history.cursor].id
    original_ids = [e.id for e in history.entries]

    # ProjectStore deletes a pruned entry's snapshot by its id (snapshots/<id>.json),
    # never by entry.snapshot_file; the fixture's shared benchmark-*.json files rely
    # on that. Give the oldest entries their own id-named files so the test sees the
    # real delete path remove exactly the pruned ones.
    index_path = history_index_path(project)
    snapshots_dir = history_snapshots_dir(index_path)
    shared = (snapshots_dir / "benchmark-base.json").read_bytes()
    owned_ids = original_ids[: 2 * extra_pairs + 2]
    for entry_id in owned_ids:
        history_snapshot_path(index_path, entry_id).write_bytes(shared)

    with caplog.at_level(logging.WARNING, logger="podcast_mcp.project.store"):
        store.commit(project)
    assert not any("Skipping" in record.message for record in caplog.records)

    reloaded = store.load()
    kept_ids = [e.id for e in reloaded.history.entries]
    assert kept_ids == original_ids[expected_pruned:]
    assert reloaded.history.entries[reloaded.history.cursor].id == cursor_id
    for entry_id in owned_ids:
        assert history_snapshot_path(index_path, entry_id).is_file() == (entry_id in kept_ids)
    assert (snapshots_dir / "benchmark-base.json").is_file()
    assert (snapshots_dir / "benchmark-faded.json").is_file()


def test_large_project_fixture_zero_history_steps_is_empty(tmp_path):
    project_path = _load_fixture_builder().build_project(
        tmp_path / "nohist", duration=10, clip_count=2, utterance_count=2, history_steps=0
    )
    assert load_project(project_path).history.is_empty()
    assert not (project_path.parent / "history").exists()


def test_audition_prefix_preserves_full_clock_and_silent_tail(tmp_path):
    builder = _load_fixture_builder()
    project_path = builder.build_project(
        tmp_path / "audition",
        duration=4,
        clip_count=2,
        utterance_count=2,
        history_steps=0,
        tone_seconds=0.25,
    )
    project = load_project(project_path)
    assert project.timeline.duration_sec == 4
    manifest = json.loads((project_path.parent / "benchmark-media.json").read_text())
    assert manifest == {
        "version": 1,
        "tone_seconds": 0.25,
        "tone_hz": 440,
        "tone_peak": 0.25,
        "source_duration_sec": 4.0,
    }
    for track in project.timeline.tracks:
        with wave.open(str(project_path.parent / track.media.path), "rb") as wav:
            assert wav.getnframes() == 4 * 48000
            assert any(wav.readframes(12000))
            assert not any(wav.readframes(4 * 48000))
    from podcast_mcp.engines.waveform_pyramid import media_key, pyramid_path, ref_slug

    for track in project.timeline.tracks:
        audio = project_path.parent / track.media.path
        stat = audio.stat()
        key = media_key(track.media.path, stat.st_size, stat.st_mtime_ns)
        assert pyramid_path(
            project.artifacts_dir() / "peaks", ref_slug("track", track.id), key
        ).exists()


@pytest.mark.parametrize("tone_seconds", [-1, float("nan"), float("inf"), 11])
def test_audition_prefix_refuses_invalid_duration(tmp_path, tone_seconds):
    with pytest.raises(ValueError, match="tone_seconds"):
        _load_fixture_builder().build_project(
            tmp_path / "invalid-tone",
            duration=10,
            clip_count=2,
            utterance_count=2,
            history_steps=0,
            tone_seconds=tone_seconds,
        )
    assert not (tmp_path / "invalid-tone").exists()
