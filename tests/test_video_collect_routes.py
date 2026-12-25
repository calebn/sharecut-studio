"""Host routes for Collect media and the offline slate's file state (#6033, VID-06)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.test_video_ingest_routes import _make_client

from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.models import EpisodeProject, SourceRecording, Track, save_project
from podcast_mcp.models.timeline import MediaAsset
from podcast_mcp.models.video import (
    Camera,
    CameraMedia,
    MediaStorage,
    RemoteCopy,
    VideoStreamInfo,
)
from podcast_mcp.services.jobs import Job, JobManager
from podcast_mcp.services.media import _video_file_check, storage_collect
from podcast_mcp.services.pipeline import PipelineService

PAYLOAD = b"camera-frames-" * 512


def _project(
    tmp_path: Path, *, storage: MediaStorage | None = None, path: str | None = None
) -> tuple[Path, Path]:
    card = tmp_path / "card"
    card.mkdir()
    original = card / "cam.mov"
    original.write_bytes(PAYLOAD)
    fp = compute_quick_fp(original)
    workspace = tmp_path / "ep"
    workspace.mkdir(exist_ok=True)
    proj = EpisodeProject.create("Video Episode", str(workspace))
    proj.sources = [
        SourceRecording(id="lead", path="raw/lead.wav", speaker="Host", duration_sec=30.0),
        SourceRecording(
            id="cam1_src1",
            path=path if path is not None else str(original),
            duration_sec=12.0,
            video=VideoStreamInfo(
                codec="h264", width=64, height=48, fps_num=30, fps_den=1, duration_sec=12.0
            ),
            storage=storage
            or MediaStorage(mode="reference", quick_fp=fp.digest, size_bytes=fp.size_bytes),
        ),
    ]
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            speaker="Host",
            media=MediaAsset(path="raw/lead.wav", duration_sec=30.0),
        )
    ]
    proj.timeline.cameras = [
        Camera(
            id="cam1",
            label="Host Cam",
            follows_track_id="host",
            media=[CameraMedia(id="cam1_m1", source_id="cam1_src1")],
        )
    ]
    return save_project(proj), original


def _media(client, project: Path) -> dict:  # type: ignore[no-untyped-def,type-arg]
    body = client.get("/api/video/cameras", params={"path": str(project)}).json()
    return body["cameras"][0]["media"][0]


def _start(client: TestClient, project: Path, expect_files: int = 1) -> Job:
    started = client.post(
        "/api/video/cameras/collect/run",
        params={"path": str(project)},
        json={"expect_files": expect_files, "expect_bytes": len(PAYLOAD)},
    )
    assert started.status_code == 200, started.text
    assert started.json()["job"]["kind"] == "video_collect"
    job: Job = cast(FastAPI, client.app).state.jobs.get_job(started.json()["job_id"])
    return job


def _collect(client: TestClient, project: Path, expect_files: int = 1) -> dict[str, Any]:
    job = _start(client, project, expect_files)
    jobs: JobManager = cast(FastAPI, client.app).state.jobs
    return dict(jobs.wait(job, timeout=20).snapshot())


@pytest.fixture(autouse=True)
def _video_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")


def test_collect_plans_then_copies_and_never_shows_a_host_path(tmp_path: Path) -> None:
    project, original = _project(tmp_path)
    client, _ = _make_client(served_project=project)
    assert _media(client, project)["file_state"] == "present"

    dry = client.post("/api/video/cameras/collect", params={"path": str(project)})
    assert dry.status_code == 200, dry.text
    plan = dry.json()
    assert (plan["apply"], plan["would_collect"], plan["bytes_to_copy"]) == (
        False,
        1,
        len(PAYLOAD),
    )
    assert str(tmp_path) not in dry.text

    assert "cam.mov" not in dry.text

    done = _collect(client, project)
    assert done["status"] == "ok"
    assert done["result"]["collected"] == 1 and done["result"]["failures"] == 0
    media = _media(client, project)
    assert media["storage_mode"] == "copy" and media["display_path"] == "raw/video/cam.mov"
    assert media["file_state"] == "present"
    assert original.read_bytes() == PAYLOAD


def test_a_missing_original_shows_offline_and_is_not_collected(tmp_path: Path) -> None:
    project, original = _project(tmp_path)
    original.unlink()
    client, _ = _make_client(served_project=project)
    assert _media(client, project)["file_state"] == "missing"
    plan = client.post("/api/video/cameras/collect", params={"path": str(project)}).json()
    assert (plan["offline"], plan["failures"], plan["would_collect"]) == (1, 1, 0)


@pytest.mark.parametrize("kept_in", ["the project", "its own folder"])
def test_another_file_in_its_place_shows_as_changed_until_the_original_is_back(
    tmp_path: Path, kept_in: str
) -> None:
    project, camera = _project(tmp_path)
    client, _ = _make_client(served_project=project)
    if kept_in == "the project":
        _collect(client, project)
        camera = project.parent / "raw/video/cam.mov"
    camera.write_bytes(b"another film")
    assert _media(client, project)["file_state"] == "changed"
    camera.write_bytes(PAYLOAD)
    assert _media(client, project)["file_state"] == "present"


def test_the_camera_list_never_reads_a_camera_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, camera = _project(tmp_path)
    client, _ = _make_client(served_project=project)
    camera.write_bytes(PAYLOAD.upper())  # as large as the imported one

    def downloads_it(_path: Path) -> None:
        raise AssertionError("a cloud drive would download the file now")

    with monkeypatch.context() as patched:
        patched.setattr(_video_file_check, "compute_quick_fp", downloads_it)
        assert _media(client, project)["file_state"] == "present"
    # A preview was asked for, which has to read it.
    assert _video_file_check.is_another_file(camera, compute_quick_fp(project).digest)
    assert _media(client, project)["file_state"] == "changed"


def test_a_file_freed_to_the_bucket_reads_as_released(tmp_path: Path) -> None:
    sha = "a" * 64
    remote = RemoteCopy(
        profile="studio",
        key="originals/cam.mov",
        sha256=sha,
        size_bytes=len(PAYLOAD),
        verified_at="2026-12-20T00:00:00+00:00",
        released=True,
    )
    storage = MediaStorage(mode="copy", sha256=sha, size_bytes=len(PAYLOAD), remote=remote)
    project, _ = _project(tmp_path, storage=storage, path="raw/video/cam.mov")
    client, _ = _make_client(served_project=project)
    assert _media(client, project)["file_state"] == "released"


def test_collect_is_refused_with_video_off_and_without_the_plan_that_was_shown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, _ = _project(tmp_path)
    client, _ = _make_client(served_project=project)
    run = "/api/video/cameras/collect/run"
    for body in ({}, {"expect_files": 1}, {"expect_files": 1, "expect_bytes": 1, "other": 1}):
        assert client.post(run, params={"path": str(project)}, json=body).status_code == 422
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    plan = {"expect_files": 1, "expect_bytes": len(PAYLOAD)}
    for url in ("/api/video/cameras/collect", run):
        assert client.post(url, params={"path": str(project)}, json=plan).status_code == 403


def test_an_unreadable_camera_file_reads_as_missing_and_keeps_the_list_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, _ = _project(tmp_path)
    client, _ = _make_client(served_project=project)
    real_is_file = Path.is_file

    def denied(self: Path) -> bool:
        if self.name == "cam.mov":
            raise PermissionError(13, "blocked by privacy settings")
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", denied)
    response = client.get("/api/video/cameras", params={"path": str(project)})
    assert response.status_code == 200
    assert response.json()["cameras"][0]["media"][0]["file_state"] == "missing"


def test_outside_project_marks_only_files_collect_would_copy(tmp_path: Path) -> None:
    project, _ = _project(tmp_path)
    client, _ = _make_client(served_project=project)
    assert _media(client, project)["outside_project"] is True
    _collect(client, project)
    assert _media(client, project)["outside_project"] is False


def test_a_reference_already_inside_the_project_is_not_outside(tmp_path: Path) -> None:
    inside_dir = tmp_path / "ep" / "footage"
    inside_dir.mkdir(parents=True)
    (inside_dir / "cam.mov").write_bytes(PAYLOAD)
    project, _ = _project(tmp_path, path="footage/cam.mov")
    client, _ = _make_client(served_project=project)
    media = _media(client, project)
    assert media["outside_project"] is False and media["file_state"] == "present"


def test_a_run_is_refused_when_the_plan_changed(tmp_path: Path) -> None:
    project, _ = _project(tmp_path)
    client, _ = _make_client(served_project=project)
    stale = _collect(client, project, expect_files=3)
    assert (stale["status"], stale["error_code"]) == ("error", "collect_plan_changed")
    assert _media(client, project)["storage_mode"] == "reference"
    assert _collect(client, project)["result"]["collected"] == 1


def test_a_running_collect_can_be_cancelled_and_holds_up_only_video_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, _ = _project(tmp_path)
    client, app = _make_client(served_project=project)
    reached, go_on = threading.Event(), threading.Event()
    copy = storage_collect._copy_hashing

    def slow(original: Path, out: Any, on_bytes: Any) -> tuple[str, int]:
        reached.set()
        assert go_on.wait(20)
        return copy(original, out, on_bytes)

    monkeypatch.setattr(storage_collect, "_copy_hashing", slow)
    job = _start(client, project)
    assert reached.wait(20)
    again = client.post(
        "/api/video/cameras/collect/run",
        params={"path": str(project)},
        json={"expect_files": 1, "expect_bytes": len(PAYLOAD)},
    )
    assert again.status_code == 409 and "still running" in again.json()["detail"]
    # The mix can still be refreshed meanwhile.
    monkeypatch.setattr(PipelineService, "render_preview", lambda *_a, **_k: {"ok": True})
    refresh = app.state.jobs.start_render_preview(project)
    assert app.state.jobs.wait(refresh, timeout=20).status == "ok"
    app.state.jobs.cancel(job.id)
    go_on.set()
    app.state.jobs.wait(job, timeout=20)
    assert job.snapshot()["status"] == "cancelled"
    assert job.snapshot()["message"] == "Collect media cancelled"
    assert _media(client, project)["storage_mode"] == "reference"
    assert list((project.parent / "raw" / "video").iterdir()) == []


def test_a_cancel_during_the_save_comes_too_late(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, _ = _project(tmp_path)
    client, app = _make_client(served_project=project)
    submit = storage_collect._submit

    def cancelled_meanwhile(*args: Any) -> None:
        app.state.jobs.cancel(app.state.jobs.status()["jobs"][0]["id"])
        submit(*args)

    monkeypatch.setattr(storage_collect, "_submit", cancelled_meanwhile)
    done = _collect(client, project)
    assert (done["status"], done["message"]) == ("ok", "Media collected")
    assert done["result"]["collected"] == 1
    assert _media(client, project)["storage_mode"] == "copy"
