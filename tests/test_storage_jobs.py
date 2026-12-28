"""The copy job: its own slot beside the others, stop mid-file, and a room that opens."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from tests.test_storage_restore import ALPHA, BRAVO, KEY_ID, SECRET, MemStore, _make, profiles

from podcast_mcp.config.runtime import ObjectStoreConfig
from podcast_mcp.models import load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.jobs import JobManager, JobSlotBusyError, restore_job, storage_jobs
from podcast_mcp.services.jobs.job import Job
from podcast_mcp.services.media import restore_on_demand, storage_restore, storage_sync
from podcast_mcp.services.media.storage_profiles import ByoProfileStore
from podcast_mcp.services.media.storage_summary import read_status
from podcast_mcp.services.media.storage_sync import SyncStep, sync_project
from podcast_mcp.services.record import RecordSessionService
from podcast_mcp.services.record.commands import RecordCommand
from podcast_mcp.services.record.service import claim_connection, record_hub_key
from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.object_store import ObjectStoreClient
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.progress import task as task_module

__all__ = ["profiles"]


class SlowStore(MemStore):
    """Sends a file in chunks and can hold at the first one until ``release`` is set.

    Like boto3, it reports each chunk from another thread than the caller's.
    """

    def __init__(self) -> None:
        super().__init__()
        self.hold = threading.Event()
        self.tick = threading.Event()
        self.started = threading.Event()
        self.on_chunk: Callable[[], None] = lambda: None

    def upload_file(
        self,
        local_path: Path,
        object_key: str,
        *,
        content_type: str = "",
        metadata: Mapping[str, str] | None = None,
        on_bytes: Callable[[int], None] | None = None,
    ) -> None:
        data = local_path.read_bytes()
        with ThreadPoolExecutor(max_workers=1) as transfer:

            def sent(amount: int) -> None:
                if on_bytes is not None:
                    transfer.submit(on_bytes, amount).result()

            for start in range(0, len(data), 1000):
                sent(len(data[start : start + 1000]))
                self.started.set()
                self.on_chunk()
                if self.hold.is_set():
                    self.tick.wait(0.01)
            while self.hold.is_set():
                sent(0)
                self.tick.wait(0.01)
        self.objects[object_key] = (data, dict(metadata or {}))


@pytest.fixture
def slow(profiles: ByoProfileStore, monkeypatch: pytest.MonkeyPatch) -> SlowStore:
    store = SlowStore()
    monkeypatch.setattr(storage_sync, "ByoProfileStore", lambda: profiles)
    monkeypatch.setattr(storage_sync, "ObjectStoreClient", lambda _config: store)
    return store


@pytest.fixture
def project(tmp_workspace: Path) -> Path:
    return _make(tmp_workspace, {"a.wav": ALPHA, "b.wav": BRAVO})


def _files(project: Path, profiles: ByoProfileStore) -> Any:
    return read_status(str(project), profiles=profiles).files


def test_a_copy_reports_byte_steps_and_stops_mid_file_then_finishes_on_a_rerun(
    project: Path, profiles: ByoProfileStore, slow: SlowStore
) -> None:
    steps: list[SyncStep] = []
    stop = threading.Event()
    slow.on_chunk = lambda: stop.set() if len(slow.objects) == 1 else None

    with pytest.raises(CancelledProgress):
        sync_project(str(project), cancel_check=stop.is_set, on_step=steps.append)

    assert len(slow.objects) == 1
    assert _files(project, profiles)["copied"]["count"] == 1
    assert _files(project, profiles)["here"]["count"] == 1
    assert steps[-1].index == 2 and steps[-1].total_bytes == len(ALPHA) + len(BRAVO)

    slow.on_chunk = lambda: None
    result = sync_project(str(project)).wire()

    assert (result["uploaded"], result["already_stored"], result["failed"]) == (1, 1, 0)
    assert _files(project, profiles)["copied"]["count"] == 2


def test_a_copy_runs_beside_a_render_and_cancelling_one_leaves_the_other(
    project: Path, slow: SlowStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    render_done = threading.Event()
    execute = jobs._execute_job

    def fake_execute(job: Any, reporter: Any) -> Any:
        if job.kind != "render_preview":
            return execute(job, reporter)
        while not render_done.wait(0.01):
            if job.cancel_requested:
                raise CancelledProgress("cancelled")
        return "Render preview complete", None

    monkeypatch.setattr(jobs, "_execute_job", fake_execute)
    slow.hold.set()
    render = jobs.start_render_preview(project)
    copy = jobs.start_copy(project)
    assert slow.started.wait(10)

    status = jobs.status(str(project))
    assert status["running_count"] == 2
    assert status["job"] is not None and status["job"]["id"] == render.id
    with pytest.raises(JobSlotBusyError):
        jobs.start_copy(project)

    jobs.cancel(copy.id)
    jobs.wait(copy, timeout=10)
    assert (copy.status, render.status) == ("cancelled", "running")
    assert copy.message == "Stopped copying. Finished copies are kept."

    slow.hold.clear()
    again = jobs.start_copy(project)
    jobs.cancel()
    jobs.wait(render, timeout=10)
    assert render.status == "cancelled"
    jobs.wait(again, timeout=10)
    assert again.status == "ok"


@pytest.mark.parametrize(
    "start",
    [
        lambda jobs, path: jobs.start_video_collect(path),
        lambda jobs, path: jobs.start_video_sync(path, {}),
        lambda jobs, path: jobs.start_video_import(path, {}),
        lambda jobs, path: jobs.start_video_relink(path, {}),
        lambda jobs, path: jobs.start_video_frame(path, aspect="9:16", camera_id=None),
    ],
    ids=["collect", "sync", "import", "relink", "frame"],
)
def test_a_copy_runs_beside_every_video_job_and_the_status_names_the_video_job(
    project: Path,
    slow: SlowStore,
    monkeypatch: pytest.MonkeyPatch,
    start: Callable[[JobManager, Path], Any],
) -> None:
    monkeypatch.setattr("podcast_mcp.services.media.check_frame_all_shots", lambda _ws, **_: None)
    jobs = JobManager()
    video_done = threading.Event()
    execute = jobs._execute_job

    def fake_execute(job: Any, reporter: Any) -> Any:
        if job.kind == "storage_sync":
            return execute(job, reporter)
        assert video_done.wait(10)
        return "Done", None

    monkeypatch.setattr(jobs, "_execute_job", fake_execute)
    slow.hold.set()
    video = start(jobs, project)
    copy = jobs.start_copy(project)
    assert slow.started.wait(10)

    status = jobs.status(str(project))
    assert status["running_count"] == 2
    assert status["job"] is not None and status["job"]["id"] == video.id
    with pytest.raises(JobSlotBusyError, match="camera sync"):
        jobs.start_video_sync(project, {})

    jobs.cancel(copy.id)
    jobs.wait(copy, timeout=10)
    assert (copy.status, video.status) == ("cancelled", "running")
    video_done.set()
    jobs.wait(video, timeout=10)


def test_a_finished_copy_says_how_it_ended_with_counts_only(project: Path, slow: SlowStore) -> None:
    jobs = JobManager()

    job = jobs.wait(jobs.start_copy(project), timeout=10)

    assert (job.status, job.message) == ("ok", "Copied 2 originals.")
    assert job.result == {
        "total": 2,
        "stored": 2,
        "uploaded": 2,
        "failed": 0,
        "codes": [],
        "verify_only": False,
    }
    check = jobs.wait(jobs.start_copy(project, verify_only=True), timeout=10)
    assert check.message == "Checked 2 originals."


def test_a_copy_that_fails_keeps_no_bucket_endpoint_profile_or_key_in_its_snapshot(
    project: Path, slow: SlowStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(_config: Any) -> Any:
        raise ValueError(f"Invalid endpoint https://s3.example.test {SECRET}")

    monkeypatch.setattr(storage_sync, "ObjectStoreClient", explode)
    jobs = JobManager()

    job = jobs.wait(jobs.start_copy(project), timeout=10)

    assert (job.status, job.error_code) == ("error", "storage_sync_failed")
    seen = repr(job.snapshot()) + repr(jobs.recent_snapshots()) + str(job.error_detail)
    for private in (SECRET, KEY_ID, "s3.example.test", "studio", "media"):
        assert private not in seen.replace(str(project), "")


def test_a_recording_room_refuses_a_copy_and_stops_a_running_one(
    project: Path, slow: SlowStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    room: list[str] = []
    monkeypatch.setattr(storage_jobs, "room_in_use", lambda _project, **_kw: bool(room))
    monkeypatch.setattr(storage_jobs, "_ROOM_CHECK_SEC", 0.0)
    jobs = JobManager()
    slow.on_chunk = lambda: room.append("sess") if len(slow.objects) == 1 else None

    job = jobs.wait(jobs.start_copy(project), timeout=10)

    assert (job.status, job.message) == (
        "ok",
        "Stopped copying because the recording room is in use.",
    )
    assert job.result == {"stopped_for_recording": True}
    assert len(slow.objects) == 1
    with pytest.raises(CodedValueError) as refused:
        jobs.start_copy(project)
    assert refused.value.code == "storage_recording_open"


def _guest_in_room(project_path: Path, participant_id: str = "p_guest") -> None:
    project_ = load_project(project_path)
    claim_connection(participant_id, "conn-1", hub_key=record_hub_key(project_))


def test_an_idle_record_link_does_not_block_a_copy(project: Path, slow: SlowStore) -> None:
    ShareService(ProjectWorkspace.open(project)).create_record_room()
    # The host's own Studio tab joins the room as soon as a link exists.
    claim_connection(HOST_PARTICIPANT_ID, "host-1", hub_key=record_hub_key(load_project(project)))
    jobs = JobManager()

    job = jobs.wait(jobs.start_copy(project), timeout=10)

    assert (job.status, job.message) == ("ok", "Copied 2 originals.")


def test_a_guest_in_the_room_blocks_a_copy(project: Path, slow: SlowStore) -> None:
    ShareService(ProjectWorkspace.open(project)).create_record_room()
    _guest_in_room(project)

    with pytest.raises(CodedValueError) as refused:
        JobManager().start_copy(project)

    assert refused.value.code == "storage_recording_open"


def test_a_running_take_blocks_a_copy(project: Path, slow: SlowStore) -> None:
    made = ShareService(ProjectWorkspace.open(project)).create_record_room()
    service = RecordSessionService(load_project(project), session_id=made["session_id"])
    service.join(
        role="host",
        display_name="Host",
        client_id="c",
        connection_id="host-1",
        capabilities=["join", "monitor"],
    )
    for command in ("Consent", "Start"):
        service.submit(
            RecordCommand.parse(
                command_type=command,
                payload={"accepted": True} if command == "Consent" else {},
                client_id="c",
                role="host",
                participant_id=HOST_PARTICIPANT_ID,
                client_seq=None,
            )
        )
    assert service.snapshot()["state"] == "recording"

    with pytest.raises(CodedValueError) as refused:
        JobManager().start_copy(project)

    assert refused.value.code == "storage_recording_open"


def test_a_check_says_it_was_a_check(project: Path, slow: SlowStore) -> None:
    jobs = JobManager()
    jobs.wait(jobs.start_copy(project), timeout=10)

    check = jobs.wait(jobs.start_copy(project, verify_only=True), timeout=10)

    assert check.result is not None and check.result["verify_only"] is True


# Past boto3's multipart threshold, so parts go out on its transfer threads.
LARGE = bytes(range(256)) * (36 * 1024)


class WatchedClient(ObjectStoreClient):
    """The real client, noting the job's byte count after each chunk boto3 reports."""

    def __init__(self, config: ObjectStoreConfig, watch: Callable[[], None]) -> None:
        super().__init__(config)
        self._watch = watch

    def upload_file(self, local_path: Path, object_key: str, **kwargs: Any) -> None:
        sent = kwargs.pop("on_bytes")

        def on_bytes(amount: int) -> None:
            sent(amount)
            self._watch()

        super().upload_file(local_path, object_key, on_bytes=on_bytes, **kwargs)


