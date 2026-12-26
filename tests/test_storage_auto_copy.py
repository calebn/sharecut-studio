"""Studio copies new originals to the project's bucket by itself, and never gets in the way."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.polling import wait_for
from tests.test_record_video_landing_worker import World, landed_world
from tests.test_record_video_landing_worker import world as world
from tests.test_storage_jobs import SlowStore
from tests.test_storage_restore import ALPHA, BRAVO, _make, profiles

from podcast_mcp.gui.routes import handoff
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.models.storage import ProjectStorage, ProjectStorageMode, StorageTarget
from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.services.app.recent_projects import record_recent
from podcast_mcp.services.jobs import JobManager, storage_jobs
from podcast_mcp.services.jobs.job import Job
from podcast_mcp.services.media import (
    storage_modes,
    storage_release,
    storage_restore,
    storage_summary,
    storage_sync,
)
from podcast_mcp.services.media.storage_profiles import (
    ByoCredentials,
    ByoProfile,
    ByoProfileStore,
)
from podcast_mcp.services.media.storage_summary import read_status

__all__ = ["profiles"]

CHARLIE = b"charlie" * 1500


@pytest.fixture
def store() -> SlowStore:
    return SlowStore()


@pytest.fixture(autouse=True)
def host(profiles: ByoProfileStore, store: SlowStore, monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (storage_sync, storage_restore, storage_release, storage_modes, storage_summary):
        monkeypatch.setattr(module, "ByoProfileStore", lambda: profiles)
    for module in (storage_sync, storage_restore, storage_release):
        monkeypatch.setattr(module, "ObjectStoreClient", lambda _config: store)


@pytest.fixture
def room(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Non-empty while the recording room is in use."""
    used: list[str] = []
    monkeypatch.setattr(storage_jobs, "room_in_use", lambda _project, **_kw: bool(used))
    monkeypatch.setattr(storage_jobs, "_ROOM_CHECK_SEC", 0.0)
    return used


@pytest.fixture
def project(tmp_workspace: Path) -> Path:
    return _make(tmp_workspace, {"a.wav": ALPHA, "b.wav": BRAVO})


def _add(project: Path, name: str, data: bytes) -> None:
    made = load_project(project)
    (made.raw_dir() / f"{name}.wav").write_bytes(data)
    made.sources.append(SourceRecording(id=name, path=f"raw/{name}.wav"))
    save_project(made)


def _served(project: Path) -> JobManager:
    jobs = JobManager()
    jobs.set_served_project(project)
    return jobs


def _tick(jobs: JobManager) -> Job | None:
    """One look, then the automatic copy it left running or finished, waited out."""
    jobs.auto_copy.tick()
    job = jobs.auto_copy.job
    return None if job is None else jobs.wait(job, timeout=10)


def _copied(project: Path, profiles: ByoProfileStore) -> int:
    return read_status(str(project), profiles=profiles).files["copied"]["count"]


def test_opening_a_project_with_waiting_files_copies_them_once(
    project: Path, profiles: ByoProfileStore
) -> None:
    jobs = _served(project)

    job = _tick(jobs)

    assert job is not None and job.status == "ok"
    assert job.snapshot()["automatic"] is True
    assert _copied(project, profiles) == 2
    jobs.auto_copy.tick()
    assert jobs.auto_copy.job is None


def test_a_manual_copy_is_not_marked_automatic(project: Path) -> None:
    jobs = JobManager()

    job = jobs.wait(jobs.start_copy(project), timeout=10)

    assert "automatic" not in job.snapshot()


def _switch(project: Path, mode: str, bucket: str = "studio") -> None:
    """Change where originals are kept outside Studio, as the CLI and MCP do."""
    storage_modes.set_mode(
        str(project),
        storage_modes.parse_mode(mode),
        target=storage_modes.StorageTarget.BYO if mode == "hybrid" else None,
        byo_profile=bucket if mode == "hybrid" else None,
        apply=True,
    )


