"""A video render is a job of its own: it can be cancelled and doesn't hold up other work (#6038)."""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from tests.test_video_export_master import _PROBE
from tests.test_video_export_master import episode as episode  # the fixture

from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.models import save_project
from podcast_mcp.services.jobs import Job, JobManager, JobSlotBusyError
from podcast_mcp.services.media import (
    SocialClipRenderOptions,
    SocialClipRequest,
    VideoExportRequest,
    VideoRenderOptions,
    video_render,
)
from podcast_mcp.services.media._video_ffmpeg_run import run_video_ffmpeg
from podcast_mcp.services.pipeline import PipelineService
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.process import TimeoutExpired
from podcast_mcp.util.project_state import render_cancel_scope

_SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]


@pytest.fixture
def encoding(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """FFmpeg that never finishes; the event is set once a render reached it."""
    reached = threading.Event()

    def encode(_argv: Sequence[str]) -> None:
        reached.set()
        run_video_ffmpeg(_SLEEP, 60.0)

    monkeypatch.setattr(video_render, "_default_runner", encode)
    monkeypatch.setattr(video_render, "probe_video_encoder_tier", lambda _engine: _PROBE)
    return reached


def _cancel(manager: JobManager, job: Job) -> None:
    assert manager.cancel(job.id) is job
    manager.wait(job, timeout=20)


@pytest.mark.parametrize(
    "request_",
    [VideoExportRequest(), VideoExportRequest(clip=SocialClipRequest("best", 1.0, 3.0))],
)
def test_cancel_stops_ffmpeg_and_leaves_nothing(
    episode: Any, encoding: threading.Event, request_: VideoExportRequest
) -> None:
    manager = JobManager()
    job = manager.start_video_export(episode.path, request_)
    assert encoding.wait(30)

    asked = time.monotonic()
    _cancel(manager, job)

    assert time.monotonic() - asked < 10
    assert job.snapshot()["status"] == "cancelled"
    assert job.snapshot()["message"] == "Video export cancelled"
    root: Path = episode.path.parent
    assert not [p for p in root.rglob("*.mp4") if "raw" not in p.parts]
    assert not list(root.rglob(".master-*"))


def test_the_mix_can_be_refreshed_while_a_video_renders(
    episode: Any, encoding: threading.Event
) -> None:
    manager = JobManager()
    video = manager.start_video_export(episode.path, VideoExportRequest())
    assert encoding.wait(30)

    refresh = manager.wait(manager.start_render_preview(episode.path), timeout=60)

    assert refresh.status == "ok"
    status = manager.status(str(episode.path))
    assert status["job"] is not None
    assert status["job"]["id"] == video.id
    assert {job["id"] for job in status["jobs"]} == {video.id, refresh.id}
    with pytest.raises(JobSlotBusyError, match="video export or Collect media is still running"):
        manager.start_video_export(episode.path, VideoExportRequest())
    _cancel(manager, video)
    assert manager.status(str(episode.path))["running"] is False


def test_cancel_without_an_id_leaves_the_video_running(
    episode: Any, encoding: threading.Event
) -> None:
    manager = JobManager()
    video = manager.start_video_export(episode.path, VideoExportRequest())
    assert encoding.wait(30)
    assert manager.cancel() is None
    assert video.status == "running"
    assert manager.get_job(video.id) is video
    _cancel(manager, video)


def test_a_later_video_never_hides_the_job_in_the_main_slot(
    episode: Any, encoding: threading.Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    monkeypatch.setattr(PipelineService, "render_preview", lambda *_a, **_k: release.wait(30))
    manager = JobManager()
    refresh = manager.start_render_preview(episode.path)
    video = manager.start_video_export(episode.path, VideoExportRequest())
    try:
        assert encoding.wait(30)
        primary = manager.status(str(episode.path))["job"]
        assert primary is not None
        assert primary["id"] == refresh.id
    finally:
        release.set()
        _cancel(manager, video)


_OPENH264 = VideoEncoderProbe(
    tier="openh264",
    encoder="libopenh264",
    hw_status="hw: none",
    candidates_listed=("libopenh264",),
    failed_candidates=(),
    ffmpeg_sha256="b" * 64,
)
_CLIP = SocialClipRequest("best", 1.0, 3.0)


def _refused(episode: Any, request: VideoExportRequest) -> str:
    manager = JobManager()
    with pytest.raises(CodedValueError) as refusal:
        manager.start_video_export(episode.path, request)
    assert manager.status(str(episode.path))["jobs"] == []
    return refusal.value.code


@pytest.mark.usefixtures("encoding")
@pytest.mark.parametrize("clip", [None, _CLIP])
def test_an_episode_with_every_track_muted_is_refused_at_once(
    episode: Any, clip: SocialClipRequest | None
) -> None:
    episode.project.timeline.tracks[0].muted = True
    save_project(episode.project)
    assert _refused(episode, VideoExportRequest(clip=clip)) == "missing_media"


@pytest.mark.usefixtures("encoding")
@pytest.mark.parametrize("clip", [None, _CLIP])
def test_a_missing_camera_file_is_refused_at_once(
    episode: Any, clip: SocialClipRequest | None
) -> None:
    (episode.path.parent / "raw" / "cam.mp4").unlink()
    assert _refused(episode, VideoExportRequest(clip=clip)) == "missing_media"


@pytest.mark.usefixtures("encoding")
def test_a_missing_master_file_is_refused_at_once(episode: Any) -> None:
    gone = "exports/gone.wav"
    for request in (
        VideoExportRequest(VideoRenderOptions(master_audio_path=gone)),
        VideoExportRequest(
            clip=SocialClipRequest(
                "best", 1.0, 3.0, SocialClipRenderOptions(master_audio_path=gone)
            )
        ),
    ):
        _refused(episode, request)


def test_a_size_the_encoder_cannot_make_is_refused_at_once(
    episode: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(video_render, "probe_video_encoder_tier", lambda _engine: _OPENH264)
    request = VideoExportRequest(VideoRenderOptions(preset_id="youtube_4k"))
    assert _refused(episode, request) == "no_encoder"


def test_a_render_past_its_time_limit_is_stopped() -> None:
    began = time.monotonic()
    with render_cancel_scope(lambda: False), pytest.raises(TimeoutExpired):
        run_video_ffmpeg(_SLEEP, 0.3)
    assert time.monotonic() - began < 10


def test_a_video_that_could_not_start_leaves_the_slot_free(
    episode: Any, encoding: threading.Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = JobManager()

    def no_thread(_self: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patched:
        patched.setattr(threading.Thread, "start", no_thread)
        with pytest.raises(RuntimeError, match="new thread"):
            manager.start_video_export(episode.path, VideoExportRequest())
    assert manager.status(str(episode.path))["running"] is False

    video = manager.start_video_export(episode.path, VideoExportRequest())
    assert encoding.wait(30)
    _cancel(manager, video)
