from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from tests.test_record_video_landing_worker import World, _history, landed_world, world

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.record import video_kept
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.video_segment_store import VideoSegmentState
from podcast_mcp.util import fingerprint

__all__ = ["world"]


def land(world: World, *, segments: int = 1) -> World:
    landed_world(world, audio=((0, 0, 8.0),))
    for seg in range(segments):
        world.row(0, seg, world.mp4(2.0), start=2.0 * seg)
    world.drain(world.worker())
    assert [row.state for row in rows(world)] == [VideoSegmentState.LANDED] * segments
    return world


def rows(world: World) -> list[Any]:
    return sorted(
        world.store().rows_for_participant(world.sid, world.guest),
        key=lambda row: row.segment_index,
    )


def kept(world: World, ws: ProjectWorkspace | None = None) -> set[int]:
    workspace = ws or ProjectWorkspace.open(world.path)
    return {key.segment_index for key in video_kept.kept_segments(workspace, rows(world))}


def file_of(world: World, seg: int = 0) -> Path:
    return Path(world.project().workspace_dir) / rows(world)[seg].relpath


def mutate(world: World, change: Any) -> None:
    submit_system_mutation(ProjectWorkspace.open(world.path), "change", change, client_id="t")


def count_hashes(monkeypatch: pytest.MonkeyPatch, then: Any = None) -> list[Path]:
    seen: list[Path] = []
    real = fingerprint.sha256_file

    def counting(path: Path) -> str:
        seen.append(path)
        if then is not None:
            then()
        return real(path)

    fingerprint._sha256_at.cache_clear()
    monkeypatch.setattr(fingerprint, "sha256_file", counting)
    return seen


def test_a_landed_file_in_the_project_is_kept(world: World) -> None:
    assert kept(land(world)) == {0}


def test_an_undone_landing_is_not_kept_until_it_is_redone(world: World) -> None:
    land(world)
    _history(world, "undo")
    assert world.media() == []
    assert rows(world)[0].state is VideoSegmentState.LANDED
    assert kept(world) == set()
    _history(world, "redo")
    assert kept(world) == {0}


@pytest.mark.parametrize(
    "change",
    [lambda world: _history(world, "undo"), lambda world: world.start_take()],
    ids=["undo", "a take starts"],
)
def test_a_change_during_the_hash_is_not_kept(
    world: World, monkeypatch: pytest.MonkeyPatch, change: Any
) -> None:
    land(world)
    hashed = count_hashes(monkeypatch, lambda: change(world))
    assert kept(world) == set()
    assert len(hashed) == 1


def test_discarding_a_landed_take_leaves_its_file_for_undo(world: World) -> None:
    land(world)
    path = file_of(world)
    data = path.read_bytes()
    landed = world.media()
    RecordLandingService(ProjectWorkspace.open(world.path)).delete_take(0)
    world.drain(world.worker())
    assert rows(world)[0].state is VideoSegmentState.DISCARDED
    assert world.media() == []
    assert kept(world) == set()
    assert path.read_bytes() == data
    _history(world, "undo")
    world.drain(world.worker())
    assert world.media() == landed
    assert path.read_bytes() == data


def test_a_removed_camera_is_not_kept(world: World) -> None:
    land(world)
    mutate(world, lambda project: project.timeline.cameras.clear())
    assert kept(world) == set()


@pytest.mark.parametrize(
    "damage",
    [
        lambda data: None,
        lambda data: data[:-1],
        lambda data: data[:-1] + bytes([data[-1] ^ 1]),
    ],
    ids=["deleted", "cut short", "same size, changed bytes"],
)
def test_a_damaged_file_is_not_kept(world: World, damage: Any) -> None:
    land(world)
    path = file_of(world)
    assert kept(world) == {0}
    changed = damage(path.read_bytes())
    path.unlink()
    if changed is not None:
        path.write_bytes(changed)
    assert kept(world) == set()