def test_a_local_project_is_copied_once_it_is_switched_to_the_bucket(
    tmp_workspace: Path, profiles: ByoProfileStore
) -> None:
    project = _make(tmp_workspace, {"a.wav": ALPHA}, hybrid=False)
    jobs = _served(project)
    assert _tick(jobs) is None

    _switch(project, "hybrid")

    assert _tick(jobs) is not None
    assert _copied(project, profiles) == 1


def test_switching_to_another_bucket_copies_what_waits_there(
    project: Path, profiles: ByoProfileStore, store: SlowStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    profiles.add(
        ByoProfile("spare", "https://s3.example.test", "auto", "other"),
        ByoCredentials("id", "secret"),
    )

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise ConnectionError("down")

    jobs = _served(project)
    with monkeypatch.context() as broken:
        broken.setattr(store, "upload_file", refuse)
        assert _tick(jobs) is not None

    _switch(project, "hybrid", "spare")

    assert _tick(jobs) is not None
    assert _copied(project, profiles) == 2


def _studio(project: Path) -> tuple[TestClient, JobManager]:
    """Studio without its background look, so a copy seen here was started by the request."""
    client = TestClient(create_app(served_project=project), client=("127.0.0.1", 5000))
    return client, client.app.state.jobs  # type: ignore[attr-defined]


def test_choosing_the_bucket_in_the_sheet_starts_the_copy_at_once(
    tmp_workspace: Path, profiles: ByoProfileStore
) -> None:
    project = _make(tmp_workspace, {"a.wav": ALPHA}, hybrid=False)
    client, jobs = _studio(project)
    jobs.auto_copy.tick()
    body = {"path": str(project), "mode": "hybrid", "byo_profile": "studio"}

    assert client.post("/api/project/storage/mode", json=body).status_code == 200

    job = jobs.auto_copy.job
    assert job is not None and jobs.wait(job, timeout=10).status == "ok"
    assert job.snapshot()["automatic"] is True
    assert _copied(project, profiles) == 1


def test_choosing_the_bucket_waits_for_the_recording_room_to_close(
    tmp_workspace: Path, profiles: ByoProfileStore, room: list[str]
) -> None:
    project = _make(tmp_workspace, {"a.wav": ALPHA}, hybrid=False)
    client, jobs = _studio(project)
    jobs.auto_copy.tick()
    room.append("sess")
    body = {"path": str(project), "mode": "hybrid", "byo_profile": "studio"}

    assert client.post("/api/project/storage/mode", json=body).status_code == 200
    assert jobs.auto_copy.job is None

    room.clear()
    assert _tick(jobs) is not None
    assert _copied(project, profiles) == 1


def test_connecting_the_missing_bucket_starts_the_copy_at_once(
    project: Path, profiles: ByoProfileStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.gui.routes import storage as routes

    def connect(profile: ByoProfile, credentials: ByoCredentials, *, replace: bool) -> None:
        profiles.add(profile, credentials, replace=replace)

    monkeypatch.setattr(routes, "connect_profile", connect)
    made = load_project(project)
    assert made.storage is not None
    made.storage = made.storage.model_copy(update={"byo_profile": "spare"})
    save_project(made)
    client, jobs = _studio(project)
    jobs.auto_copy.tick()
    assert jobs.auto_copy.job is None
    bucket = {
        "name": "spare",
        "endpoint_url": "https://s3.example.test",
        "region": "auto",
        "bucket": "other",
        "access_key_id": "id",
        "secret_access_key": "secret",
    }

    assert client.post("/api/storage/buckets", json=bucket).status_code == 200

    job = jobs.auto_copy.job
    assert job is not None and jobs.wait(job, timeout=10).status == "ok"
    assert _copied(project, profiles) == 2


def test_connecting_another_bucket_does_not_undo_stop(
    project: Path, profiles: ByoProfileStore, store: SlowStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.gui.routes import storage as routes

    monkeypatch.setattr(routes, "connect_profile", lambda *_a, **_kw: None)
    client, jobs = _studio(project)
    store.hold.set()
    jobs.auto_copy.tick()
    job = jobs.auto_copy.job
    assert job is not None and store.started.wait(10)
    jobs.cancel(job.id)
    jobs.wait(job, timeout=10)
    store.hold.clear()
    bucket = {
        "name": "spare",
        "endpoint_url": "https://s3.example.test",
        "region": "auto",
        "bucket": "other",
        "access_key_id": "id",
        "secret_access_key": "secret",
    }

    assert client.post("/api/storage/buckets", json=bucket).status_code == 200

    jobs.auto_copy.tick()
    assert jobs.auto_copy.job is None
    assert _copied(project, profiles) == 0


def test_a_file_added_during_a_copy_is_copied_by_one_more_run(
    project: Path, profiles: ByoProfileStore, store: SlowStore
) -> None:
    jobs = _served(project)
    store.hold.set()
    jobs.auto_copy.tick()
    first = jobs.auto_copy.job
    assert first is not None and store.started.wait(10)

    _add(project, "c", CHARLIE)
    jobs.auto_copy.tick()
    _add(project, "d", CHARLIE + b"d")
    jobs.auto_copy.tick()
    assert jobs.auto_copy.job is first
    store.hold.clear()
    jobs.wait(first, timeout=10)

    second = _tick(jobs)

    assert second is not None and second.id != first.id and second.status == "ok"
    assert _copied(project, profiles) == 4
    jobs.auto_copy.tick()
    assert jobs.auto_copy.job is None


def test_nothing_starts_while_a_recording_room_is_open_and_it_starts_after(
    project: Path, profiles: ByoProfileStore, room: list[str]
) -> None:
    room.append("sess")
    jobs = _served(project)
    assert _tick(jobs) is None

    room.clear()

    assert _tick(jobs) is not None
    assert _copied(project, profiles) == 2


def test_a_room_that_opens_stops_the_copy_which_resumes_after_it_closes(
    project: Path, profiles: ByoProfileStore, store: SlowStore, room: list[str]
) -> None:
    jobs = _served(project)
    store.on_chunk = lambda: room.append("sess") if len(store.objects) == 1 else None

    stopped = _tick(jobs)

    assert stopped is not None and stopped.result == {"stopped_for_recording": True}
    store.on_chunk = lambda: None
    assert _tick(jobs) is None
    room.clear()
    assert _tick(jobs) is not None
    assert _copied(project, profiles) == 2


def test_a_copy_that_fails_is_not_tried_again_until_something_new(
    project: Path, store: SlowStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise ConnectionError("down")

    monkeypatch.setattr(store, "upload_file", refuse)
    jobs = _served(project)

    failed = _tick(jobs)

    assert failed is not None and failed.result is not None and failed.result["failed"] == 2
    assert _tick(jobs) is None
    _add(project, "c", CHARLIE)
    assert _tick(jobs) is not None


def test_stop_pressed_by_a_person_is_not_undone(
    project: Path, profiles: ByoProfileStore, store: SlowStore
) -> None:
    jobs = _served(project)
    store.hold.set()
    jobs.auto_copy.tick()
    job = jobs.auto_copy.job
    assert job is not None and store.started.wait(10)

    jobs.cancel(job.id)
    jobs.wait(job, timeout=10)
    store.hold.clear()

    assert _tick(jobs) is None
    assert _copied(project, profiles) == 0


def _copying(jobs: JobManager, store: SlowStore) -> Job:
    """An automatic copy held mid-upload."""
    store.hold.set()
    jobs.auto_copy.tick()
    job = jobs.auto_copy.job
    assert job is not None and store.started.wait(10)
    return job


def _stop(jobs: JobManager, store: SlowStore, job: Job) -> None:
    jobs.cancel(job.id)
    jobs.wait(job, timeout=10)
    store.hold.clear()


@pytest.mark.parametrize("looked", [True, False], ids=["seen", "not_yet_seen"])
def test_stop_also_stops_the_extra_run_for_a_file_added_before_it(
    project: Path, profiles: ByoProfileStore, store: SlowStore, looked: bool
) -> None:
    jobs = _served(project)
    job = _copying(jobs, store)
    _add(project, "c", CHARLIE)
    if looked:
        jobs.auto_copy.tick()

    _stop(jobs, store, job)

    assert _tick(jobs) is None
    assert _copied(project, profiles) == 0


def test_a_file_added_after_stop_starts_a_copy_again(
    project: Path, profiles: ByoProfileStore, store: SlowStore
) -> None:
    jobs = _served(project)
    _stop(jobs, store, _copying(jobs, store))

    _add(project, "c", CHARLIE)

    assert _tick(jobs) is not None
    assert _copied(project, profiles) == 3


def test_stop_on_a_copy_the_room_already_stopped_is_not_undone(
    project: Path, store: SlowStore, room: list[str]
) -> None:
    jobs = _served(project)
    store.on_chunk = lambda: room.append("sess")
    jobs.auto_copy.tick()
    job = jobs.auto_copy.job
    assert job is not None and jobs.wait(job, timeout=10).status == "ok"

    jobs.cancel(job.id)
    room.clear()

    assert _tick(jobs) is None


def test_stop_is_kept_when_no_tick_has_settled_the_room_stopped_copy(
    project: Path, store: SlowStore, room: list[str]
) -> None:
    jobs = _served(project)
    store.on_chunk = lambda: room.append("sess")
    jobs.auto_copy.tick()
    automatic = jobs.auto_copy.job
    assert automatic is not None and jobs.wait(automatic, timeout=10).status == "ok"
    room.clear()
    store.on_chunk = lambda: None
    store.hold.set()

    _stop(jobs, store, jobs.start_copy(project))

    assert _tick(jobs) is None


def test_stop_is_kept_when_no_tick_has_looked_at_the_project_yet(
    project: Path, store: SlowStore
) -> None:
    jobs = _served(project)
    store.hold.set()

    _stop(jobs, store, jobs.start_copy(project))

    assert _tick(jobs) is None


@pytest.mark.parametrize(
    "action",
    [lambda j, p: j.start_release(p), lambda j, p: j.start_copy(p, verify_only=True)],
    ids=["free_up_space", "check_copies"],
)
def test_an_action_taken_while_a_stopped_copy_winds_down_does_not_restart_it(
    project: Path, store: SlowStore, action: Callable[[JobManager, Path], Job]
) -> None:
    storage_sync.sync_project(str(project))
    _add(project, "c", CHARLIE)
    _add(project, "d", CHARLIE + b"d")
    jobs = _served(project)
    gate = threading.Event()
    store.on_chunk = lambda: gate.wait(10)
    jobs.auto_copy.tick()
    job = jobs.auto_copy.job
    assert job is not None and store.started.wait(10)

    jobs.cancel(job.id)
    opener = threading.Timer(0.2, gate.set)
    opener.start()
    taken = action(jobs, project)
    jobs.wait(taken, timeout=10)
    opener.join()

    assert job.status == "cancelled"
    jobs.auto_copy.tick()
    assert jobs.auto_copy.job is None


def test_stop_on_copy_now_also_stops_the_copy_it_took_over_from(
    project: Path, store: SlowStore
) -> None:
    jobs = _served(project)
    automatic = _copying(jobs, store)
    manual = jobs.start_copy(project)
    assert automatic.status == "cancelled"

    _stop(jobs, store, manual)

    assert _tick(jobs) is None


def test_stop_on_a_check_leaves_the_copy_it_took_over_from_due(
    project: Path, profiles: ByoProfileStore, store: SlowStore
) -> None:
    jobs = _served(project)
    _copying(jobs, store)
    check = jobs.start_copy(project, verify_only=True)

    _stop(jobs, store, check)

    assert _tick(jobs) is not None
    assert _copied(project, profiles) == 2


def test_stop_on_free_up_space_leaves_the_copy_it_took_over_from_due(
    project: Path, profiles: ByoProfileStore, store: SlowStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage_sync.sync_project(str(project))
    _add(project, "c", CHARLIE)
    jobs = _served(project)
    _copying(jobs, store)
    gate = threading.Event()
    held = storage_jobs.release_local

    def slow_release(*args: Any, **kwargs: Any) -> Any:
        gate.wait(10)
        return held(*args, **kwargs)

    monkeypatch.setattr(storage_jobs, "release_local", slow_release)
    release = jobs.start_release(project)

    jobs.cancel(release.id)
    gate.set()
    jobs.wait(release, timeout=10)
    store.hold.clear()

    assert _tick(jobs) is not None
    assert _copied(project, profiles) == 3


def test_stop_on_get_originals_back_leaves_the_automatic_copy_due(
    project: Path, profiles: ByoProfileStore, store: SlowStore
) -> None:
    jobs = _served(project)
    job = _copying(jobs, store)
    _add(project, "c", CHARLIE)
    jobs.auto_copy.tick()
    restore = jobs.start_restore(project, everything=True)
    assert restore is not None

    jobs.cancel(restore)
    store.hold.clear()
    jobs.wait(job, timeout=10)

    assert _tick(jobs) is not None
    assert _copied(project, profiles) == 3


def test_an_automatic_copy_does_not_hide_a_setup_run_that_is_waiting(
    project: Path, store: SlowStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, jobs = _studio(project)
    monkeypatch.setattr(client.app.state.setup_runs, "waiting", lambda _path: True)  # type: ignore[attr-defined]
    store.hold.set()
    jobs.auto_copy.tick()
    job = jobs.auto_copy.job
    assert job is not None and store.started.wait(10)

    status = client.get("/api/pipeline/status").json()

    store.hold.clear()
    jobs.wait(job, timeout=10)
    assert status["waiting_for_setup"] is True


def test_an_automatic_copy_is_not_work_the_person_is_waiting_on(
    project: Path, store: SlowStore
) -> None:
    client, jobs = _studio(project)
    record_recent(project)
    agent = jobs.adopt_agent_job(tool_id="t", label="Agent edit", claim="c")
    jobs.complete_agent_job(agent, status="error", error="boom")

    def card() -> dict[str, object]:
        [only] = client.get("/api/projects/recent").json()["projects"]
        return {"stage": only["stage"], "chip": only["chip"]}

    idle = card()
    store.hold.set()
    jobs.auto_copy.tick()
    copy = jobs.auto_copy.job
    assert copy is not None and store.started.wait(10)

    during = card()
    status = client.get("/api/pipeline/status").json()
    notice = handoff._busy_notice(client.app, str(project))

    store.hold.clear()
    jobs.wait(copy, timeout=10)
    after = client.get("/api/pipeline/status").json()
    assert during == idle
    assert (status["running"], status["running_count"]) == (False, 0)
    assert status["job"]["id"] == agent.id
    assert copy.id in [job["id"] for job in status["jobs"]]
    assert notice is None
    assert after["job"]["id"] == agent.id


def test_the_status_lists_the_newest_copy_first(project: Path) -> None:
    jobs = _served(project)
    first = _tick(jobs)
    _add(project, "c", CHARLIE)
    second = _tick(jobs)
    third = jobs.wait(jobs.start_copy(project), timeout=10)
    assert first is not None and second is not None

    listed = jobs.status(str(project))["jobs"]

    assert [job["id"] for job in listed] == [third.id, second.id, first.id]


def test_free_up_space_stops_the_automatic_copy_and_the_copy_resumes(
    project: Path, profiles: ByoProfileStore, store: SlowStore
) -> None:
    storage_sync.sync_project(str(project))
    _add(project, "c", CHARLIE)
    jobs = _served(project)
    store.hold.set()
    jobs.auto_copy.tick()
    copy = jobs.auto_copy.job
    assert copy is not None and store.started.wait(10)

    release = jobs.start_release(project)

    assert copy.status == "cancelled"
    jobs.auto_copy.tick()
    assert jobs.auto_copy.job is None or jobs.auto_copy.job is copy
    jobs.wait(release, timeout=10)
    assert release.status == "ok" and release.result is not None
    assert release.result["released"] == 2
    store.hold.clear()
    assert _tick(jobs) is not None
    assert read_status(str(project), profiles=profiles).files["copied"]["count"] == 1


def test_an_automatic_copy_waits_for_a_release(
    project: Path, profiles: ByoProfileStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage_sync.sync_project(str(project))
    jobs = JobManager()
    held = storage_jobs.release_local
    gate: list[bool] = []

    def slow_release(*args: object, **kwargs: object) -> object:
        wait_for(lambda: gate, timeout=10)
        return held(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(storage_jobs, "release_local", slow_release)
    release = jobs.start_release(project)
    _add(project, "c", CHARLIE)
    jobs.set_served_project(project)

    assert _tick(jobs) is None
    gate.append(True)
    jobs.wait(release, timeout=10)

    assert _tick(jobs) is not None
    assert _copied(project, profiles) == 1


def test_copy_now_takes_over_from_an_automatic_copy(project: Path, store: SlowStore) -> None:
    jobs = _served(project)
    store.hold.set()
    jobs.auto_copy.tick()
    automatic = jobs.auto_copy.job
    assert automatic is not None and store.started.wait(10)

    manual = jobs.start_copy(project)

    assert automatic.status == "cancelled" and manual.id != automatic.id
    store.hold.clear()
    assert jobs.wait(manual, timeout=10).status == "ok"


def test_copy_now_for_another_episode_takes_over_from_an_automatic_copy(
    project: Path, store: SlowStore, tmp_path: Path
) -> None:
    other = _make(tmp_path / "other", {"a.wav": ALPHA})
    jobs = _served(project)
    store.hold.set()
    jobs.auto_copy.tick()
    automatic = jobs.auto_copy.job
    assert automatic is not None and store.started.wait(10)

    manual = jobs.start_copy(other)

    assert automatic.status == "cancelled"
    store.hold.clear()
    assert jobs.wait(manual, timeout=10).status == "ok"


def test_the_sheet_can_switch_mode_and_move_the_episode_during_an_automatic_copy(
    project: Path, store: SlowStore
) -> None:
    client = TestClient(create_app(served_project=project))
    jobs: JobManager = client.app.state.jobs  # type: ignore[attr-defined]
    store.hold.set()
    jobs.auto_copy.tick()
    automatic = jobs.auto_copy.job
    assert automatic is not None and store.started.wait(10)
    query = {"path": str(project)}

    panel = client.get("/api/project/storage", params=query).json()
    assert panel["job"]["automatic"] is True and panel["other_copy"] is None

    switched = client.post("/api/project/storage/mode", json={**query, "mode": "local"})

    assert switched.status_code == 200, switched.text
    assert automatic.status == "cancelled"
    store.hold.clear()


def test_moving_the_episode_is_not_refused_for_an_automatic_copy(
    project: Path, store: SlowStore, tmp_path: Path
) -> None:
    client = TestClient(create_app(served_project=project), client=("127.0.0.1", 5000))
    jobs: JobManager = client.app.state.jobs  # type: ignore[attr-defined]
    store.hold.set()
    jobs.auto_copy.tick()
    automatic = jobs.auto_copy.job
    assert automatic is not None and store.started.wait(10)
    dest = tmp_path / "moved"
    dest.mkdir()

    moved = client.post("/api/project/move", json={"path": str(project), "dest_parent": str(dest)})

    assert moved.status_code == 200, moved.text
    assert automatic.status == "cancelled"
    store.hold.clear()


def test_camera_video_that_lands_after_the_take_is_copied(
    world: World, store: SlowStore, room: list[str]
) -> None:
    landed_world(world)
    made = load_project(world.path)
    made.storage = ProjectStorage(
        mode=ProjectStorageMode.HYBRID, target=StorageTarget.BYO, byo_profile="studio"
    )
    save_project(made, world.path)
    jobs = _served(world.path)
    audio = _tick(jobs)
    assert audio is not None and audio.status == "ok"
    video = world.mp4(2.0)
    assert video not in [data for data, _meta in store.objects.values()]

    world.row(0, 0, video)
    world.drain(world.worker())

    job = _tick(jobs)
    assert job is not None and job is not audio and job.status == "ok"
    assert video in [data for data, _meta in store.objects.values()]


def test_studio_looks_for_new_originals_while_it_runs(
    project: Path, profiles: ByoProfileStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.jobs import auto_copy

    monkeypatch.setattr(auto_copy, "TICK_SEC", 0.02)

    with TestClient(create_app(served_project=project)):
        assert wait_for(lambda: _copied(project, profiles) == 2)
