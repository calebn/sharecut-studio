"""An assistant's copy to the bucket and get-back wait for the host, then run as Studio jobs
(#3125)."""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.types import Implementation

from hold_support import held_items, host, journal
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import load_project, save_project
from podcast_mcp.models.actor import without_actor
from podcast_mcp.models.agent_policy import AgentReview
from podcast_mcp.models.storage import ProjectStorageMode
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.collaboration.guest_scope import guest_applied_row, hidden_from_guests
from podcast_mcp.services.document.pending_mapper import map_pending_edits_to_timeline
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.jobs import manager as jobs_manager
from podcast_mcp.services.jobs import restore_job, shared_job_manager, storage_jobs
from podcast_mcp.services.jobs.job import Job
from podcast_mcp.services.media import storage_restore, storage_sync
from podcast_mcp.services.media.storage_modes import set_mode
from podcast_mcp.services.media.storage_profiles import (
    ByoCredentials,
    ByoProfile,
    ByoProfileStore,
)
from podcast_mcp.services.media.storage_release import release_local
from podcast_mcp.services.media.storage_restore import restore_local
from podcast_mcp.services.media.storage_sync import ledger_path, sole_sync, sync_project
from podcast_mcp.util.size_text import size_text
from polling import wait_for
from test_storage_restore import ALPHA, BRAVO, KEY_ID, SECRET, MemStore, _make

CLAUDE = Implementation(name="claude-code", version="1")
pytestmark = [pytest.mark.asyncio, pytest.mark.agent_review_required]


class GatedStore(MemStore):
    def __init__(self) -> None:
        super().__init__()
        self.uploads = 0
        self.on_upload: Any = lambda: None

    def upload_file(self, local_path: Path, object_key: str, **kwargs: Any) -> None:
        self.uploads += 1
        self.on_upload()
        super().upload_file(local_path, object_key, **kwargs)


def _add_profile(name: str, bucket: str) -> None:
    ByoProfileStore().add(
        ByoProfile(name, "https://s3.example.test", "auto", bucket),
        ByoCredentials(KEY_ID, SECRET),
    )


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> GatedStore:
    _add_profile("studio", "media")
    made = GatedStore()
    for module in (storage_sync, storage_restore):
        monkeypatch.setattr(module, "ObjectStoreClient", lambda _config: made)
    return made


@pytest.fixture
def project(tmp_workspace: Path, store: GatedStore) -> Path:
    return _make(tmp_workspace, {"a.wav": ALPHA, "b.wav": BRAVO})


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> Iterator[jobs_manager.JobManager]:
    monkeypatch.setattr(jobs_manager, "_SHARED_JOBS", None)
    manager = shared_job_manager(reset=True, studio_host=True)
    yield manager
    for job in manager.slot_jobs():
        manager.cancel(job.id)
        manager.wait(job, timeout=60)


def _review(path: Path, review: AgentReview) -> None:
    loaded = load_project(path)
    loaded.meta.agent_review = review
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(loaded)


async def _raw(path: Path, tool: str, **arguments: Any) -> Any:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            return await client.call_tool(tool, {"project_path": str(path), **arguments})


async def _call(path: Path, tool: str, **arguments: Any) -> dict[str, Any]:
    reply = await _raw(path, tool, **arguments)
    assert not reply.is_error, reply.content[0].text
    return dict(json.loads(reply.content[0].text))


async def _hold(path: Path, tool: str) -> str:
    body = await _call(path, tool)
    assert body["status"] == "pending_host_approval", body
    assert "held_runs" in body["message"]
    return str(body["proposal_ids"][0])


def _pending(path: Path) -> list[str]:
    return [e.id for e in held_items(DocumentSyncService.open(path))]


def _approve(path: Path, *ids: str) -> dict[str, Any]:
    return host(DocumentSyncService.open(path), "ApproveEdits", ids=list(ids))


def _job(manager: jobs_manager.JobManager, item: str) -> Job:
    job = next(job for job in manager.slot_jobs() if job.item_id == item)
    return manager.wait(job, timeout=60)


def _run(path: Path, manager: jobs_manager.JobManager, item: str) -> Job:
    assert _approve(path, item)["held"][0]["code"] == "running"
    return _job(manager, item)


def _card(path: Path, item: str) -> Mapping[str, Any]:
    episode = load_project(path)
    rows = map_pending_edits_to_timeline(episode, episode.edit_decisions)
    return next(row for row in rows if row["id"] == item)


