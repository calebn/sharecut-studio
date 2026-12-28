"""Finding a camera file, and going on with a changed one, while its bytes are read (#6034)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.test_camera_cli import _cli
from tests.test_video_ingest_routes import _make_client
from tests.test_video_ingest_service import _fake_file, _fake_probe, _import, _workspace

from podcast_mcp.cli.cancel import CANCELLED_EXIT_CODE
from podcast_mcp.engines import video_identity
from podcast_mcp.engines.video_identity import DEFAULT_STREAM_CHUNK_BYTES
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.video import RemoteCopy
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.jobs import Job, JobManager
from podcast_mcp.services.media import (
    VideoImportOptions,
    _whole_read,
    camera_use_changed,
    relink_camera_media,
    remove_camera,
    use_changed_file,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress, NullProgress, bind_progress
from podcast_mcp.util.text import size_of_text, sizes_apart

FILE = {"camera_id": "cam1", "media_id": "cam1_m1"}
WAYS = ["find", "use changed"]
BODY = b"V" * (2 * DEFAULT_STREAM_CHUNK_BYTES + 5)


class Heard(NullProgress):
    def __init__(self) -> None:
        self.said: list[str] = []
        self.steps: list[tuple[int, int | None]] = []

    def message(self, task_id: str, text: str, **_kwargs: Any) -> None:
        self.said.append(text)

    def update(self, task_id: str, current: int, **given: Any) -> None:
        self.steps.append((current, given["total"]))
        self.said.append(given["message"])


@pytest.fixture
def ws(tmp_path: Path) -> ProjectWorkspace:
    ws = _workspace(tmp_path)
    _import(ws, [_fake_file(tmp_path / "card", "ann.mp4", BODY)], storage_mode="reference")
    return ProjectWorkspace.open(ws.path)


def _prepare(ws: ProjectWorkspace, way: str) -> Callable[..., Any]:
    """Moves or changes the file on disk. Answers what takes it back into the show."""
    clip = Path(_source(ws).path)
    if way == "find":
        moved = clip.parent.parent / "moved"
        moved.mkdir()
        clip.rename(moved / clip.name)
        return lambda **kw: relink_camera_media(ws, **FILE, search_roots=[moved], **kw)
    clip.write_bytes(b"title" + BODY)
    return lambda **kw: use_changed_file(ws, **FILE, probe=_fake_probe(), **kw)


def _source(ws: ProjectWorkspace) -> Any:
    project = ProjectWorkspace.open(ws.path).project
    return project.source_by_id(project.timeline.cameras[0].media[0].source_id)


def _while_reading(monkeypatch: pytest.MonkeyPatch, do: Callable[[], None]) -> None:
    """Runs *do* once, when the first piece of the file was read."""
    on_read, todo = _whole_read.WholeRead.on_read, [do]

    def read(self: _whole_read.WholeRead, *args: Any) -> None:
        on_read(self, *args)
        if todo:
            todo.pop()()

    monkeypatch.setattr(_whole_read.WholeRead, "on_read", read)


def _edit(ws: ProjectWorkspace, change: Callable[[EpisodeProject], None]) -> None:
    other = ProjectWorkspace.open(ws.path)
    submit_system_mutation(other, "edited", change, mode="mutate", client_id="system:test")


@pytest.mark.parametrize("way", WAYS)
def test_the_file_is_read_once_and_says_how_far_it_is(
    ws: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    monkeypatch.setattr("podcast_mcp.util.progress.task.PROGRESS_UPDATE_MIN_INTERVAL_SEC", 0)
    read: list[str] = []

    def counted(path: Path, **given: Any) -> Any:
        read.append(path.name)
        return hashed(path, **given)

    hashed = video_identity.stream_sha256
    monkeypatch.setattr(video_identity, "stream_sha256", counted)
    monkeypatch.setattr(camera_use_changed, "stream_sha256", counted)
    take = _prepare(ws, way)
    heard = Heard()
    with bind_progress(heard):
        take()
    assert read == ["ann.mp4"]
    assert heard.said == [
        "Looking for ann.mp4" if way == "find" else "Reading ann.mp4",
        "Reading ann.mp4, 4 of 8 MB",
        "Reading ann.mp4, 8 of 8 MB",
        "Reading ann.mp4, 8 of 8 MB",
    ]
    assert heard.steps == [(49, 100), (99, 100), (100, 100)]


def test_a_file_that_does_not_fit_is_not_read_in_full(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def whole(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("read in full")

    monkeypatch.setattr(video_identity, "stream_sha256", whole)
    _fake_file(tmp_path / "other", "ann.mp4", BODY.lower())
    with pytest.raises(CodedValueError, match="isn't there"):
        relink_camera_media(ws, **FILE, search_roots=[tmp_path / "other"])


@pytest.mark.parametrize("way", WAYS)
def test_a_cancel_stops_the_reading_and_changes_nothing(
    ws: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    take = _prepare(ws, way)
    before = ws.path.read_bytes()
    pressed, read = threading.Event(), []
    on_read = _whole_read.WholeRead.on_read

    def press(self: _whole_read.WholeRead, path: Path, now: Any) -> None:
        read.append(now.bytes_read)
        pressed.set()
        on_read(self, path, now)

    monkeypatch.setattr(_whole_read.WholeRead, "on_read", press)
    with pytest.raises(CancelledProgress):
        take(cancel_check=pressed.is_set)
    assert read == [DEFAULT_STREAM_CHUNK_BYTES]
    assert ws.path.read_bytes() == before


@pytest.mark.parametrize("way", WAYS)
def test_an_edit_made_meanwhile_stays(
    ws: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    take = _prepare(ws, way)
    old = _source(ws)

    def edit(project: EpisodeProject) -> None:
        project.timeline.cameras[0].label = "Wide"
        source = project.source_by_id(old.id)
        assert source is not None and source.storage is not None
        # A copy to the bucket has a job of its own.
        source.storage.remote = RemoteCopy(
            profile="studio",
            key="originals/ann.mp4",
            sha256=source.storage.sha256 or "",
            size_bytes=len(BODY),
            verified_at="2026-12-20T00:00:00+00:00",
        )

    _while_reading(monkeypatch, lambda: _edit(ws, edit))
    take()
    assert ProjectWorkspace.open(ws.path).project.timeline.cameras[0].label == "Wide"
    now = _source(ws)
    assert (now.path == old.path) is (way == "use changed")
    assert (now.storage.sha256 == old.storage.sha256) is (way == "find")


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("instead", [True, False])
def test_a_camera_that_was_replaced_meanwhile_stays_as_it_is(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, way: str, instead: bool
) -> None:
    take = _prepare(ws, way)
    other = _fake_file(tmp_path / "card", "bob.mp4", b"another film")

    def replace() -> None:
        remove_camera(ProjectWorkspace.open(ws.path), camera_id="cam1")
        if instead:  # the free id is used again
            _import(ProjectWorkspace.open(ws.path), [other], storage_mode="reference")

    _while_reading(monkeypatch, replace)
    with pytest.raises(CodedValueError, match="changed in the show meanwhile"):
        take()
    cameras = ProjectWorkspace.open(ws.path).project.timeline.cameras
    assert [Path(_source(ws).path).name for _ in cameras] == (["bob.mp4"] if instead else [])


def test_a_drive_that_goes_away_meanwhile_is_told_in_words(
    ws: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    take = _prepare(ws, "use changed")
    _while_reading(monkeypatch, Path(_source(ws).path).unlink)
    with pytest.raises(CodedValueError, match=r"^ann\.mp4 can't be read\. Check the card or disk"):
        take()


# ---------------------------------------------------------------- the job, and the command line


def _start(client: TestClient, roots: list[str] | None) -> Job:
    started = client.post(
        "/api/video/cameras/cam1/relink/run",
        json={"media_id": "cam1_m1", "search_roots": roots},
    )
    assert started.status_code == 200, started.text
    assert started.json()["job"]["kind"] == "video_relink"
    job = cast(FastAPI, client.app).state.jobs.get_job(started.json()["job_id"])
    assert isinstance(job, Job)
    return job


@pytest.mark.parametrize("way", WAYS)
def test_the_app_runs_it_as_a_job_with_a_cancel(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    _prepare(ws, way)
    roots = [str(tmp_path / "moved")] if way == "find" else None
    client, app = _make_client(
        served_project=ws.path, options=VideoImportOptions(probe=_fake_probe())
    )
    jobs: JobManager = app.state.jobs
    reached, go_on = threading.Event(), threading.Event()

    def hold() -> None:
        reached.set()
        assert go_on.wait(20)

    with monkeypatch.context() as patched:
        _while_reading(patched, hold)
        before = ws.path.read_bytes()
        job = _start(client, roots)
        assert reached.wait(20)
        running = job.snapshot()
        assert (running["message"], running["current"], running["total"]) == (
            "Reading ann.mp4, 4 of 8 MB",
            49,
            100,
        )
        busy = client.post("/api/video/cameras/sync/run", json={})
        assert (
            busy.status_code == 409
            and "a camera file check or an auto-frame" in busy.json()["detail"]
        )
        jobs.cancel(job.id)
        go_on.set()
        done = jobs.wait(job, timeout=20).snapshot()
    assert (done["status"], done["message"]) == ("cancelled", "Camera file check cancelled")
    assert ws.path.read_bytes() == before

    done = jobs.wait(_start(client, roots), timeout=20).snapshot()
    assert (done["status"], done["message"]) == ("ok", "Camera file in use")
    assert done["result"] is not None and done["result"]["path"] == "ann.mp4"
    assert str(tmp_path) not in str(done["result"])
    (media,) = client.get("/api/video/cameras").json()["cameras"][0]["media"]
    assert media["file_state"] == "present"


def test_a_file_named_cancelled_that_is_not_found_is_no_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    ws = _workspace(tmp_path)
    clip = _fake_file(tmp_path / "card", "cancelled tour.mp4", BODY)
    _import(ws, [clip], storage_mode="reference")
    clip.unlink()
    (tmp_path / "moved").mkdir()
    client, app = _make_client(served_project=ws.path)
    done = app.state.jobs.wait(_start(client, [str(tmp_path / "moved")]), timeout=20).snapshot()
    assert (done["status"], done["message"]) == (
        "error",
        "cancelled tour.mp4 isn't there. Only the same file counts, not a new export of it.",
    )


def test_what_needs_no_reading_is_refused_before_a_job_starts(
    ws: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    client, app = _make_client(served_project=ws.path)
    run = "/api/video/cameras/cam1/relink/run"
    same = client.post(run, json={"media_id": "cam1_m1"})
    assert (same.status_code, same.json()["detail"]) == (
        400,
        "ann.mp4 is the imported file. There is nothing to change.",
    )
    assert client.post(run, json={"media_id": "gone", "search_roots": ["raw"]}).status_code == 400
    assert app.state.jobs.status()["jobs"] == []


def test_ctrl_c_changes_nothing(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prepare(ws, "find")
    before = ws.path.read_bytes()

    def interrupt() -> None:
        raise CancelledProgress("stop")

    ask = ("relink", tmp_path / "moved", "--camera", "cam1", "--file", "cam1_m1")
    with monkeypatch.context() as patched:
        _while_reading(patched, interrupt)
        said = _cli(ws, *ask, exit_code=CANCELLED_EXIT_CODE)
    assert "Cancelled. The cameras stay as they were." in said
    assert ws.path.read_bytes() == before
    assert "cam1 cam1_m1 is at " in _cli(ws, *ask)


@pytest.mark.parametrize(
    ("done", "total", "said"),
    [
        (12_300_000_000, 40_000_000_000, "12 of 40 GB"),
        (1_200_000_000, 4_500_000_000, "1.2 of 4.5 GB"),
        (900_000, 12_000_000, "1 of 12 MB"),
        (0, 5_000, "0 of 5 KB"),
    ],
)
def test_sizes_are_in_the_unit_of_the_whole_file(done: int, total: int, said: str) -> None:
    assert size_of_text(done, total) == said


@pytest.mark.parametrize(
    ("more", "less", "said"),
    [
        (5_000_000_000, 850_000_000, ("5.0 GB", "850 MB")),
        (5_100_000_000, 5_000_000_000, ("5.1 GB", "5.0 GB")),
        (5_020_000_000, 4_980_000_000, ("5.02 GB", "4.98 GB")),
        (1_000_000_000, 999_000_000, ("1.000 GB", "0.999 GB")),
        (12_300_000, 11_900_000, ("12.3 MB", "11.9 MB")),
        (850_600, 850_200, ("851 KB", "850 KB")),
        (5, 5, ("0 KB", "0 KB")),
    ],
)
def test_two_sizes_that_differ_never_read_the_same(
    more: int, less: int, said: tuple[str, str]
) -> None:
    assert sizes_apart(more, less) == said
