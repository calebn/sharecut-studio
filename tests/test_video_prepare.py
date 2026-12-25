"""Background camera preview queue (#6034): turns, playhead, failures, cancel, budget and moves."""

from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from tests.disk_usage_fake import DiskUsage
from tests.polling import wait_for
from tests.test_video_proxies_routes import _save_video_project

from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import get_quiescence_coordinator
from podcast_mcp.services.media import (
    CameraVideoSource,
    VideoPrepareQueue,
    VideoProxyService,
    video_prepare,
    video_prepare_queue,
)
from podcast_mcp.util import process
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.project_state import current_cancel_check
from podcast_mcp.util.workspace_admission import (
    StaleWorkspaceError,
    WorkspaceBusyError,
    WorkspaceRef,
    capture_workspace,
    copying,
)

FP = "abcd1234efgh"
FP_B = "wxyz5678ijkl"
HW = VideoEncoderProbe("hw", "h264_videotoolbox", "hw: h264_videotoolbox", (), (), "sha")


class Runner:
    """Writes 1,000 bytes per asset; can hold one asset open, or fail the matching ones."""

    def __init__(self, *, hold_at: int | None = None, fail: tuple[str, ...] = ()) -> None:
        self.assets: list[str] = []
        self.niceness: set[int] = set()
        self.held = threading.Event()
        self.release = threading.Event()
        self._hold_at = hold_at
        self.fail = fail

    def __call__(self, argv: Sequence[str]) -> None:
        out = Path(argv[-1])
        asset = f"{out.parent.name}/{out.name.split('-')[1]}"
        self.niceness.add(process.current_niceness())
        if len(self.assets) == self._hold_at:
            self.held.set()
            assert self.release.wait(20)
        self.assets.append(asset)
        if any(asset.startswith(prefix) for prefix in self.fail):
            raise subprocess.CalledProcessError(1, list(argv))
        out.write_bytes(b"x" * 1000)


class Rig:
    def __init__(self, tmp_path: Path, runner: Runner, *, volume: int = 10**12) -> None:
        self.workspace = tmp_path / "ep"
        self.workspace.mkdir()
        self.runner = runner
        self.queue = VideoPrepareQueue()
        self.service = VideoProxyService(
            self.workspace,
            ffmpeg_bin="ffmpeg-fake",
            probe=HW,
            runner=runner,
            disk_usage=lambda _path: DiskUsage(total=volume, used=0, free=volume),
        )
        self.sources = [
            CameraVideoSource(fp, tmp_path / f"{fp}.mov", 25.0, 1920, 1080) for fp in (FP, FP_B)
        ]

    def request(self, count: int = 1, **options: Any) -> None:
        workspace: WorkspaceRef | Path = options.pop("workspace", self.workspace)
        self.queue.request(self.service, self.sources[:count], workspace=workspace, **options)

    def rows(
        self, count: int = 1, *, include_1080p: bool = False
    ) -> list[tuple[str, int, int, int, str | None]]:
        rows = self.queue.status(
            self.service,
            self.sources[:count],
            workspace=self.workspace,
            include_1080p=include_1080p,
        )
        return [(row.state, row.done, row.total, row.failed, row.error_code) for row in rows]

    def settle(self, count: int = 1) -> list[tuple[str, int, int, int, str | None]]:
        assert wait_for(lambda: self.queue._thread is None, timeout=20)
        return self.rows(count)


@pytest.fixture
def make(tmp_path: Path) -> Iterator[Any]:
    rigs: list[Rig] = []

    def build(runner: Runner | None = None, **options: Any) -> Rig:
        rigs.append(Rig(tmp_path, runner or Runner(), **options))
        return rigs[-1]

    yield build
    for rig in rigs:
        rig.runner.release.set()
        rig.queue.stop()


def test_builds_sprites_then_proxies_near_the_playhead_at_low_priority(make: Any) -> None:
    rig = make()
    assert rig.rows() == [("idle", 0, 7, 0, None)]
    rig.request(playhead_sec=24.0)
    assert rig.settle() == [("ready", 7, 7, 0, None)]
    assert rig.runner.assets == [
        "sprites/sheet_0000",
        "540p/seg_00002",
        "360p/seg_00002",
        "540p/seg_00001",
        "360p/seg_00001",
        "540p/seg_00000",
        "360p/seg_00000",
    ]
    assert rig.runner.niceness == {10}
    rig.request()  # nothing is missing, so no worker starts
    assert rig.queue._thread is None