def _originals(path: Path) -> list[Path]:
    return sorted(load_project(path).raw_dir().glob("*.wav"))


def _sync_then_remove(path: Path) -> None:
    assert sync_project(str(path)).wire()["uploaded"] == 2
    for original in _originals(path):
        original.unlink()


async def test_a_held_copy_uploads_nothing_until_approved(
    project: Path, store: GatedStore, jobs: jobs_manager.JobManager
) -> None:
    item = await _hold(project, "storage_sync_tool")

    assert store.uploads == 0
    assert not ledger_path(load_project(project)).exists()
    card = _card(project, item)
    size = size_text(len(ALPHA) + len(BRAVO))
    assert card["label"] == f'Copy 2 originals ({size}) to "studio"'
    assert card["details"][0].startswith("Copies every original not in your bucket yet")

    job = _run(project, jobs, item)

    assert (job.kind, job.status, job.message) == ("storage_sync", "ok", "Copied 2 originals.")
    assert store.uploads == 2
    assert _pending(project) == []
    (run,) = (await _call(project, "pipeline_get_config_tool"))["held_runs"]
    assert (run["item_id"], run["kind"], run["status"]) == (item, "storage_sync", "ok")
    assert run["result"]["uploaded"] == 2


async def test_a_copy_check_and_an_off_copy_run_at_once(
    project: Path, store: GatedStore, jobs: jobs_manager.JobManager
) -> None:
    assert (await _call(project, "storage_sync_tool", verify_only=True))["verify_only"] is True
    assert store.uploads == 0
    assert _pending(project) == []

    _review(project, "off")
    assert (await _call(project, "storage_sync_tool"))["uploaded"] == 2
    assert _pending(project) == []


async def test_a_restore_with_nothing_to_fetch_answers_without_waiting(
    project: Path, jobs: jobs_manager.JobManager
) -> None:
    reply = await _call(project, "storage_restore_tool")

    assert (reply["verify_only"], reply["restored"]) == (True, 0)
    assert _pending(project) == []


async def test_a_held_restore_downloads_nothing_until_approved(
    project: Path, store: GatedStore, jobs: jobs_manager.JobManager
) -> None:
    _sync_then_remove(project)

    item = await _hold(project, "storage_restore_tool")

    assert store.downloads == []
    assert _originals(project) == []
    card = _card(project, item)
    size = size_text(len(ALPHA) + len(BRAVO))
    assert card["label"] == f'Fetch 2 originals ({size}) from "studio"'
    assert card["details"][-1] == "Never replaces a file on this computer."

    job = _run(project, jobs, item)

    assert (job.kind, job.status) == ("storage_restore", "ok")
    assert job.result == {"remaining": 0}
    assert [p.name for p in _originals(project)] == ["a.wav", "b.wav"]
    assert _pending(project) == []


async def test_an_approved_copy_takes_over_from_the_automatic_copy(
    project: Path, store: GatedStore, jobs: jobs_manager.JobManager
) -> None:
    item = await _hold(project, "storage_sync_tool")
    jobs.set_served_project(project)
    uploading = threading.Event()

    def stall() -> None:
        automatic = jobs.auto_copy.job
        if automatic is None or uploading.is_set():
            return
        uploading.set()
        wait_for(lambda: automatic.cancel_requested)

    store.on_upload = stall
    jobs.auto_copy.tick()
    assert uploading.wait(10)

    job = _run(project, jobs, item)

    assert (job.status, job.message) == ("ok", "Copied 2 originals.")
    assert _pending(project) == []


