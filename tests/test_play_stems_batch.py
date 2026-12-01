from __future__ import annotations

import array
import hashlib
import math
import threading
import wave
from pathlib import Path

import pytest

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.play_audit import read_stem_hash, stem_hash_path, stem_is_fresh
from podcast_mcp.engines.render_invalidations import record_invalidation
from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import PlayService
from podcast_mcp.services.document import play_stems as stems_module
from podcast_mcp.util import parallel
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import RenderBusyError, render_lock, render_lock_held
from podcast_mcp.util.tracks import stem_path

SECONDS = 2


@pytest.fixture(autouse=True)
def _dispatcher_write_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _batch_workspace(minimal_project: Path, count: int) -> ProjectWorkspace:
    ws = ProjectWorkspace.open(minimal_project)
    root = ws.project.workspace_path()
    ids = [f"t{i}" for i in range(count)]
    for index, track_id in enumerate(ids):
        samples = array.array(
            "h",
            (
                int(8000 * math.sin(2 * math.pi * (220 + 55 * index) * i / 48000))
                for i in range(SECONDS * 48000)
            ),
        )
        with wave.open(str(root / "raw" / f"{track_id}.wav"), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(48000)
            audio.writeframes(samples.tobytes())
    ws.project.tracks = [
        Track(
            id=track_id,
            label=track_id,
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path=f"raw/{track_id}.wav", duration_sec=float(SECONDS)),
        )
        for track_id in ids
    ]
    ws.project.clips = [
        Clip(id=f"{tid}-full", track_id=tid, source_start=0, source_end=SECONDS, timeline_start=0)
        for tid in ids
    ]
    ws.project.timeline.duration_sec = float(SECONDS)
    ws.save()
    return ws


def _play(ws: ProjectWorkspace, workers: int) -> PlayService:
    play = PlayService(ws)
    play._defaults = {**play._defaults, "performance": {"max_workers": workers}}
    return play


def _render_hook(monkeypatch: pytest.MonkeyPatch, hook) -> None:
    real = FFmpegEngine.render_dialogue_track

    def render(self, project, track, out, defaults):
        hook(track.id)
        return real(self, project, track, out, defaults)

    monkeypatch.setattr(FFmpegEngine, "render_dialogue_track", render)


def _outputs(ws: ProjectWorkspace, ids: list[str]) -> dict[str, tuple[str, str | None]]:
    return {
        tid: (
            hashlib.sha256(stem_path(ws.project, tid).read_bytes()).hexdigest(),
            read_stem_hash(ws.project, tid),
        )
        for tid in ids
    }


def _trim_records(ws: ProjectWorkspace) -> list[Path]:
    return sorted((ws.project.artifacts_dir() / "play_cache").glob("mix_trim_*.json"))


def test_stale_stems_render_concurrently(minimal_project, monkeypatch) -> None:
    ws = _batch_workspace(minimal_project, 3)
    barrier = threading.Barrier(3, timeout=20)
    _render_hook(monkeypatch, lambda _tid: barrier.wait())

    paths = _play(ws, 3).ensure_stems(["t0", "t1", "t2"])

    assert [p.name for p in paths] == [stem_path(ws.project, t).name for t in ("t0", "t1", "t2")]
    assert all(path.is_file() for path in paths)


def test_the_batch_matches_a_serial_render(minimal_project) -> None:
    ids = ["t0", "t1", "t2"]
    ws = _batch_workspace(minimal_project, 3)
    results = {}
    for workers in (1, 3):
        for tid in ids:
            stem_path(ws.project, tid).unlink(missing_ok=True)
            stem_hash_path(ws.project, tid).unlink(missing_ok=True)
        for record in _trim_records(ws):
            record.unlink()
        play = _play(ws, workers)
        trim = play.mix_trim_db()
        results[workers] = (_outputs(ws, ids), trim, [p.read_text() for p in _trim_records(ws)])
        assert all(stem_is_fresh(ws.project, tid, defaults=play._defaults) for tid in ids)

    assert results[1] == results[3]
    assert len(results[1][2]) == 1


def test_the_lock_is_taken_once_and_never_by_a_worker(minimal_project, monkeypatch) -> None:
    ws = _batch_workspace(minimal_project, 3)
    acquired: list[int] = []
    real = stems_module.render_lock

    def spy(*args, **kwargs):
        acquired.append(threading.get_ident())
        return real(*args, **kwargs)

    monkeypatch.setattr(stems_module, "render_lock", spy)
    held: list[bool] = []
    _render_hook(monkeypatch, lambda _tid: held.append(render_lock_held(ws.project)))

    _play(ws, 3).ensure_stems(["t0", "t1", "t2"])

    assert acquired == [threading.get_ident()]
    assert held == [False, False, False]


def test_invalidations_clear_in_one_save_and_a_mid_render_edit_keeps_its_journal(
    minimal_project, monkeypatch
) -> None:
    ws = _batch_workspace(minimal_project, 3)
    for tid in ("t0", "t1", "t2"):
        record_invalidation(ws.project, track_ids=[tid])
    ws.save()

    saves: list[int] = []
    real_save = ws.save

    def edit_t1(tid: str) -> None:
        if tid != "t1":
            return
        with write_grant(WriteGrantKind.DISPATCHER), ws.transaction() as project:
            project.clips[1].source_end = 1.0
            real_save()

    def counting_save(*args, **kwargs):
        saves.append(1)
        return real_save(*args, **kwargs)

    monkeypatch.setattr(ws, "save", counting_save)
    _render_hook(monkeypatch, edit_t1)

    _play(ws, 3).ensure_stems(["t0", "t1", "t2"])

    assert [inv.track_ids for inv in ws.project.render.invalidations] == [["t1"]]
    assert saves == [1]


