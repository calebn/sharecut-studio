"""Everyone's camera of a recorder's folder, imported and lined up in one job (#6033)."""

from __future__ import annotations

import errno
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from tests.test_camera_sound_sync import _camera, ws
from tests.test_video_ingest_routes import _make_client
from tests.test_video_sound_sync import heard, lead_part

from podcast_mcp.engines import video_identity
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs import JobManager
from podcast_mcp.services.media import (
    CamerasImportResult,
    CameraSoundSyncResult,
    CameraToImport,
    _camera_files,
    camera_batch_import,
    import_cameras,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress, NullProgress, bind_progress
from podcast_mcp.util.project_state import ProjectBusyError

__all__ = ["ws"]


class CollectingProgress(NullProgress):
    """The steps of the import, as the bar is told them."""

    def __init__(self) -> None:
        self.steps: list[int] = []

    def update(self, task_id: str, current: int, **_kwargs: Any) -> None:
        if task_id == "video_import":
            self.steps.append(current)


SYNCED = CameraSoundSyncResult((), (), ())


def _person(path: Path, label: str, track: str = "host") -> CameraToImport:
    return CameraToImport((path,), label, track)


def _labels(ws: ProjectWorkspace) -> list[str]:
    return [c.label for c in ProjectWorkspace.open(ws.path).project.timeline.cameras]


def test_everyone_comes_in_once_and_is_lined_up(ws: ProjectWorkspace, tmp_path: Path) -> None:
    ann = _camera(tmp_path / "ann.mov", heard(lead_part(10.0, 60.0)))
    bob = _camera(tmp_path / "bob.mov", None)
    people = [_person(ann, "Ann"), _person(bob, "Bob"), _person(ann, "Gone", "nobody")]

    first = import_cameras(ws.path, cameras=people[:1], storage_mode="reference")
    assert first == CamerasImportResult(("Ann",), (), (), synced=("Ann",))

    result = import_cameras(ws.path, cameras=people, storage_mode="reference", lip_offset_ms=20)
    assert (result.imported, result.present) == (("Bob",), ("Ann",))
    assert [row.label for row in result.refused] == ["Gone"]
    assert (result.synced, result.not_heard) == ((), ("Bob",))
    assert _labels(ws) == ["Ann", "Bob"]


def test_one_that_fails_leaves_the_others_in(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = [
        _camera(tmp_path / f"{name}.mov", heard(lead_part(at, at + 30.0)))
        for name, at in (("ann", 10.0), ("bob", 50.0), ("cy", 90.0))
    ]
    copy = _camera_files._copy

    def no_room_for_bob(source: Path, *args: Any) -> Any:
        if source.name == "bob.mov":
            raise OSError(errno.ENOSPC, "No space left on device", str(tmp_path / "secret"))
        return copy(source, *args)

    monkeypatch.setattr(_camera_files, "_copy", no_room_for_bob)
    people = [
        _person(files[0], "Ann"),
        _person(files[1], "Bob"),
        _person(files[2], "Cy"),
        _person(tmp_path / "gone.mov", "Dee"),
        CameraToImport((files[0], files[1]), "Both", "host"),
        _person(files[1], "Eve", "nobody"),
    ]
    result = import_cameras(ws.path, cameras=people, storage_mode="copy")
    assert result.imported == ("Ann", "Cy")
    assert result.synced == ("Ann", "Cy")
    reasons = {row.label: row.reason for row in result.refused}
    assert reasons["Bob"].startswith("The disk is full")
    assert reasons["Dee"] == "Its files can't be read."
    # One of its files is in the show, so it is not clear which camera it is.
    assert reasons["Both"] == "ann.mov is already in Ann."
    assert reasons["Eve"] == "Its track isn't in the show."
    assert str(tmp_path) not in str(result.to_dict())


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (ProjectBusyError("busy"), "The project was busy. Try again."),
        (
            CodedValueError("need 13581149 bytes", code="insufficient_disk_space"),
            "There isn't enough disk space.",
        ),
        (
            CodedValueError("ffprobe said no", code="probe_failed"),
            "Its file can't be read as video. It may be damaged or still copying.",
        ),
        (CodedValueError("/Users/someone/x.mov is odd", code="odd"), "Its files can't be read."),
        (RuntimeError("exit 1"), "Its files can't be read."),
    ],
)
def test_reasons_are_for_a_podcaster(
    error: Exception,
    said: str,
    ws: ProjectWorkspace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise error

    monkeypatch.setattr(camera_batch_import, "import_video_camera", fail)
    path = tmp_path / "a.mov"
    path.write_bytes(b"a")
    result = import_cameras(ws.path, cameras=[_person(path, "Ann")])
    assert [row.reason for row in result.refused] == [said]


def test_a_sync_that_breaks_off_does_not_call_the_import_failed(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def gone(*_args: Any, **_kwargs: Any) -> Any:
        raise CodedValueError("This project has no video.", code="no_video")

    monkeypatch.setattr(camera_batch_import, "sync_cameras_from_sound", gone)
    ann = _camera(tmp_path / "ann.mov", heard(lead_part(10.0, 30.0)))
    result = import_cameras(ws.path, cameras=[_person(ann, "Ann")], storage_mode="reference")
    assert result == CamerasImportResult(("Ann",), (), (), sync_failed=True)


def test_progress_and_the_lip_offset_reach_each_camera(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = [
        _camera(tmp_path / f"{n}.mov", heard(lead_part(at, at + 20.0)))
        for n, at in ((1, 10.0), (2, 40.0))
    ]
    asked: list[Any] = []
    real = camera_batch_import.import_video_camera

    def watched(*args: Any, options: Any, **kwargs: Any) -> Any:
        asked.append(options.sync_evidence.lip_offset_ms)
        return real(*args, options=options, **kwargs)

    monkeypatch.setattr(camera_batch_import, "import_video_camera", watched)
    monkeypatch.setattr(camera_batch_import, "sync_cameras_from_sound", lambda *_a, **_k: SYNCED)
    progress = CollectingProgress()
    with bind_progress(progress):
        import_cameras(
            ws.path,
            cameras=[_person(path, path.stem) for path in files],
            storage_mode="copy",
            lip_offset_ms=30,
        )
    assert asked == [30, 30]
    steps = progress.steps
    assert steps == sorted(steps)
    assert 100 in steps and steps[-1] == 200


def test_a_project_that_is_gone_fails_the_job(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        import_cameras(tmp_path / "no.sharecut", cameras=[_person(tmp_path / "a.mov", "Ann")])


def test_a_cancel_keeps_what_is_in_and_stops_within_a_file(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(video_identity, "DEFAULT_STREAM_CHUNK_BYTES", 1024)
    ann = _camera(tmp_path / "ann.mov", heard(lead_part(10.0, 30.0)))
    bob = _camera(tmp_path / "bob.mov", heard(lead_part(40.0, 60.0)))

    def once_ann_is_in() -> bool:
        return _labels(ws) == ["Ann"]

    with pytest.raises(CancelledProgress):
        import_cameras(
            ws.path,
            cameras=[_person(ann, "Ann"), _person(bob, "Bob")],
            storage_mode="reference",
            cancel_check=once_ann_is_in,
        )
    assert _labels(ws) == ["Ann"]


def test_the_app_runs_it_as_a_job(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    ann = _camera(tmp_path / "ann.mov", heard(lead_part(10.0, 60.0)))
    client, _ = _make_client(served_project=ws.path)
    jobs: JobManager = cast(FastAPI, client.app).state.jobs
    run = "/api/video/cameras/import/run"
    body = {
        "cameras": [{"source_paths": [str(ann)], "label": "Ann", "follows_track_id": "host"}],
        "storage_mode": "reference",
    }
    started = client.post(run, json=body)
    assert started.status_code == 200, started.text
    assert started.json()["job"]["kind"] == "video_import"
    job = jobs.get_job(started.json()["job_id"])
    assert job is not None
    done = jobs.wait(job, timeout=60).snapshot()
    assert done["status"] == "ok"
    assert done["result"] == {
        "imported": ["Ann"],
        "present": [],
        "refused": [],
        "synced": ["Ann"],
        "not_heard": [],
        "missing": [],
        "sync_failed": False,
    }
    assert client.post(run, json={"cameras": []}).status_code == 422
    escape = {**body["cameras"][0], "source_paths": ["../ann.mov"]}  # type: ignore[index]
    assert client.post(run, json={"cameras": [escape]}).status_code == 400
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    assert client.post(run, json=body).status_code == 403