def test_cameras_take_turns(make: Any) -> None:
    rig = make()
    rig.request(count=2)
    assert rig.settle(2) == [("ready", 7, 7, 0, None)] * 2
    pairs = list(zip(rig.runner.assets[::2], rig.runner.assets[1::2], strict=True))
    assert all(first == second for first, second in pairs)


def test_a_repeat_request_follows_the_playhead_and_adds_1080p(make: Any) -> None:
    rig = make(Runner(hold_at=1))
    rig.request()
    assert rig.runner.held.wait(20)
    assert rig.rows() == [("building", 1, 7, 0, None)]
    rig.request(playhead_sec=24.0, include_1080p=True)
    assert rig.rows(include_1080p=True) == [("building", 1, 10, 0, None)]
    rig.request(playhead_sec=24.0)  # a phone, which never plays them, leaves them in the queue
    assert rig.rows() == [("building", 1, 7, 0, None)]
    rig.runner.release.set()
    rig.settle()
    assert rig.rows(include_1080p=True) == [("ready", 10, 10, 0, None)]
    assert rig.runner.assets[1:3] == ["540p/seg_00000", "540p/seg_00002"]
    assert rig.runner.assets[-1].startswith("1080p/")


def test_switching_1080p_off_stops_building_it(make: Any) -> None:
    rig = make(Runner(hold_at=7))  # the first of the three 1080p files, after everything else
    rig.request(include_1080p=True)
    assert rig.runner.held.wait(20)
    assert rig.rows() == [("ready", 7, 7, 0, None)]  # a phone has all that it plays
    assert rig.rows(include_1080p=True) == [("building", 7, 10, 0, None)]
    rig.request()  # another browser, with 1080p off, does not stop this one's
    rig.queue.leave_out_1080p()
    rig.runner.release.set()
    assert rig.settle() == [("ready", 7, 7, 0, None)]
    assert [asset for asset in rig.runner.assets if asset.startswith("1080p/")] == [
        "1080p/seg_00000"
    ]


def test_switching_1080p_off_leaves_the_smaller_previews_building(make: Any) -> None:
    rig = make(Runner(hold_at=2))
    rig.request(include_1080p=True)
    assert rig.runner.held.wait(20)
    rig.queue.leave_out_1080p()
    rig.runner.release.set()
    assert rig.settle() == [("ready", 7, 7, 0, None)]
    assert len(rig.runner.assets) == 7


