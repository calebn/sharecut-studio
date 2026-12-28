"""Studio's Free up space: progress and stop between files, the job, its exclusions and route."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.polling import wait_for
from tests.test_storage_release import _release, _statuses, _sync
from tests.test_storage_restore import ALPHA, BRAVO, KEY_ID, SECRET, MemStore, _make, profiles
from typer.testing import CliRunner

from podcast_mcp.cli.main import app as cli
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project
from podcast_mcp.services.jobs import JobManager, JobSlotBusyError
from podcast_mcp.services.media import (
    storage_modes,
    storage_release,
    storage_restore,
    storage_summary,
    storage_sync,
)
from podcast_mcp.services.media.storage_profiles import ByoProfileStore
from podcast_mcp.services.media.storage_release import ReleaseStep
from podcast_mcp.services.media.storage_summary import freeable_paths, read_panel
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import render_cancel_scope, render_lock_path

__all__ = ["profiles"]


@pytest.fixture
def store() -> MemStore:
    return MemStore()


@pytest.fixture(autouse=True)
def host(profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (storage_sync, storage_restore, storage_release, storage_modes, storage_summary):
        monkeypatch.setattr(module, "ByoProfileStore", lambda: profiles)
    for module in (storage_sync, storage_restore, storage_release):
        monkeypatch.setattr(module, "ObjectStoreClient", lambda _config: store)


@pytest.fixture
def project(tmp_workspace: Path, profiles: ByoProfileStore, store: MemStore) -> Path:
    made = _make(tmp_workspace, {"a.wav": ALPHA, "b.wav": BRAVO})
    _sync(made, profiles, store)
    return made


def _raw(project: Path, name: str) -> Path:
    return load_project(project).raw_dir() / name


def _here(project: Path) -> list[str]:
    return sorted(p.name for p in load_project(project).raw_dir().glob("*.wav"))


def test_release_reports_each_file_and_stops_between_files(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    steps: list[ReleaseStep] = []

    result = _release(
        project,
        profiles,
        store,
        on_step=steps.append,
        cancel_check=lambda: not _raw(project, "a.wav").exists(),
    )

    assert _statuses(result) == {"raw/a.wav": "released"}
    assert result.stopped is True
    assert _here(project) == ["b.wav"]
    total = len(ALPHA) + len(BRAVO)
    assert steps[0] == ReleaseStep(index=1, files=2, done_bytes=0, total_bytes=total)


def test_release_stops_on_the_requests_own_cancel(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    with render_cancel_scope(lambda: True):
        result = _release(project, profiles, store)

    assert (result.items, result.stopped) == ([], True)
    assert _here(project) == ["a.wav", "b.wav"]


class Counted(MemStore):
    def __init__(self, inner: MemStore) -> None:
        super().__init__()
        self.objects = inner.objects
        self.heads = 0

    def head_object(self, object_key: str) -> Any:
        self.heads += 1
        return super().head_object(object_key)


def test_a_stop_while_the_last_file_is_checked_keeps_it(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    counted = Counted(store)

    result = _release(project, profiles, counted, cancel_check=lambda: counted.heads == 2)

    assert _statuses(result) == {"raw/a.wav": "released"}
    assert result.stopped is True
    assert _here(project) == ["b.wav"]


def _recorded(project: Path, path: str) -> bool:
    source = next(s for s in load_project(project).sources if s.path == path)
    remote = source.storage.remote if source.storage else None
    return remote is not None and remote.released


def test_a_stop_just_before_the_delete_keeps_the_file_and_clears_its_record(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    result = _release(
        project, profiles, store, cancel_check=lambda: _recorded(project, "raw/a.wav")
    )

    assert (result.items, result.stopped) == ([], True)
    assert _here(project) == ["a.wav", "b.wav"]
    assert not _recorded(project, "raw/a.wav")


def test_the_panel_counts_what_can_be_freed(project: Path, profiles: ByoProfileStore) -> None:
    _raw(project, "b.wav").write_bytes(BRAVO + b"!")

    loaded = load_project(project)

    assert freeable_paths(loaded, profiles) == ["raw/a.wav"]
    assert read_panel(str(project), profiles=profiles)["freeable_count"] == 1


def _run(jobs: JobManager, project: Path) -> Any:
    return jobs.wait(jobs.start_release(project), timeout=10)


def test_the_job_frees_the_copied_originals_and_reports_counts_only(project: Path) -> None:
    _raw(project, "c.wav").write_bytes(b"never copied")

    job = _run(JobManager(), project)

    assert job.status == "ok"
    assert job.message == "Freed 2 originals."
    assert job.result == {
        "released": 2,
        "kept": 0,
        "bytes_freed": len(ALPHA) + len(BRAVO),
        "codes": [],
        "stopped": False,
    }
    assert _here(project) == ["c.wav"]
    for secret in (KEY_ID, SECRET, "s3.example.test", "studio"):
        assert secret not in repr(job.snapshot())


def test_the_job_keeps_a_file_whose_copy_cannot_be_checked_and_says_how_many(
    project: Path, store: MemStore
) -> None:
    gone = next(key for key, (data, _meta) in store.objects.items() if data == BRAVO)
    del store.objects[gone]

    job = _run(JobManager(), project)

    assert job.status == "ok"
    assert job.result is not None
    assert (job.result["released"], job.result["kept"], job.result["codes"]) == (
        1,
        1,
        ["storage_release_remote_missing"],
    )
    assert job.message == "Freed 1 original. 1 was kept."
    assert _here(project) == ["b.wav"]


class HeldHead(MemStore):
    """Holds HEAD number ``at`` until ``release`` is set."""

    def __init__(self, inner: MemStore) -> None:
        super().__init__()
        self.objects = inner.objects
        self.started, self.release = threading.Event(), threading.Event()
        self.at, self.heads = 1, 0

    def head_object(self, object_key: str) -> Any:
        self.heads += 1
        if self.heads == self.at:
            self.started.set()
            assert self.release.wait(10)
        return super().head_object(object_key)


@pytest.fixture
def held(project: Path, store: MemStore, monkeypatch: pytest.MonkeyPatch) -> HeldHead:
    made = HeldHead(store)
    monkeypatch.setattr(storage_release, "ObjectStoreClient", lambda _config: made)
    return made


def test_stopping_the_job_during_the_last_check_keeps_that_file_and_counts_the_freed(
    project: Path, held: HeldHead
) -> None:
    held.at = 2
    jobs = JobManager()
    job = jobs.start_release(project)
    assert held.started.wait(10)

    jobs.cancel(job.id)
    held.release.set()
    jobs.wait(job, timeout=10)

    assert job.status == "cancelled"
    assert job.message == "Stopped freeing up space."
    assert job.result is not None
    assert (job.result["released"], job.result["bytes_freed"], job.result["stopped"]) == (
        1,
        len(ALPHA),
        True,
    )
    assert _here(project) == ["b.wav"]


def _hold_jobs(jobs: JobManager, monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    done = threading.Event()

    def hold(_job: Any, _reporter: Any) -> Any:
        assert done.wait(10)
        return "Done", None

    monkeypatch.setattr(jobs, "_execute_job", hold)
    return done


@pytest.fixture
def renderable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("podcast_mcp.services.media.check_video_export", lambda _ws, _request: None)
    monkeypatch.setattr("podcast_mcp.services.media.check_frame_all_shots", lambda _ws, **_: None)


def _start_video(jobs: JobManager, project: Path) -> Any:
    from podcast_mcp.services.media import VideoExportRequest

    return jobs.start_video_export(project, VideoExportRequest())


@pytest.mark.parametrize(
    ("start", "why"),
    [
        (lambda jobs, path: jobs.start_copy(path), "A copy to your bucket"),
        (_start_video, "A video export"),
        (lambda jobs, path: jobs.start_video_sync(path, {}), "A camera sync"),
        (lambda jobs, path: jobs.start_video_import(path, {}), "A camera import"),
        (lambda jobs, path: jobs.start_video_relink(path, {}), "A camera file check"),
        (
            lambda jobs, path: jobs.start_video_frame(path, aspect="9:16", camera_id=None),
            "An auto-frame of all shots",
        ),
    ],
    ids=["copy", "video", "camera-sync", "camera-import", "camera-check", "auto-frame"],
)
def test_freeing_and_the_jobs_that_read_originals_refuse_each_other(
    project: Path,
    renderable: None,
    monkeypatch: pytest.MonkeyPatch,
    start: Any,
    why: str,
) -> None:
    jobs = JobManager()
    done = _hold_jobs(jobs, monkeypatch)

    other = start(jobs, project)
    with pytest.raises(JobSlotBusyError) as refused:
        jobs.start_release(project)
    assert str(refused.value) == f"{why} is still running. Try again when it finishes."
    done.set()
    jobs.wait(other, timeout=10)

    done.clear()
    release = jobs.start_release(project)
    with pytest.raises(JobSlotBusyError) as refused:
        start(jobs, project)
    assert str(refused.value) == "Freeing up space is still running. Try again when it finishes."
    done.set()
    jobs.wait(release, timeout=10)
    jobs.wait(start(jobs, project), timeout=10)


def test_a_copy_of_another_episode_does_not_stop_freeing(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = _make(tmp_path / "other", {"a.wav": ALPHA})
    jobs = JobManager()
    done = _hold_jobs(jobs, monkeypatch)

    copy = jobs.start_copy(other)
    release = jobs.start_release(project)

    done.set()
    jobs.wait(copy, timeout=10)
    jobs.wait(release, timeout=10)


def test_a_local_project_is_refused_before_a_job_starts(tmp_path: Path) -> None:
    local = _make(tmp_path / "local", {"a.wav": ALPHA}, hybrid=False)

    with pytest.raises(CodedValueError) as refused:
        JobManager().start_release(local)

    assert refused.value.code == "storage_sync_local"


def test_the_route_frees_and_the_sheet_follows_its_job(project: Path, held: HeldHead) -> None:
    app = create_app(served_project=project)
    client = TestClient(app, client=("127.0.0.1", 1234))
    body = {"path": str(project)}

    started = client.post("/api/project/storage/free", json=body)
    assert started.status_code == 202, started.text
    assert held.started.wait(10)
    panel = client.get("/api/project/storage", params=body).json()
    assert panel["job"] == {
        "id": started.json()["job_id"],
        "kind": "storage_release",
        "verify_only": False,
        "automatic": False,
    }
    mode = client.post("/api/project/storage/mode", json={**body, "mode": "local"})
    assert mode.headers["x-sharecut-error-code"] == "storage_job_running"
    again = client.post("/api/project/storage/free", json=body)
    assert (again.status_code, again.headers["x-sharecut-error-code"]) == (409, "job_running")

    relayed = client.post(
        "/api/project/storage/free", json=body, headers={"X-Sharecut-Relayed": "1"}
    )
    assert relayed.status_code == 403

    held.release.set()
    jobs = app.state.jobs
    assert jobs.wait(jobs.get_job(started.json()["job_id"]), timeout=10).status == "ok"
    assert _here(project) == []


_HOLD_UNTIL_TOLD = """
import sys, filelock
with filelock.FileLock(sys.argv[1]):
    print("held", flush=True)
    sys.stdin.read()