@pytest.mark.parametrize("stop", [False, True], ids=["finishes", "stopped"])
def test_a_multipart_copy_and_get_back_move_the_job_within_one_file(
    tmp_workspace: Path,
    profiles: ByoProfileStore,
    monkeypatch: pytest.MonkeyPatch,
    stop: bool,
) -> None:
    moto = pytest.importorskip("moto")
    boto3 = pytest.importorskip("boto3")
    monkeypatch.setattr(task_module, "PROGRESS_UPDATE_MIN_INTERVAL_SEC", 0.0)
    config = ObjectStoreConfig(
        "https://s3.us-east-1.amazonaws.com", "us-east-1", "media", "id", "secret"
    )
    project = _make(tmp_workspace, {"a.wav": LARGE})
    jobs = JobManager()
    running: list[Job] = []
    seen: list[int] = []
    begun = threading.Event()
    threads: set[str] = set()

    def watch() -> None:
        begun.wait(10)
        threads.add(threading.current_thread().name)
        seen.append(running[0].current or 0)
        if stop:
            jobs.cancel(running[0].id)

    for module in (storage_sync, storage_restore):
        monkeypatch.setattr(module, "ObjectStoreClient", lambda _c: WatchedClient(config, watch))
    for module in (storage_sync, storage_restore, restore_on_demand, restore_job):
        monkeypatch.setattr(module, "ByoProfileStore", lambda: profiles)
    with moto.mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="media")
        running.append(jobs.start_copy(project))
        begun.set()
        job = jobs.wait(running[0], timeout=60)

        assert threads and "MainThread" not in threads
        assert any(0 < current < len(LARGE) for current in seen), seen[-5:]
        if stop:
            assert job.status == "cancelled"
            assert s3.list_objects_v2(Bucket="media").get("KeyCount") == 0
            return
        assert (job.status, job.current) == ("ok", len(LARGE))

        (load_project(project).workspace_path() / "raw" / "a.wav").unlink()
        received: list[int] = []
        report = restore_on_demand._report

        def spy(task: Any, step: Any) -> None:
            report(task, step)
            received.append(jobs.status(str(project))["jobs"][0]["current"] or 0)

        monkeypatch.setattr(restore_on_demand, "_report", spy)
        fetch_id = jobs.start_restore(project, everything=True)
        assert fetch_id is not None
        fetch = jobs.get_job(fetch_id)
        assert fetch is not None
        assert jobs.wait(fetch, timeout=60).status == "ok"
        assert any(0 < current < len(LARGE) for current in received), received[-5:]