def test_a_wrong_size_is_refused_without_a_hash(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    land(world)
    path = file_of(world)
    path.write_bytes(path.read_bytes() + b"x")
    hashed = count_hashes(monkeypatch)
    assert kept(world) == set()
    assert hashed == []


def test_a_source_outside_the_project_is_not_kept(world: World, tmp_path: Path) -> None:
    land(world)
    outside = tmp_path.parent / "outside.mp4"
    outside.write_bytes(file_of(world).read_bytes())
    ws = ProjectWorkspace.open(world.path)
    media = ws.project.timeline.cameras[0].media[0]
    source = ws.project.source_by_id(media.source_id)
    assert source is not None
    source.path = str(outside)
    assert kept(world, ws) == set()


def test_nothing_is_kept_or_hashed_while_a_take_is_live(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    land(world)
    world.start_take()
    hashed = count_hashes(monkeypatch)
    assert kept(world) == set()
    assert hashed == []
    world.stop_take()
    assert kept(world) == {0}


def test_a_row_that_has_not_landed_is_not_kept_or_hashed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    land(world)
    staged = [replace(row, state=VideoSegmentState.STAGED) for row in rows(world)]
    hashed = count_hashes(monkeypatch)
    ws = ProjectWorkspace.open(world.path)
    assert video_kept.kept_segments(ws, staged) == set()
    assert hashed == []


def test_one_bad_label_changes_no_other_row(world: World) -> None:
    land(world, segments=2)

    name = file_of(world, 0).name

    def spoil(project: Any) -> None:
        source = next(src for src in project.sources if Path(src.path).name == name)
        for cam in project.timeline.cameras:
            for item in cam.media:
                if item.source_id == source.id:
                    item.label = "not a segment label"

    mutate(world, spoil)
    assert kept(world) == {1}


def test_an_unreadable_file_changes_no_other_row(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    land(world, segments=2)
    broken = file_of(world, 0).resolve()
    real = video_kept.stamped_sha256

    def reading(path: Path) -> str:
        if path == broken:
            raise OSError("disk")
        return real(path)

    monkeypatch.setattr(video_kept, "stamped_sha256", reading)
    assert kept(world) == {1}


def test_an_unchanged_file_is_hashed_once(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    land(world)
    hashed = count_hashes(monkeypatch)
    assert kept(world) == {0}
    assert kept(world) == {0}
    assert len(hashed) == 1


def test_past_the_time_budget_the_rest_wait_for_the_next_check(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    land(world, segments=2)
    now = [0.0]

    def slow() -> None:
        now[0] += video_kept.HASH_BUDGET_S

    monkeypatch.setattr(video_kept, "monotonic", lambda: now[0])
    hashed = count_hashes(monkeypatch, slow)
    assert kept(world) == {0}
    assert kept(world) == {0, 1}
    assert len(hashed) == 2


def held(world: World, given: list[Any] | None = None) -> set[int]:
    ws = ProjectWorkspace.open(world.path)
    found = video_kept.held_segments(ws, rows(world) if given is None else given)
    return {key.segment_index for key in found}


@pytest.mark.parametrize(
    ("state", "is_held"),
    [
        (VideoSegmentState.STAGED, True),
        (VideoSegmentState.LANDED, True),
        (VideoSegmentState.LAND_FAILED, True),
        (VideoSegmentState.OPEN, False),
        (VideoSegmentState.UPLOADED, False),
        (VideoSegmentState.FAILED, False),
        (VideoSegmentState.DISCARDED, False),
    ],
)
def test_only_a_saved_row_is_held_on_this_computer(
    world: World, state: VideoSegmentState, is_held: bool
) -> None:
    land(world)
    assert held(world, [replace(row, state=state) for row in rows(world)]) == (
        {0} if is_held else set()
    )


def test_held_is_answered_during_a_take_without_hashing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    land(world)
    world.start_take()
    hashed = count_hashes(monkeypatch)
    assert held(world) == {0}
    assert hashed == []


@pytest.mark.parametrize("change", ["missing", "rewritten", "shorter", "touched"])
def test_a_file_that_changed_since_it_was_checked_is_not_held(world: World, change: str) -> None:
    land(world, segments=2)
    path = file_of(world, 0)
    before = path.stat()
    if change == "missing":
        path.unlink()
    elif change == "touched":
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1))
    else:
        data = path.read_bytes()
        path.write_bytes(data[:-1] if change == "shorter" else bytes(len(data)))
        if change == "shorter":
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert held(world) == {1}


@pytest.mark.parametrize("column", ["relpath", "file_stamp"])
def test_a_row_without_its_file_or_its_check_is_not_held(world: World, column: str) -> None:
    land(world)
    assert held(world, [replace(row, **{column: None}) for row in rows(world)]) == set()