"""


_HOLD = """
import sys, time, filelock
with filelock.FileLock(sys.argv[1]):
    print("held", flush=True)
    time.sleep(0.6)
"""


def test_a_brief_hold_on_the_render_lock_does_not_stop_freeing(
    project: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    """Studio's own playback proxies take the lock for a moment after each release."""
    lock = render_lock_path(load_project(project))
    lock.parent.mkdir(parents=True, exist_ok=True)
    with subprocess.Popen(
        [sys.executable, "-c", _HOLD, str(lock)], stdout=subprocess.PIPE, text=True
    ) as holder:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "held"
        result = _release(project, profiles, store)

    assert _statuses(result) == {"raw/a.wav": "released", "raw/b.wav": "released"}


@contextmanager
def _render_lock_elsewhere(project: Path) -> Iterator[Callable[[], None]]:
    """Another process holds the render lock until the yielded function is called."""
    lock = render_lock_path(load_project(project))
    lock.parent.mkdir(parents=True, exist_ok=True)
    with subprocess.Popen(
        [sys.executable, "-c", _HOLD_UNTIL_TOLD, str(lock)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as holder:
        assert holder.stdin is not None and holder.stdout is not None
        assert holder.stdout.readline().strip() == "held"
        stdin = holder.stdin
        try:
            yield stdin.close
        finally:
            stdin.close()


def test_freeing_waits_out_a_long_hold_on_the_render_lock_and_says_so(
    project: Path, profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage_release, "_RENDER_GRACE_SEC", 0.1)
    waited: list[ReleaseStep] = []

    with _render_lock_elsewhere(project) as free_the_lock:

        def on_step(step: ReleaseStep) -> None:
            if step.waiting:
                waited.append(step)
                free_the_lock()

        result = _release(project, profiles, store, on_step=on_step)

    assert _statuses(result) == {"raw/a.wav": "released", "raw/b.wav": "released"}
    assert [step.index for step in waited] == [1]


def test_a_stop_while_waiting_for_the_render_lock_deletes_nothing(
    project: Path, profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage_release, "_RENDER_GRACE_SEC", 0.1)
    stop = threading.Event()

    def on_step(step: ReleaseStep) -> None:
        if step.waiting:
            stop.set()

    with _render_lock_elsewhere(project):
        result = _release(project, profiles, store, on_step=on_step, cancel_check=stop.is_set)

    assert (result.items, result.stopped) == ([], True)
    assert _here(project) == ["a.wav", "b.wav"]


def test_a_copy_removed_while_waiting_for_the_render_lock_keeps_the_file(
    project: Path, profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage_release, "_RENDER_GRACE_SEC", 0.1)

    with _render_lock_elsewhere(project) as free_the_lock:

        def on_step(step: ReleaseStep) -> None:
            if step.waiting:
                store.objects.clear()
                free_the_lock()

        result = _release(project, profiles, store, on_step=on_step)

    assert set(_statuses(result).values()) == {"missing_remote"}
    assert _here(project) == ["a.wav", "b.wav"]


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_the_cli_says_once_that_it_is_waiting(
    as_json: bool, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage_release, "_RENDER_GRACE_SEC", 0.1)
    monkeypatch.setattr(storage_release, "_RENDER_WAIT_SEC", 0.2)
    args = ["storage", "release-local", str(project), "--apply", *(["--json"] * as_json)]

    with _render_lock_elsewhere(project):
        done = CliRunner().invoke(cli, args)

    assert done.stderr.count("Waiting for other work on this episode to finish") == 1
    if as_json:
        assert json.loads(done.stdout)["failed"] == 2


def test_the_job_shows_that_it_is_waiting(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(storage_release, "_RENDER_GRACE_SEC", 0.1)
    jobs = JobManager()

    with _render_lock_elsewhere(project) as free_the_lock:
        job = jobs.start_release(project)
        wait_for(lambda: (job.message or "").startswith("Waiting"))
        assert job.message == "Waiting for ShareCut to finish with this episode"
        free_the_lock()
        jobs.wait(job, timeout=10)

    assert job.status == "ok"
    assert _here(project) == []
