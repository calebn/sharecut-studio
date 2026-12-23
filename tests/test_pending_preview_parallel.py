"""The pending-preview window segments and the warm loop render on a pool (#2361 item 4)."""

from __future__ import annotations

import contextlib
import dataclasses
import threading
from pathlib import Path

import pytest
from tests.test_play_stems_batch import _batch_workspace, _play

from podcast_mcp.engines import window_render
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.models.timeline import ProcessingChain, ProcessingEffect
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document import play_pending
from podcast_mcp.util import parallel
from podcast_mcp.util.hardware import cpu_only_profile, use_hardware_profile
from podcast_mcp.util.project_state import render_lock, render_lock_held

WINDOW = (0.5, 1.5)


@pytest.fixture(autouse=True)
def _dispatcher_write_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _hook_segments(monkeypatch: pytest.MonkeyPatch, hook) -> None:
    real = window_render.render_track_segment

    def render(project, track_id, start, end, out, defaults, **kw):
        hook(track_id)
        return real(project, track_id, start, end, out, defaults, **kw)

    monkeypatch.setattr(window_render, "render_track_segment", render)


def _mix(play, project, out: Path) -> None:
    play._render_mix_window(project, *WINDOW, out, trim_db=0.0)


def test_the_segments_render_concurrently(minimal_project, monkeypatch, tmp_path) -> None:
    ws = _batch_workspace(minimal_project, 3)
    barrier = threading.Barrier(3, timeout=20)
    _hook_segments(monkeypatch, lambda _tid: barrier.wait())

    _mix(_play(ws, 3), ws.project, tmp_path / "window.wav")

    assert (tmp_path / "window.wav").is_file()


def test_the_mixed_window_is_the_same_bytes_serial_or_parallel(minimal_project, tmp_path) -> None:
    ws = _batch_workspace(minimal_project, 4)
    ws.project.processing_chains = [
        ProcessingChain(track_id="t1", effects=[ProcessingEffect(effect="loudnorm")])
    ]
    assert window_render.window_warmup_sec(ws.project, "t1") > 0
    outs = {}
    for workers in (1, 4):
        out = tmp_path / f"window{workers}.wav"
        _mix(_play(ws, workers), ws.project, out)
        outs[workers] = out.read_bytes()

    assert outs[1] == outs[4]


def test_a_failed_segment_leaves_nothing_and_never_mixes(
    minimal_project, monkeypatch, tmp_path
) -> None:
    ws = _batch_workspace(minimal_project, 4)

    def fail_one(track_id: str) -> None:
        if track_id == "t2":
            raise OSError("render failed")

    _hook_segments(monkeypatch, fail_one)
    mixed: list[object] = []
    monkeypatch.setattr(FFmpegEngine, "mix_tracks", lambda *args, **kw: mixed.append(args))
    out_dir = tmp_path / "windows"
    out_dir.mkdir()
    before = set(threading.enumerate())

    with pytest.raises(OSError, match="render failed"):
        _mix(_play(ws, 4), ws.project, out_dir / "window.wav")

    assert list(out_dir.iterdir()) == []
    assert mixed == []
    assert not set(threading.enumerate()) - before


def test_a_worker_never_takes_the_render_lock(minimal_project, monkeypatch, tmp_path) -> None:
    ws = _batch_workspace(minimal_project, 3)
    held: list[bool] = []
    _hook_segments(monkeypatch, lambda _tid: held.append(render_lock_held(ws.project)))

    with render_lock(ws.project):
        _mix(_play(ws, 3), ws.project, tmp_path / "window.wav")

    assert held == [False, False, False]


def test_the_current_side_takes_no_project_snapshot(minimal_project, monkeypatch, tmp_path) -> None:
    ws = _batch_workspace(minimal_project, 2)
    play = _play(ws, 2)
    reference = tmp_path / "reference.wav"
    _mix(play, ws.project, reference)
    snapshots: list[object] = []
    real = play_pending.snapshot_project

    def spy(project):
        snapshots.append(project)
        return real(project)

    monkeypatch.setattr(play_pending, "snapshot_project", spy)

    _mix(play, ws.project, tmp_path / "window.wav")

    assert snapshots == []
    assert (tmp_path / "window.wav").read_bytes() == reference.read_bytes()


def test_the_segments_reach_the_mix_in_track_order(minimal_project, monkeypatch, tmp_path) -> None:
    ws = _batch_workspace(minimal_project, 4)
    order = ["t0", "t1", "t2", "t3"]
    done = {track_id: threading.Event() for track_id in order}
    real = window_render.render_track_segment

    def render(project, track_id, start, end, out, defaults, **kw):
        result = real(project, track_id, start, end, out, defaults, **kw)
        if track_id == "t3":
            done["t3"].set()
        else:
            assert done[order[order.index(track_id) + 1]].wait(20)
            done[track_id].set()
        return result

    monkeypatch.setattr(window_render, "render_track_segment", render)
    mixed: list[list[str]] = []

    def capture(self, segments, out, **kw):
        mixed.append([Path(path).stem for path, _gain in segments])
        Path(out).write_bytes(b"mix")

    monkeypatch.setattr(FFmpegEngine, "mix_tracks", capture)

    _mix(_play(ws, 4), ws.project, tmp_path / "window.wav")

    assert mixed == [order]