def test_switching_1080p_on_while_the_last_look_finds_nothing_missing(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make()
    build = rig.service.build_camera_proxies

    def switched_on_after(*args: Any, **options: Any) -> Any:
        result = build(*args, **options)
        if not options["include_1080p_local"] and all(
            o.status == "cached" for o in result.outcomes
        ):
            rig.queue._items[(rig.workspace.resolve(), FP)].include_1080p = True
        return result

    monkeypatch.setattr(rig.service, "build_camera_proxies", switched_on_after)
    rig.request()
    rig.settle()
    assert rig.rows(include_1080p=True) == [("ready", 10, 10, 0, None)]


def _shows(rig: Rig, *spans: tuple[float, float]) -> None:
    rig.sources[0] = replace(rig.sources[0], only_spans=spans)


def test_a_clip_moved_while_it_builds_gets_the_part_it_shows_now(make: Any) -> None:
    rig = make(Runner(hold_at=0))
    _shows(rig, (0.0, 5.0))
    rig.request()
    assert rig.runner.held.wait(20)
    _shows(rig, (21.0, 24.0))
    rig.request()
    rig.runner.release.set()
    assert rig.settle() == [("ready", 2, 2, 0, None)]
    assert rig.runner.assets == ["540p/seg_00000", "540p/seg_00002", "360p/seg_00002"]


def test_a_clip_moved_while_the_last_look_finds_nothing_missing(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make()
    _shows(rig, (0.0, 5.0))
    build = rig.service.build_camera_proxies

    def moved_after(*args: Any, **options: Any) -> Any:
        result = build(*args, **options)
        if rig.sources[0].only_spans == ((0.0, 5.0),) and all(
            o.status == "cached" for o in result.outcomes
        ):
            _shows(rig, (21.0, 24.0))
            rig.request()
        return result

    monkeypatch.setattr(rig.service, "build_camera_proxies", moved_after)
    rig.request()
    assert rig.settle() == [("ready", 2, 2, 0, None)]


def test_1080p_files_make_room_for_another_cameras_small_previews(make: Any) -> None:
    rig = make(volume=100_000)  # a budget of 10 files
    rig.request(include_1080p=True)
    rig.settle()
    assert rig.runner.assets.count("1080p/seg_00000") == 1
    rig.request(count=2, include_1080p=True)
    assert rig.settle(2) == [("ready", 7, 7, 0, None)] * 2


def test_one_bad_segment_is_skipped_and_reported(make: Any) -> None:
    rig = make(Runner(fail=("540p/seg_00001",)))
    rig.request()
    assert rig.settle() == [("failed", 6, 7, 1, "ffmpeg_exit_1")]
    rig.request()
    assert len(rig.runner.assets) == 7
    rig.runner.fail = ()
    rig.request(retry=True)
    assert rig.settle() == [("ready", 7, 7, 0, None)]
    assert len(rig.runner.assets) == 8


def test_repeated_failures_stop_the_camera_early(make: Any) -> None:
    rig = make(Runner(fail=("",)))
    rig.request()
    assert rig.settle() == [("failed", 0, 7, 3, "ffmpeg_exit_1")]


def test_cancel_stops_after_the_running_asset_until_retry(make: Any) -> None:
    rig = make(Runner(hold_at=2))
    rig.request()
    assert rig.runner.held.wait(20)
    rig.queue.cancel(rig.workspace.parent)  # another workspace: nothing happens
    assert rig.rows()[0][0] == "building"
    rig.queue.cancel(rig.workspace)
    assert rig.rows()[0][0] == "cancelled"
    rig.runner.release.set()
    assert rig.settle() == [("cancelled", 3, 7, 0, None)]
    rig.request()
    assert rig.settle()[0][0] == "cancelled"
    rig.request(retry=True)
    assert rig.settle() == [("ready", 7, 7, 0, None)]


def test_a_camera_taken_out_of_the_project_is_dropped(make: Any) -> None:
    rig = make(Runner(hold_at=2))
    episode = _save_video_project(rig.workspace)
    rig.request(count=2)
    assert rig.runner.held.wait(20)
    project = load_project(episode)
    del project.timeline.cameras[0].media[0]
    save_project(project, episode)
    rig.runner.release.set()
    # The one that was being made when it went is finished.
    assert rig.settle(2) == [("idle", 2, 7, 0, None), ("ready", 7, 7, 0, None)]


def test_an_undo_while_the_project_is_read_keeps_the_camera_building(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make(Runner(hold_at=0))
    episode = _save_video_project(rig.workspace)
    rig.request()
    assert rig.runner.held.wait(20)
    with_camera = episode.read_bytes()
    project = load_project(episode)
    project.timeline.cameras = []
    save_project(project, episode)

    def undone_meanwhile(path: Path) -> Any:
        read = load_project(path)
        if not read.timeline.cameras:
            episode.write_bytes(with_camera)
            rig.request()  # the monitor asks again
        return read

    monkeypatch.setattr(video_prepare, "load_project", undone_meanwhile)
    rig.runner.release.set()
    assert rig.settle() == [("ready", 7, 7, 0, None)]


def test_nothing_is_built_once_the_last_camera_is_gone(make: Any) -> None:
    rig = make(Runner(hold_at=0))
    episode = _save_video_project(rig.workspace)
    rig.request(count=2)
    assert rig.runner.held.wait(20)
    project = load_project(episode)
    project.timeline.cameras = []
    save_project(project, episode)
    rig.runner.release.set()
    assert rig.settle(2) == [("idle", 1, 7, 0, None), ("idle", 0, 7, 0, None)]


def test_a_failed_camera_starts_again_once_its_file_is_another_one(
    make: Any, tmp_path: Path
) -> None:
    rig = make(Runner(fail=("",)))
    rig.request()
    assert rig.settle()[0][0] == "failed"
    rig.request()  # nothing changed, so it stays stopped
    assert len(rig.runner.assets) == 3

    rig.runner.fail = ()
    rig.sources[0] = replace(rig.sources[0], source_path=tmp_path / "relinked.mov")
    rig.request()
    assert rig.settle() == [("ready", 7, 7, 0, None)]


def test_a_failed_camera_starts_again_once_its_file_is_back(make: Any) -> None:
    rig = make()
    camera = rig.sources[0].source_path
    camera.write_bytes(b"imported")
    rig.sources[0] = replace(rig.sources[0], quick_fp=compute_quick_fp(camera).digest)
    camera.write_bytes(b"another film")
    rig.request()
    assert rig.settle() == [("failed", 0, 7, 0, "video_file_changed")]
    camera.write_bytes(b"imported")
    rig.request()
    assert rig.settle() == [("ready", 7, 7, 0, None)]


def test_a_cancelled_ffmpeg_run_is_not_a_failure(make: Any) -> None:
    rig = make()

    def stopped(_argv: Sequence[str]) -> None:
        rig.queue.cancel(rig.workspace)
        raise CancelledProgress("stopped")

    rig.service._runner = stopped
    rig.request()
    assert rig.settle() == [("cancelled", 0, 7, 0, None)]


def test_a_full_cache_stops_the_build(make: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(video_prepare, "ROOM_CHECK_EVERY", 2)
    rig = make(volume=30_000)  # a 3,000 byte budget
    rig.request()
    state, done, _total, failed, code = rig.settle()[0]
    assert (state, failed, code) == ("failed", 0, "video_cache_full")
    assert 2 <= done <= 4
    rig.service._disk_usage = lambda _path: DiskUsage(total=10**12, used=0, free=10**12)
    rig.request()  # room has appeared, so opening the monitor again carries on
    assert rig.settle() == [("ready", 7, 7, 0, None)]


def test_a_pause_does_not_hold_up_another_workspace(make: Any, tmp_path: Path) -> None:
    rig = make(Runner(hold_at=1))
    other = Path(tmp_path, "other")
    other.mkdir()
    rig.request()
    assert rig.runner.held.wait(20)
    threading.Timer(0.05, rig.runner.release.set).start()
    with rig.queue.paused(rig.workspace):
        service = VideoProxyService(
            other,
            ffmpeg_bin="ffmpeg-fake",
            probe=HW,
            runner=rig.runner,
            disk_usage=rig.service._disk_usage,
        )
        rig.queue.request(service, rig.sources[:1], workspace=other)
        assert wait_for(
            lambda: rig.queue.status(service, rig.sources[:1], workspace=other)[0].done == 7,
            timeout=20,
        )
        assert rig.rows()[0][:2] == ("building", 2)
    assert rig.settle() == [("ready", 7, 7, 0, None)]


def test_a_camera_added_during_a_build_is_kept_too(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make(Runner(hold_at=1))
    kept: list[tuple[str, ...]] = []
    monkeypatch.setattr(video_prepare, "ROOM_CHECK_EVERY", 1)
    monkeypatch.setattr(rig.service, "make_room", lambda keep, **_options: kept.append(keep))
    rig.request()
    assert rig.runner.held.wait(20)
    rig.request(count=2)
    rig.runner.release.set()
    rig.settle(2)
    assert kept[:2] == [(FP,), (FP,)]
    assert set(kept[2:]) == {(FP, FP_B)}


def test_making_room_spares_previews_a_link_still_shows(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make()
    kept: list[tuple[str, ...]] = []
    monkeypatch.setattr(video_prepare, "ROOM_CHECK_EVERY", 1)
    monkeypatch.setattr(rig.service, "make_room", lambda fps, **_: kept.append(fps))
    rig.request(also_keep={FP_B})
    rig.settle()
    assert set(kept) == {(FP, FP_B)}


def test_a_pause_stops_the_running_asset_and_builds_it_again_after(make: Any) -> None:
    rig = make()
    started, stopped = threading.Event(), []
    build = rig.runner

    def cancellable(argv: Sequence[str]) -> None:
        if len(build.assets) == 2 and not stopped:
            started.set()
            cancelled = current_cancel_check()
            assert cancelled is not None and wait_for(cancelled, timeout=20)
            stopped.append(argv[-1])
            raise CancelledProgress("stopped")
        build(argv)

    rig.service._runner = cancellable
    rig.request()
    assert started.wait(20)
    with rig.queue.paused(rig.workspace), rig.queue.paused(rig.workspace):
        with copying(rig.workspace, rig.workspace.with_name("copy"), timeout=1.0):
            pass  # needs the workspace to itself
        rig.request()  # asking again does not end the pause
        assert rig.rows() == [("building", 2, 7, 0, None)]
    assert rig.settle() == [("ready", 7, 7, 0, None)]
    assert len(stopped) == 1


def test_a_still_waits_for_one_asset_only(make: Any) -> None:
    rig = make(Runner(hold_at=0))
    rig.request()
    assert rig.runner.held.wait(20)
    taken = threading.Event()

    def still() -> None:
        rig.service.extract_full_res_still(rig.sources[0], 1.0)
        taken.set()

    thread = threading.Thread(target=still)
    thread.start()
    rig.runner.release.set()
    assert taken.wait(20)
    thread.join(20)


def test_drain_forgets_the_workspace_and_waits_for_the_worker(make: Any) -> None:
    rig = make(Runner(hold_at=1))
    rig.request()
    assert rig.runner.held.wait(20)
    assert rig.queue.drain(rig.workspace, deadline=time.monotonic()) is False
    with pytest.raises(CancelledProgress):
        rig.queue.drain(rig.workspace, deadline=time.monotonic() + 20, cancel_check=lambda: True)
    rig.runner.release.set()
    assert rig.queue.drain(
        rig.workspace, deadline=time.monotonic() + 20, cancel_check=lambda: False
    )
    assert rig.settle()[0][:2] == ("idle", 2)


def test_a_moving_workspace_starts_nothing_and_stops_what_runs(make: Any) -> None:
    rig = make(Runner(hold_at=0))
    coordinator = get_quiescence_coordinator()
    rig.request()
    assert rig.runner.held.wait(20)
    coordinator.suspend_target(rig.workspace)
    try:
        rig.runner.release.set()
        assert rig.settle() == [("idle", 1, 7, 0, None)]
        rig.request()
        assert rig.queue._thread is None
    finally:
        coordinator.release_target(rig.workspace)
    rig.request()
    assert rig.settle() == [("ready", 7, 7, 0, None)]


def test_a_move_drains_the_shared_queue(make: Any) -> None:
    rig = make(Runner(hold_at=1))
    rig.queue = video_prepare_queue()
    rig.request()
    assert rig.runner.held.wait(20)
    threading.Timer(0.1, rig.runner.release.set).start()
    with get_quiescence_coordinator().prepare_and_drain(rig.workspace, timeout_sec=20.0):
        assert rig.rows()[0][:2] == ("idle", 2)


def test_a_replaced_workspace_is_forgotten(make: Any) -> None:
    rig = make()
    ref = capture_workspace(rig.workspace)
    rig.request(workspace=WorkspaceRef(ref.path, "someone-else"))
    assert rig.settle() == [("idle", 0, 7, 0, None)]
    assert rig.runner.assets == []


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (CodedValueError("bad", code="unsafe_video_cache_path"), "unsafe_video_cache_path"),
        (RuntimeError("boom"), "video_prepare_failed"),
    ],
)
def test_an_error_outside_ffmpeg_stops_the_camera(
    make: Any, monkeypatch: pytest.MonkeyPatch, error: Exception, expected: str
) -> None:
    rig = make()

    def broken(_keep: object, **_options: object) -> bool:
        raise error

    monkeypatch.setattr(rig.service, "make_room", broken)
    rig.request()
    assert rig.settle() == [("failed", 0, 7, 0, expected)]


def test_a_busy_workspace_is_tried_again(make: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(video_prepare, "BUSY_RETRY_SEC", 0.01)
    rig = make()
    real, calls = video_prepare.operation, []

    def busy_once(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        if len(calls) == 1:
            raise WorkspaceBusyError
        return real(*args, **kwargs)

    monkeypatch.setattr(video_prepare, "operation", busy_once)
    rig.request()
    assert rig.settle() == [("ready", 7, 7, 0, None)]


def test_stop_ends_every_workspace(make: Any) -> None:
    rig = make(Runner(hold_at=0))
    rig.request(count=2)
    assert rig.runner.held.wait(20)
    threading.Timer(0.05, rig.runner.release.set).start()
    rig.queue.stop()
    assert rig.queue._thread is None
    assert len(rig.runner.assets) == 1


def test_stale_workspace_error_is_the_replaced_workspace_signal(make: Any) -> None:
    rig = make()
    with (
        pytest.raises(StaleWorkspaceError),
        video_prepare.operation(WorkspaceRef(rig.workspace, "someone-else")),
    ):
        pass
