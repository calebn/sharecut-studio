"""The import of one camera as a job: how far it is, Cancel, and edits made meanwhile (#6033)."""

from __future__ import annotations

import re
import signal
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from tests.test_camera_cli import _cli
from tests.test_camera_sound_sync import _camera, ws
from tests.test_video_ingest_routes import RUN_IMPORT, _import, _make_client
from tests.test_video_ingest_service import _fake_file, _fake_probe, _opts, _workspace
from tests.test_video_sound_sync import heard, lead_part

from podcast_mcp.cli.cancel import CANCELLED_EXIT_CODE
from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.media import (
    CameraToImport,
    _camera_files,
    camera_batch_import,
    import_camera,
    import_cameras,
    remove_camera,
    video_ingest,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress, NullProgress, bind_progress

__all__ = ["ws"]

MODES = ["copy", "reference"]
PIECE = 1_000_000


class Heard(NullProgress):
    def __init__(self) -> None:
        self.said: list[str | None] = []

    def message(self, task_id: str, text: str, **_given: Any) -> None:
        if task_id == "video_import":
            self.said.append(text)

    def update(self, task_id: str, current: int, **given: Any) -> None:
        if task_id == "video_import":
            self.said.append(given["message"])


@pytest.fixture
def show(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectWorkspace:
    """A show for files whose sound nobody can hear."""
    monkeypatch.setattr(_camera_files, "_CHUNK", PIECE)
    monkeypatch.setattr("podcast_mcp.util.progress.task.PROGRESS_UPDATE_MIN_INTERVAL_SEC", 0)
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    return _workspace(tmp_path)


@pytest.fixture
def clip(tmp_path: Path) -> Path:
    return _fake_file(tmp_path / "card", "ann.mp4", b"V" * (2 * PIECE))


def _while_reading(monkeypatch: pytest.MonkeyPatch, do: Callable[[], object]) -> None:
    """Runs *do* once, when the first piece of a file was read, or copied."""
    chunks, todo = _camera_files._chunks, [do]

    def read(source: Path, name: str) -> Iterator[bytes]:
        for chunk in chunks(source, name):
            yield chunk
            if todo:
                todo.pop()()

    monkeypatch.setattr(_camera_files, "_chunks", read)


def _edit(show: ProjectWorkspace, change: Callable[[EpisodeProject], None]) -> None:
    other = ProjectWorkspace.open(show.path)
    submit_system_mutation(other, "edited", change, mode="mutate", client_id="system:test")


def _cameras(show: ProjectWorkspace) -> dict[str, int]:
    cameras = ProjectWorkspace.open(show.path).project.timeline.cameras
    return {camera.label: len(camera.media) for camera in cameras}


def _made(show: ProjectWorkspace) -> list[Path]:
    """What is in the folder of the copies, also of one that stopped halfway."""
    return sorted((show.project.raw_dir() / "video").rglob("*"))


def _bring(show: ProjectWorkspace, clip: Path, **given: Any) -> Any:
    if "camera_id" not in given:
        given = {"follows_track_id": "host", "label": "Ann", **given}
    return import_camera(show.path, source_paths=[clip], options=_opts(), **given)


@pytest.mark.parametrize("mode", MODES)
def test_it_says_which_file_and_how_far(show: ProjectWorkspace, clip: Path, mode: str) -> None:
    progress = Heard()
    with bind_progress(progress):
        _bring(show, clip, storage_mode=mode)
    doing = "Copying" if mode == "copy" else "Reading"
    assert progress.said[:5] == [
        "Checking the files",
        f"{doing} ann.mp4, 0 of 2 MB",
        f"{doing} ann.mp4, 1 of 2 MB",
        f"{doing} ann.mp4, 2 of 2 MB",
        "Saving the show",
    ]


def test_everyones_import_says_whose_file_first_and_the_count_last(
    show: ProjectWorkspace, clip: Path
) -> None:
    bob = _fake_file(clip.parent, "bob.mp4", b"B" * PIECE)
    people = [CameraToImport((clip,), "Ann", "host"), CameraToImport((bob,), "Bob", "host")]
    progress = Heard()
    with bind_progress(progress):
        import_cameras(show.path, cameras=people, storage_mode="copy", options=_opts())
    # The app speaks a line without its closing count, so once for each file.
    for said in (
        "Ann, 1 of 2: Copying ann.mp4, 1 of 2 MB",
        "Ann, 1 of 2: Copying ann.mp4, 2 of 2 MB",
        "Bob, 2 of 2: Copying bob.mp4, 1 of 1 MB",
    ):
        assert said in progress.said


@pytest.mark.parametrize("during", ["last look at the file", "wait for the project"])
@pytest.mark.parametrize("mode", MODES)
def test_a_cancel_after_the_last_byte_counts_too(
    show: ProjectWorkspace, clip: Path, monkeypatch: pytest.MonkeyPatch, mode: str, during: str
) -> None:
    pressed = threading.Event()
    if during == "last look at the file":
        monkeypatch.setattr(_camera_files, "_CHUNK", 2 * PIECE)
        _while_reading(monkeypatch, pressed.set)
    else:
        submit = video_ingest.submit_camera_mutation

        def wait(*args: Any, **given: Any) -> Any:
            pressed.set()
            return submit(*args, **given)

        monkeypatch.setattr(video_ingest, "submit_camera_mutation", wait)
    before = show.path.read_bytes()
    with pytest.raises(CancelledProgress):
        _bring(show, clip, storage_mode=mode, cancel_check=pressed.is_set)
    assert show.path.read_bytes() == before
    assert _made(show) == []


@pytest.mark.parametrize("mode", MODES)
def test_the_app_runs_it_as_a_job_with_a_cancel(
    show: ProjectWorkspace, clip: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    client, app = _make_client(served_project=show.path, options=_opts())
    jobs = app.state.jobs
    reached, go_on = threading.Event(), threading.Event()

    def hold() -> None:
        reached.set()
        assert go_on.wait(20)

    camera = {"source_paths": [str(clip)], "follows_track_id": "host", "label": "Ann"}
    before = show.path.read_bytes()
    with monkeypatch.context() as patched:
        _while_reading(patched, hold)
        started = client.post(RUN_IMPORT, json={"camera": camera, "storage_mode": mode})
        assert started.status_code == 200, started.text
        job = jobs.get_job(started.json()["job_id"])
        assert reached.wait(20)
        running = job.snapshot()
        doing = "Copying" if mode == "copy" else "Reading"
        assert (running["message"], running["current"], running["total"]) == (
            f"{doing} ann.mp4, 1 of 2 MB",
            50,
            100,
        )
        busy = client.post("/api/video/cameras/sync/run", json={})
        assert busy.status_code == 409
        jobs.cancel(job.id)
        go_on.set()
        done = jobs.wait(job, timeout=20).snapshot()
    assert (done["status"], done["message"]) == ("cancelled", "Camera import cancelled")
    assert show.path.read_bytes() == before
    assert _made(show) == []

    done = _import(client, camera, storage_mode=mode)
    assert (done["status"], done["result"]["name"]) == ("ok", "Ann")
    assert _cameras(show) == {"Ann": 1}


def test_what_needs_no_reading_is_refused_before_a_job_starts(
    show: ProjectWorkspace, clip: Path
) -> None:
    client, app = _make_client(served_project=show.path, options=_opts(probe=_fake_probe("vp6")))
    unread = {"source_paths": [str(clip)], "follows_track_id": "host"}
    for camera in (
        unread,
        {**unread, "source_paths": [str(clip.with_name("gone.mp4"))]},
        {**unread, "follows_track_id": "bed"},
        {"source_paths": [str(clip)], "camera_id": "cam9"},
        {"source_paths": [str(clip)]},
    ):
        refused = client.post(RUN_IMPORT, json={"camera": camera})
        assert refused.status_code == 400, camera
    assert app.state.jobs.status()["jobs"] == []


def test_a_camera_lands_on_the_show_as_it_is_then(
    show: ProjectWorkspace, clip: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def edit(project: EpisodeProject) -> None:
        project.name = "Edited"

    def meanwhile() -> None:
        _edit(show, edit)
        _bring(show, _fake_file(clip.parent, "bob.mp4", b"another film"), label="Bob")

    _while_reading(monkeypatch, meanwhile)
    done = _bring(show, clip, storage_mode="copy")
    assert ProjectWorkspace.open(show.path).project.name == "Edited"
    assert _cameras(show) == {"Bob": 1, "Ann": 1}
    assert done.camera.camera_id == "cam2"


@pytest.mark.parametrize("gone", ["camera", "track"])
def test_what_it_was_for_can_be_gone_once_the_files_are_read(
    show: ProjectWorkspace, clip: Path, monkeypatch: pytest.MonkeyPatch, gone: str
) -> None:
    given: dict[str, Any] = {}
    if gone == "camera":
        _bring(show, _fake_file(clip.parent, "first.mp4", b"first"), storage_mode="reference")
        given["camera_id"] = "cam1"

    def drop_track(project: EpisodeProject) -> None:
        project.timeline.tracks = [t for t in project.timeline.tracks if t.id != "host"]

    def meanwhile() -> None:
        if gone == "camera":
            remove_camera(ProjectWorkspace.open(show.path), camera_id="cam1")
        else:
            _edit(show, drop_track)

    _while_reading(monkeypatch, meanwhile)
    said = "Ann was removed or replaced" if gone == "camera" else "The track that Ann follows was"
    with pytest.raises(CodedValueError, match=f"^{said}.* while its files were read"):
        _bring(show, clip, storage_mode="copy", **given)
    assert _cameras(show) == {}
    assert _made(show) == []


def test_a_camera_that_follows_someone_else_by_then_is_not_called_removed(
    show: ProjectWorkspace, clip: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def add_guest(project: EpisodeProject) -> None:
        host = next(track for track in project.timeline.tracks if track.id == "host")
        project.timeline.tracks.append(host.model_copy(update={"id": "guest", "label": "Guest"}))

    def follow_guest(project: EpisodeProject) -> None:
        project.timeline.cameras[0].follows_track_id = "guest"

    _edit(show, add_guest)
    _bring(show, _fake_file(clip.parent, "first.mp4", b"first"), storage_mode="reference")
    _while_reading(monkeypatch, lambda: _edit(show, follow_guest))
    said = "Ann was set to follow another track while its files were read. Try again."
    with pytest.raises(CodedValueError, match=f"^{re.escape(said)}$"):
        _bring(show, clip, storage_mode="copy", camera_id="cam1")
    assert _cameras(show) == {"Ann": 1}
    assert _made(show) == []


def test_ctrl_c_removes_the_copy_and_changes_nothing(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ann = _camera(tmp_path / "ann.mov", None)
    before = ws.path.read_bytes()
    monkeypatch.setattr(_camera_files, "_CHUNK", 1024)
    _while_reading(monkeypatch, lambda: signal.raise_signal(signal.SIGINT))
    ask = ("import", ann, "--track", "host", "--storage", "copy")
    said = _cli(ws, *ask, exit_code=CANCELLED_EXIT_CODE)
    assert "Cancelled. The cameras stay as they were." in said
    assert ws.path.read_bytes() == before
    assert _made(ws) == []


def test_a_cancel_while_it_is_listened_to_keeps_the_camera(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    ann = _camera(tmp_path / "ann.mov", heard(lead_part(10.0, 30.0)))
    client, app = _make_client(served_project=ws.path)
    sync = camera_batch_import.sync_cameras_from_sound

    def press_cancel(*args: Any, **given: Any) -> Any:
        jobs = app.state.jobs
        jobs.cancel(jobs.status()["job"]["id"])
        return sync(*args, **given)

    with monkeypatch.context() as patched:
        patched.setattr(camera_batch_import, "sync_cameras_from_sound", press_cancel)
        camera = {"source_paths": [str(ann)], "follows_track_id": "host", "label": "Ann"}
        done = _import(client, camera, storage_mode="reference")
    assert done["status"] == "ok"
    assert done["result"] == {
        "name": "Ann",
        "files": 1,
        "sound": None,
        "sync_failed": False,
        "sync_cancelled": True,
    }
    assert _cameras(ws) == {"Ann": 1}

    def cancelled(*_args: Any, **_given: Any) -> Any:
        raise CancelledProgress("stop")

    monkeypatch.setattr(camera_batch_import, "sync_cameras_from_sound", cancelled)
    bob = _camera(tmp_path / "bob.mov", None)
    ask = ("import", bob, "--track", "host", "--storage", "reference")
    said = _cli(ws, *ask, exit_code=CANCELLED_EXIT_CODE)
    assert "The camera is in. Cancelled before it was lined up. Run sync." in said


def test_it_is_lined_up_in_the_same_job_and_an_undo_step_of_its_own(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    ann = _camera(tmp_path / "ann.mov", heard(lead_part(10.0, 60.0)))
    client, _ = _make_client(served_project=ws.path)
    camera = {"source_paths": [str(ann)], "follows_track_id": "host", "label": "Ann"}
    done = _import(client, camera, storage_mode="reference")
    assert done["result"]["sound"] == {
        "synced": ["Ann"],
        "not_heard": [],
        "missing": [],
        "changed": [],
        "by_timecode": [],
        "to_check": [],
    }
    assert str(tmp_path) not in str(done["result"])

    def synced() -> list[bool]:
        rows = client.get("/api/video/cameras").json()["cameras"]
        return [media["synced"] for row in rows for media in row["media"]]

    assert synced() == [True]
    for left in ([False], []):
        with write_grant(WriteGrantKind.DISPATCHER):
            ProjectWorkspace.open(ws.path).undo()
        assert synced() == left