def _hook_warm(monkeypatch: pytest.MonkeyPatch, hook) -> None:
    from podcast_mcp.edits import audio_cache

    real_profile = audio_cache.track_level_profile
    real_pool = play_pending.record_room_tone_pool

    def profile(project, track_id, **kw):
        hook("profile", track_id)
        return real_profile(project, track_id, **kw)

    def pool(project, track_id):
        hook("pool", track_id)
        return real_pool(project, track_id)

    monkeypatch.setattr(audio_cache, "track_level_profile", profile)
    monkeypatch.setattr(play_pending, "record_room_tone_pool", pool)


def test_the_warm_loop_runs_the_tracks_concurrently_after_one_detector_build(
    minimal_project, monkeypatch
) -> None:
    ws = _batch_workspace(minimal_project, 3)
    barrier = threading.Barrier(3, timeout=20)
    entered: set[str] = set()

    def meet(kind: str, track_id: str) -> None:
        if kind == "profile" and track_id not in entered:
            entered.add(track_id)
            barrier.wait()

    _hook_warm(monkeypatch, meet)
    builds: list[int] = []
    monkeypatch.setattr(
        play_pending, "get_shared_vad", lambda: builds.append(threading.get_ident())
    )

    _play(ws, 3).warm_pending_preview()

    assert entered == {"t0", "t1", "t2"}
    assert builds == [threading.get_ident()]


def test_a_track_that_fails_to_warm_is_swallowed_and_the_rest_still_warm(
    minimal_project, monkeypatch
) -> None:
    ws = _batch_workspace(minimal_project, 3)
    pools: list[str] = []

    def fail(kind: str, track_id: str) -> None:
        if kind == "pool":
            pools.append(track_id)
        if track_id == "t1":
            raise OSError("unreadable")

    _hook_warm(monkeypatch, fail)

    _play(ws, 3).warm_pending_preview()

    assert sorted(pools) == ["t0", "t1", "t2"]


def _machine(cores: int):
    return use_hardware_profile(dataclasses.replace(cpu_only_profile(cores), effective_cores=cores))


def test_the_warm_runs_three_tracks_at_once_on_the_floor_machine(
    minimal_project, monkeypatch
) -> None:
    ws = _batch_workspace(minimal_project, 6)
    cap = 3
    lock = threading.Lock()
    running: set[str] = set()
    peak: list[int] = []
    # The first `cap` workers must all be inside the warm together (so the cap is reached,
    # not just respected by running serially); the last of them to arrive releases the rest.
    # Timeouts only bound a hang when the code under test is broken.
    release = threading.Event()
    reached = threading.Barrier(cap, action=release.set, timeout=20)
    asked: list[int] = []

    real_map = play_pending.map_in_order

    def spy_map(items, fn, *, max_workers, **kw):
        asked.append(max_workers)
        return real_map(items, fn, max_workers=max_workers, **kw)

    monkeypatch.setattr(play_pending, "map_in_order", spy_map)

    def enter(kind: str, track_id: str) -> None:
        if kind != "profile" or track_id in running:
            return
        with lock:
            running.add(track_id)
            peak.append(len(running))
        with contextlib.suppress(threading.BrokenBarrierError):
            reached.wait()
        release.wait(timeout=20)

    _hook_warm(monkeypatch, enter)
    real_pool = play_pending.record_room_tone_pool

    def leave(project, track_id):
        with lock:
            running.discard(track_id)
        return real_pool(project, track_id)

    monkeypatch.setattr(play_pending, "record_room_tone_pool", leave)

    with _machine(4):
        _play(ws, 8).warm_pending_preview()

    assert release.is_set()
    assert asked == [cap]
    assert max(peak) == cap


def _asked_workers(ws, monkeypatch, *, cores: int, free_ram: int | None) -> list[int]:
    asked: list[int] = []
    monkeypatch.setattr(
        play_pending,
        "map_in_order",
        lambda items, fn, *, max_workers, **kw: asked.append(max_workers),
    )
    monkeypatch.setattr(parallel, "available_ram_bytes", lambda: free_ram)
    with _machine(cores):
        _play(ws, 8).warm_pending_preview()
    return asked


def test_a_machine_with_spare_cores_and_ram_warms_more_tracks_at_once(
    minimal_project, monkeypatch
) -> None:
    ws = _batch_workspace(minimal_project, 6)

    assert _asked_workers(ws, monkeypatch, cores=8, free_ram=64 * 2**30) == [6]


def test_spare_cores_without_the_free_ram_keep_the_floor_count(
    minimal_project, monkeypatch
) -> None:
    ws = _batch_workspace(minimal_project, 6)

    assert _asked_workers(ws, monkeypatch, cores=16, free_ram=2**30) == [3]


def test_the_warm_records_match_a_serial_warm(minimal_project) -> None:
    ws = _batch_workspace(minimal_project, 3)
    records = ws.project.artifacts_dir() / "level_profiles"
    seen = {}
    for workers in (1, 3):
        for stale in records.glob("*.json") if records.is_dir() else ():
            stale.unlink()
        _play(ws, workers).warm_pending_preview()
        seen[workers] = {path.name: path.read_bytes() for path in records.glob("*.json")}

    assert len(seen[1]) == 2 * 3
    assert seen[1] == seen[3]