def test_a_copy_job_moves_within_a_file_when_another_thread_reports(
    project: Path, slow: SlowStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(task_module, "PROGRESS_UPDATE_MIN_INTERVAL_SEC", 0.0)
    jobs = JobManager()
    seen: list[int] = []
    slow.on_chunk = lambda: seen.append(jobs.status(str(project))["jobs"][0]["current"] or 0)

    jobs.wait(jobs.start_copy(project), timeout=10)

    assert any(0 < current < len(ALPHA) for current in seen), seen


def test_a_check_stopped_by_the_room_says_it_stopped_checking(
    project: Path, slow: SlowStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = JobManager()
    jobs.wait(jobs.start_copy(project), timeout=10)
    reads = iter([False])
    monkeypatch.setattr(storage_jobs, "room_in_use", lambda _project, **_kw: next(reads, True))

    check = jobs.wait(jobs.start_copy(project, verify_only=True), timeout=10)

    assert (check.status, check.message) == (
        "ok",
        "Stopped checking because the recording room is in use.",
    )


def test_a_cancelled_check_says_it_stopped_checking(project: Path, slow: SlowStore) -> None:
    jobs = JobManager()
    jobs.wait(jobs.start_copy(project), timeout=10)
    held, release = threading.Event(), threading.Event()
    head = slow.head_object

    def held_head(object_key: str) -> Any:
        held.set()
        assert release.wait(10)
        return head(object_key)

    slow.head_object = held_head  # type: ignore[method-assign]
    check = jobs.start_copy(project, verify_only=True)
    assert held.wait(10)
    jobs.cancel(check.id)
    release.set()
    jobs.wait(check, timeout=10)

    assert (check.status, check.message) == ("cancelled", "Stopped checking.")