def test_a_failing_stem_leaves_the_others_published_and_the_lock_free(
    minimal_project, monkeypatch
) -> None:
    ws = _batch_workspace(minimal_project, 3)
    for tid in ("t0", "t1", "t2"):
        record_invalidation(ws.project, track_ids=[tid])
    ws.save()
    gate = threading.Barrier(3, timeout=20)
    queued: list[str] = []
    monkeypatch.setattr(
        stems_module,
        "schedule_stem_waveforms",
        lambda _project, track_ids, **_kw: queued.extend(track_ids),
    )

    def fail_t1(tid: str) -> None:
        gate.wait()
        if tid == "t1":
            raise RuntimeError("ffmpeg died")

    _render_hook(monkeypatch, fail_t1)
    play = _play(ws, 3)

    with pytest.raises(RuntimeError, match="ffmpeg died"):
        play.mix_trim_db()

    assert not stem_path(ws.project, "t1").exists()
    assert read_stem_hash(ws.project, "t1") is None
    tracks_dir = stem_path(ws.project, "t1").parent
    assert not [p for p in tracks_dir.iterdir() if p.suffix not in {".wav", ".hash"}]
    for tid in ("t0", "t2"):
        assert stem_is_fresh(ws.project, tid, defaults=play._defaults)
    assert {t for inv in ws.project.render.invalidations for t in inv.track_ids} == {"t1"}
    assert sorted(queued) == ["t0", "t2"]
    assert _trim_records(ws) == []
    free: list[bool] = []

    def probe() -> None:
        with render_lock(ws.project, timeout=1):
            free.append(True)

    thread = threading.Thread(target=probe)
    thread.start()
    thread.join(10)
    assert free == [True]


def test_one_stale_stem_builds_no_pool(minimal_project, monkeypatch) -> None:
    ws = _batch_workspace(minimal_project, 2)
    pools: list[object] = []
    real_pool = parallel.ThreadPoolExecutor

    def counting_pool(*args, **kwargs):
        pools.append(1)
        return real_pool(*args, **kwargs)

    monkeypatch.setattr(parallel, "ThreadPoolExecutor", counting_pool)

    _play(ws, 4).ensure_stem("t0")

    assert pools == []
    assert stem_path(ws.project, "t0").is_file()


def test_an_unknown_id_raises_before_any_render(minimal_project, monkeypatch) -> None:
    ws = _batch_workspace(minimal_project, 2)
    rendered: list[str] = []
    _render_hook(monkeypatch, rendered.append)

    with pytest.raises(CodedValueError):
        _play(ws, 2).ensure_stems(["t0", "nope"])

    assert rendered == []
    assert not stem_path(ws.project, "t0").exists()


def test_the_lock_timeout_reaches_the_one_wait(minimal_project, monkeypatch) -> None:
    ws = _batch_workspace(minimal_project, 2)
    held = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with render_lock(ws.project):
            held.set()
            release.wait(20)

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(10)
    rendered: list[str] = []
    _render_hook(monkeypatch, rendered.append)
    try:
        with pytest.raises(RenderBusyError):
            _play(ws, 2).ensure_stems(["t0", "t1"], lock_timeout=0.01)
    finally:
        release.set()
        holder.join(10)

    assert rendered == []


def test_mix_trim_db_passes_its_lock_timeout_to_the_one_batch(minimal_project, monkeypatch) -> None:
    ws = _batch_workspace(minimal_project, 2)
    seen: list[tuple[list[str], float]] = []
    real = PlayService.ensure_stems

    def spy(self, track_ids, *, lock_timeout):
        seen.append((list(track_ids), lock_timeout))
        return real(self, track_ids, lock_timeout=lock_timeout)

    monkeypatch.setattr(PlayService, "ensure_stems", spy)

    _play(ws, 2).mix_trim_db(lock_timeout=2.5)

    assert seen == [(["t0", "t1"], 2.5)]


def test_a_repeated_id_renders_once(minimal_project, monkeypatch) -> None:
    ws = _batch_workspace(minimal_project, 2)
    rendered: list[str] = []
    _render_hook(monkeypatch, rendered.append)

    out = _play(ws, 2).ensure_stems(["t0", "t0", "t1"])

    assert sorted(rendered) == ["t0", "t1"]
    p0, p1 = stem_path(ws.project, "t0"), stem_path(ws.project, "t1")
    assert out == [p0, p0, p1]


def test_paths_come_back_in_request_order(minimal_project) -> None:
    ws = _batch_workspace(minimal_project, 3)
    ids = ["t2", "t0", "t1"]

    out = _play(ws, 3).ensure_stems(ids)

    assert out == [stem_path(ws.project, t) for t in ids]


def test_waveforms_are_queued_after_the_lock_is_released(minimal_project, monkeypatch) -> None:
    ws = _batch_workspace(minimal_project, 2)
    held: list[bool] = []
    monkeypatch.setattr(
        stems_module,
        "schedule_stem_waveforms",
        lambda project, _ids, **_kw: held.append(render_lock_held(project)),
    )

    _play(ws, 2).ensure_stems(["t0", "t1"])

    assert held == [False]


def test_mix_trim_db_renders_only_the_stale_stems(minimal_project, monkeypatch) -> None:
    ws = _batch_workspace(minimal_project, 2)
    play = _play(ws, 2)
    play.ensure_stem("t0")
    seen: list[list[str]] = []
    real = PlayService.ensure_stems

    def spy(self, track_ids, *, lock_timeout):
        seen.append(list(track_ids))
        return real(self, track_ids, lock_timeout=lock_timeout)

    monkeypatch.setattr(PlayService, "ensure_stems", spy)

    play.mix_trim_db()

    assert seen == [["t1"]]