async def test_an_approval_crossing_a_storage_change_does_not_deadlock(
    project: Path, jobs: jobs_manager.JobManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Studio's storage routes hold the automatic copy off and then take the project lock; an
    approval holds the project lock first."""
    item = await _hold(project, "storage_sync_tool")
    held_off, approving = threading.Event(), threading.Event()
    yielding = jobs.auto_copy.yielding
    replies: list[dict[str, Any]] = []

    def change_storage() -> None:
        with yielding(project):
            held_off.set()
            assert approving.wait(10)
            set_mode(str(project), ProjectStorageMode.LOCAL, apply=True)

    def approval_yielding(*args: Any, **kwargs: Any) -> Any:
        approving.set()
        return yielding(*args, **kwargs)

    changing = threading.Thread(target=change_storage, daemon=True)
    approval = threading.Thread(target=lambda: replies.append(_approve(project, item)), daemon=True)
    changing.start()
    assert held_off.wait(10)
    monkeypatch.setattr(jobs.auto_copy, "yielding", approval_yielding)
    approval.start()
    approval.join(20)
    changing.join(20)

    assert not approval.is_alive() and not changing.is_alive()
    assert replies[0]["held"][0]["code"] == "job_slot_busy"
    assert _pending(project) == [item]


@pytest.mark.parametrize("tool", ["storage_sync_tool", "storage_restore_tool"])
@pytest.mark.parametrize("change", ["other_profile", "other_bucket", "local"])
async def test_a_changed_bucket_keeps_the_item(
    project: Path,
    store: GatedStore,
    jobs: jobs_manager.JobManager,
    tool: str,
    change: str,
) -> None:
    if tool == "storage_restore_tool":
        _sync_then_remove(project)
    uploads = store.uploads
    item = await _hold(project, tool)
    loaded = load_project(project)
    assert loaded.storage is not None
    if change == "other_profile":
        _add_profile("spare", "media")
        loaded.storage = loaded.storage.model_copy(update={"byo_profile": "spare"})
    elif change == "other_bucket":
        ByoProfileStore().remove("studio")
        _add_profile("studio", "elsewhere")
    else:
        loaded.storage = None
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(loaded)

    job = _run(project, jobs, item)

    assert (job.status, job.error_code) == ("error", "storage_target_changed")
    assert job.error is not None
    assert "Reject it and ask again" in job.error
    assert "studio" not in job.error
    assert _pending(project) == [item]
    assert (store.uploads, store.downloads) == (uploads, [])


@pytest.mark.skipif(sys.platform == "win32", reason="Windows ignores the mode bits")
@pytest.mark.parametrize("tool", ["storage_sync_tool", "storage_restore_tool"])
async def test_an_unprivate_key_file_keeps_the_item_and_says_it_could_not_run(
    project: Path, store: GatedStore, jobs: jobs_manager.JobManager, tool: str
) -> None:
    if tool == "storage_restore_tool":
        _sync_then_remove(project)
    uploads = store.uploads
    item = await _hold(project, tool)
    secrets = ByoProfileStore().secrets_path
    secrets.chmod(0o644)

    job = _run(project, jobs, item)

    assert (job.status, job.error_code) == ("error", "storage_secrets_not_private")
    failed = storage_jobs.COPY_FAILED if tool == "storage_sync_tool" else restore_job.FETCH_FAILED
    assert job.error == failed
    assert _pending(project) == [item]
    assert (store.uploads, store.downloads) == (uploads, [])


async def test_a_recording_room_in_use_keeps_the_copy_waiting(
    project: Path,
    store: GatedStore,
    jobs: jobs_manager.JobManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = await _hold(project, "storage_sync_tool")
    monkeypatch.setattr(storage_jobs, "room_in_use", lambda _project, **_kw: True)

    job = _run(project, jobs, item)

    assert (job.status, job.error_code) == ("error", "storage_recording_open")
    assert job.error == storage_jobs.RECORDING_OPEN
    assert _pending(project) == [item]
    assert store.uploads == 0


async def test_a_recording_that_stops_the_copy_is_not_reported_as_success(
    project: Path,
    store: GatedStore,
    jobs: jobs_manager.JobManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    room: list[bool] = []
    monkeypatch.setattr(storage_jobs, "room_in_use", lambda _project, **_kw: bool(room))
    monkeypatch.setattr(storage_jobs, "_ROOM_CHECK_SEC", 0.0)
    store.on_upload = lambda: room.append(True)
    item = await _hold(project, "storage_sync_tool")

    _run(project, jobs, item)

    (run,) = (await _call(project, "pipeline_get_config_tool"))["held_runs"]
    assert (run["status"], run["error_code"]) == ("stopped", "stopped_for_recording")
    assert _pending(project) == []


async def test_a_second_approval_joins_the_copy_in_its_own_slot(
    project: Path,
    store: GatedStore,
    jobs: jobs_manager.JobManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered, release = threading.Event(), threading.Event()
    settle = storage_jobs.settle_approval

    def paused(*args: Any) -> None:
        entered.set()
        assert release.wait(60)
        settle(*args)

    monkeypatch.setattr(storage_jobs, "settle_approval", paused)
    item = await _hold(project, "storage_sync_tool")
    _approve(project, item)
    assert entered.wait(60)

    again = _approve(project, item)["held"][0]
    release.set()

    assert again["code"] == "running"
    assert _job(jobs, item).status == "ok"
    assert store.uploads == 2


async def test_a_fetch_already_running_keeps_the_item(
    project: Path,
    store: GatedStore,
    jobs: jobs_manager.JobManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _sync_then_remove(project)
    item = await _hold(project, "storage_restore_tool")
    release = threading.Event()
    execute = jobs._execute_job

    def fake(job: Job, reporter: Any) -> Any:
        if job.held is None:
            assert release.wait(60)
            return "Originals are back on this computer", None
        return execute(job, reporter)

    monkeypatch.setattr(jobs, "_execute_job", fake)
    assert jobs.start_restore(project) is not None

    held = _approve(project, item)["held"][0]
    release.set()

    assert held["code"] == "job_slot_busy"
    assert _pending(project) == [item]


async def test_a_sync_held_elsewhere_keeps_the_copy_waiting(
    project: Path, store: GatedStore, jobs: jobs_manager.JobManager
) -> None:
    item = await _hold(project, "storage_sync_tool")
    locked, release = threading.Event(), threading.Event()

    def hold_lock() -> None:
        with sole_sync(load_project(project)):
            locked.set()
            release.wait(60)

    other = threading.Thread(target=hold_lock)
    other.start()
    try:
        assert locked.wait(10)
        job = _run(project, jobs, item)
    finally:
        release.set()
        other.join(60)

    assert (job.status, job.error_code) == ("error", "storage_sync_running")
    assert _pending(project) == [item]
    assert store.uploads == 0

    assert _run(project, jobs, item).status == "ok"
    assert store.uploads == 2


async def test_a_lost_ledger_still_holds_a_restore_of_a_copy_brought_back_before(
    project: Path, store: GatedStore, jobs: jobs_manager.JobManager
) -> None:
    assert sync_project(str(project)).wire()["uploaded"] == 2
    freed = release_local(str(project), apply=True, client_factory=lambda _config: store)
    assert freed.wire()["released"] == 2
    assert restore_local(str(project)).wire()["restored"] == 2
    ledger_path(load_project(project)).unlink()
    for original in _originals(project):
        original.unlink()

    item = await _hold(project, "storage_restore_tool")
    job = _run(project, jobs, item)

    assert job.status == "ok"
    assert [p.name for p in _originals(project)] == ["a.wav", "b.wav"]


async def test_asking_again_after_the_counts_move_is_the_same_item(
    project: Path, store: GatedStore, jobs: jobs_manager.JobManager
) -> None:
    item = await _hold(project, "storage_sync_tool")
    jobs.set_served_project(project)
    jobs.auto_copy.tick()
    automatic = jobs.auto_copy.job
    assert automatic is not None
    assert jobs.wait(automatic, timeout=60).status == "ok"
    assert store.uploads == 2

    assert await _hold(project, "storage_sync_tool") == item
    assert _pending(project) == [item]


async def test_without_studio_the_item_stays(
    project: Path, store: GatedStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs_manager, "_SHARED_JOBS", None)
    item = await _hold(project, "storage_sync_tool")

    held = _approve(project, item)["held"][0]

    assert held["code"] == "approval_needs_studio"
    assert "podcast storage sync" in held["reason"]
    assert _pending(project) == [item]
    assert store.uploads == 0


async def test_no_guest_reads_the_profile_and_no_one_else_submits_it(
    project: Path, jobs: jobs_manager.JobManager
) -> None:
    item = await _hold(project, "storage_sync_tool")
    svc = DocumentSyncService.open(project)
    (decision,) = held_items(svc)

    assert hidden_from_guests(decision.model_dump(mode="json"))
    assert journal(svc)
    row = guest_applied_row(
        {"params": {"command_type": "TransferOriginals"}, "reason": "Copy to studio"}
    )
    assert (row["params"], "studio" in row["reason"]) == ({}, False)
    refused = await _raw(
        project,
        "submit_document_command_tool",
        command_type="TransferOriginals",
        payload=decision.command_proposal.payload,
    )
    assert refused.is_error
    assert "only the storage tools" in refused.content[0].text
    assert _pending(project) == [item]
