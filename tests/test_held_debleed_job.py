from __future__ import annotations

import shutil
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from hold_support import agent_command, head_seq, held_items, host, host_reply, journal
from podcast_mcp.engines import debleed_plan
from podcast_mcp.models.actor import AgentSlug, HostAgent
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.debleed_prepare import prepare_debleed
from podcast_mcp.services.document_sync import DocumentSyncService, held_runs, render_locks
from podcast_mcp.services.jobs import held_run_job, shared_job_manager
from podcast_mcp.services.jobs import manager as jobs_manager
from podcast_mcp.services.jobs.job import Job
from podcast_mcp.util.project_state import render_lock
from test_debleed_pipeline import _build_v2_pipeline_project, _make_lab_bleed_workspace
from test_debleed_plan import _reconcile, _stems


@pytest.fixture(scope="module")
def lab(tmp_path_factory: pytest.TempPathFactory) -> Path:
    project_file = _make_lab_bleed_workspace(tmp_path_factory.mktemp("job_lab"))
    ws = ProjectWorkspace.open(project_file)
    _stems(ws)
    prepare_debleed(ws, "DebleedTracks", {"force": False})
    return project_file


@pytest.fixture(scope="module")
def v2(tmp_path_factory: pytest.TempPathFactory) -> Path:
    project_file, *_ = _build_v2_pipeline_project(tmp_path_factory.mktemp("job_v2") / "ep")
    ws = ProjectWorkspace.open(project_file)
    _reconcile(ws)
    prepare_debleed(ws, "DebleedTracks", {"force": False})
    return project_file


def _open(template: Path, tmp_path: Path) -> DocumentSyncService:
    target = tmp_path / "cell"
    shutil.copytree(template.parent, target)
    return DocumentSyncService.open(target / template.name)


@pytest.fixture
def svc(lab: Path, tmp_path: Path) -> DocumentSyncService:
    return _open(lab, tmp_path)


@pytest.fixture
def reconciled(v2: Path, tmp_path: Path) -> DocumentSyncService:
    return _open(v2, tmp_path)


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> Iterator[jobs_manager.JobManager]:
    monkeypatch.setattr(jobs_manager, "_SHARED_JOBS", None)
    manager = shared_job_manager(reset=True)
    yield manager
    job = manager.get_job()
    if job is not None:
        manager.cancel(job.id)
        manager.wait(job, timeout=60)


class Prepare:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.forced: list[bool] = []
        self.entered = threading.Event()
        self.gate = threading.Event()
        self.after: Callable[[], None] = lambda: None
        real = held_run_job.prepare_debleed

        def gated(ws: Any, command_type: Any, payload: Any, **kwargs: Any) -> Any:
            self.forced.append(bool(payload.get("force")))
            out = real(ws, command_type, payload, **kwargs)
            self.entered.set()
            assert self.gate.wait(60)
            self.after()
            return out

        monkeypatch.setattr(held_run_job, "prepare_debleed", gated)


@pytest.fixture
def prepare(monkeypatch: pytest.MonkeyPatch) -> Iterator[Prepare]:
    monkeypatch.setattr(
        held_runs, "prepare_debleed", lambda *a, **k: pytest.fail("prepared on the click")
    )
    spy = Prepare(monkeypatch)
    yield spy
    spy.gate.set()


def _quick_dsp(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    ran: list[str] = []

    def quick(_project: Any, live: Any, *_rest: Any) -> tuple[str, dict[str, None]]:
        ran.append("dsp")
        return "fake", {t.id: None for t, _ in live}

    monkeypatch.setattr(debleed_plan, "run_debleed_dsp", quick)
    return ran


def _hold(svc: DocumentSyncService, command_type: str = "DebleedTracks", **payload: Any) -> str:
    command = agent_command(
        svc, command_type, f"held-{command_type}", **(payload or {"force": False})
    )
    svc.submit(command, actor=HostAgent(AgentSlug("claude-code"), "agent"))
    svc.ws.reload()
    return held_items(svc)[-1].id


def _click(svc: DocumentSyncService, ids: list[str], command_id: str = "click") -> dict[str, Any]:
    reply = host_reply(svc, "ApproveEdits", ids=ids, command_id=command_id)
    return dict(reply["command"]["payload"]["result"])


def _finish(manager: jobs_manager.JobManager, prepare: Prepare | None = None) -> Job:
    if prepare is not None:
        prepare.gate.set()
    job = manager.get_job()
    assert job is not None
    return manager.wait(job, timeout=90)


def _steps(svc: DocumentSyncService) -> int:
    svc.ws.reload()
    return len(svc.ws.project.history.entries)


def _pending(svc: DocumentSyncService) -> list[str]:
    svc.ws.reload()
    return [e.id for e in held_items(svc)]


def _debled(svc: DocumentSyncService) -> bool:
    svc.ws.reload()
    return any(t.debleed is not None for t in svc.ws.project.tracks)


def _save(svc: DocumentSyncService, change: Callable[[Any], None]) -> None:
    ws = ProjectWorkspace.open(svc.ws.path)
    with ws.transaction():
        change(ws.project)
        with write_grant(WriteGrantKind.DISPATCHER):
            ws.save()


def _flip_bleed_flag(svc: DocumentSyncService, index: int = 0) -> None:
    def flip(project: Any) -> None:
        word = project.transcript_for_source("guest", None).words[index]
        word.suppressed = not word.suppressed

    _save(svc, flip)


def _retime_word(svc: DocumentSyncService) -> None:
    def retime(project: Any) -> None:
        word = project.transcript_for_source("guest", None).words[0]
        word.retime(word.start + 0.01, word.end + 0.01, by_person=True)

    _save(svc, retime)


def test_the_click_returns_at_once_and_the_job_lands_one_credited_step(
    svc: DocumentSyncService, jobs: jobs_manager.JobManager, prepare: Prepare
) -> None:
    item = _hold(svc)
    steps, seq = _steps(svc), head_seq(svc)

    result = _click(svc, [item])

    assert [h["code"] for h in result["held"]] == ["running"]
    assert result["approved_ids"] == []
    assert prepare.entered.wait(30)
    assert (_steps(svc), _pending(svc)) == (steps, [item])
    live = jobs.get_job()
    assert live is not None
    assert (live.kind, live.snapshot()["item_id"]) == ("debleed", item)

    job = _finish(jobs, prepare)

    assert (job.status, job.error) == ("ok", None)
    assert (_steps(svc), _pending(svc), _debled(svc)) == (steps + 1, [], True)
    assert svc.ws.project.history.entries[-1].author == "agent:claude-code"
    rows = journal(svc, seq)
    (row,) = [r for r in rows if r["type"] == "DebleedTracks"]
    assert row["causation_id"] == "click"
    assert not [r for r in rows if r["type"] == "SystemMutation"]
    with write_grant(WriteGrantKind.DISPATCHER):
        svc.ws.undo()
    assert not _debled(svc)


def test_the_job_owns_the_debleed_progress_task() -> None:
    assert Job(id="j", kind="debleed").owns_task("debleed")


def test_a_second_click_joins_the_running_job(
    svc: DocumentSyncService, jobs: jobs_manager.JobManager, prepare: Prepare
) -> None:
    item = _hold(svc)
    _click(svc, [item])
    first = jobs.get_job()

    again = _click(svc, [item], "click-2")

    assert [h["code"] for h in again["held"]] == ["running"]
    assert jobs.get_job() is first


def test_a_busy_slot_leaves_the_item_to_approve_again(
    svc: DocumentSyncService, jobs: jobs_manager.JobManager, prepare: Prepare
) -> None:
    item = _hold(svc)
    jobs._job = Job(id="exp", kind="export", status="running", project_path=str(svc.ws.path))

    result = _click(svc, [item])

    assert [h["code"] for h in result["held"]] == ["job_slot_busy"]
    assert _pending(svc) == [item]
    jobs._job = None


@pytest.mark.parametrize(
    ("end", "status"),
    [("stop", "cancelled"), ("reject", "cancelled"), ("raise", "error")],
)
def test_a_run_that_does_not_finish_leaves_no_step(
    svc: DocumentSyncService,
    jobs: jobs_manager.JobManager,
    prepare: Prepare,
    end: str,
    status: str,
) -> None:
    item = _hold(svc)
    steps = _steps(svc)
    _click(svc, [item])
    assert prepare.entered.wait(30)
    if end == "stop":
        jobs.cancel(jobs.get_job().id)
    elif end == "reject":
        host(svc, "RejectEdits", ids=[item])
        steps = _steps(svc)
    else:

        def boom() -> None:
            raise OSError("disk gone")

        prepare.after = boom

    job = _finish(jobs, prepare)

    assert job.status == status
    assert (_steps(svc), _debled(svc)) == (steps, False)
    assert _pending(svc) == ([] if end == "reject" else [item])


def test_a_bleed_flag_rewrite_during_the_prepare_is_prepared_once_more(
    reconciled: DocumentSyncService,
    jobs: jobs_manager.JobManager,
    prepare: Prepare,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran = _quick_dsp(monkeypatch)
    item = _hold(reconciled, force=True)
    flips = [lambda: _flip_bleed_flag(reconciled)]
    prepare.after = lambda: flips.pop()() if flips else None
    _click(reconciled, [item])

    job = _finish(jobs, prepare)

    assert (job.status, job.error_code) == ("ok", None)
    assert prepare.forced == [True, False]
    assert len(ran) == 2
    assert _pending(reconciled) == []


def test_a_force_run_that_lands_the_first_time_runs_the_dsp_once(
    reconciled: DocumentSyncService,
    jobs: jobs_manager.JobManager,
    prepare: Prepare,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran = _quick_dsp(monkeypatch)
    item = _hold(reconciled, force=True)
    _click(reconciled, [item])

    assert _finish(jobs, prepare).status == "ok"

    assert (prepare.forced, len(ran)) == ([True], 1)


def test_a_second_stale_run_leaves_the_item_pending_and_keeps_the_rest_of_the_click(
    reconciled: DocumentSyncService,
    jobs: jobs_manager.JobManager,
    prepare: Prepare,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _quick_dsp(monkeypatch)
    item = _hold(reconciled)
    other = _hold(reconciled, "SetExpectedSpeakerCount", count=2)
    words = iter(range(2))
    prepare.after = lambda: _flip_bleed_flag(reconciled, next(words))

    result = _click(reconciled, [item, other])

    assert result["approved_ids"] == [other]
    job = _finish(jobs, prepare)
    assert (job.status, job.error_code) == ("error", "debleed_stale")
    assert len(prepare.forced) == 2
    assert _pending(reconciled) == [item]


def test_a_word_edit_during_the_prepare_is_not_prepared_again(
    reconciled: DocumentSyncService,
    jobs: jobs_manager.JobManager,
    prepare: Prepare,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _quick_dsp(monkeypatch)
    item = _hold(reconciled)
    steps = _steps(reconciled)
    prepare.after = lambda: _retime_word(reconciled)
    _click(reconciled, [item])

    job = _finish(jobs, prepare)

    assert (job.status, job.error_code) == ("error", "debleed_stale")
    assert len(prepare.forced) == 1
    assert (_steps(reconciled), _pending(reconciled)) == (steps, [item])


def test_a_render_in_progress_delays_the_commit_not_the_click(
    svc: DocumentSyncService,
    jobs: jobs_manager.JobManager,
    prepare: Prepare,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = _hold(svc)
    waiting = threading.Event()
    real = render_locks.render_lock

    def noted(*args: Any, **kwargs: Any) -> Any:
        waiting.set()
        return real(*args, **kwargs)

    monkeypatch.setattr(render_locks, "render_lock", noted)
    prepare.gate.set()
    taken, release = threading.Event(), threading.Event()

    def render() -> None:
        with render_lock(svc.ws.project):
            taken.set()
            release.wait(30)

    with ThreadPoolExecutor(max_workers=2) as pool:
        pool.submit(render)
        assert taken.wait(5)
        try:
            result = pool.submit(_click, svc, [item]).result(timeout=20)
            assert [h["code"] for h in result["held"]] == ["running"]
            assert waiting.wait(30)
            assert not _debled(svc)
        finally:
            release.set()

    job = _finish(jobs)
    assert (job.status, job.error) == ("ok", None)
    assert _debled(svc)


def test_one_click_applies_the_other_items_and_runs_one_debleed_at_a_time(
    svc: DocumentSyncService, jobs: jobs_manager.JobManager, prepare: Prepare
) -> None:
    run = _hold(svc)
    switch = _hold(svc, "SetTrackDebleed", track_id="guest", enabled=False)
    other = _hold(svc, "SetExpectedSpeakerCount", count=2)

    result = _click(svc, [run, switch, other])

    assert result["approved_ids"] == [other]
    assert {h["id"]: h["code"] for h in result["held"]} == {
        run: "running",
        switch: "job_slot_busy",
    }
    assert _finish(jobs, prepare).status == "ok"
    assert _pending(svc) == [switch]


def test_a_manager_no_studio_app_made_approves_in_the_request(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs_manager, "_SHARED_JOBS", None)
    manager = shared_job_manager()
    item = _hold(svc)

    result = _click(svc, [item])

    assert result["approved_ids"] == [item]
    assert manager.get_job() is None


def test_a_run_with_nothing_to_work_on_fails_with_the_reason(
    svc: DocumentSyncService, jobs: jobs_manager.JobManager, prepare: Prepare
) -> None:
    item = _hold(svc)

    def bypass_both(project: Any) -> None:
        for track in project.tracks:
            track.debleed_disabled = True

    _save(svc, bypass_both)
    _click(svc, [item])

    job = _finish(jobs, prepare)

    assert (job.status, job.error_code) == ("error", "replay_not_applied")
    assert _pending(svc) == [item]


@pytest.mark.parametrize("reads_before_failing", [0, 1])
@pytest.mark.parametrize("failure", [PermissionError("denied"), FileNotFoundError("gone")])
def test_a_word_list_that_cannot_be_read_mid_approve_is_a_coded_item_failure(
    svc: DocumentSyncService,
    monkeypatch: pytest.MonkeyPatch,
    failure: OSError,
    reads_before_failing: int,
) -> None:
    glossary = svc.ws.project.workspace_path() / "show_glossary.yaml"
    glossary.write_text("entries: []\n", encoding="utf-8")
    other = _hold(svc, "SetExpectedSpeakerCount", count=2)
    item = _hold(svc)
    real = Path.read_bytes
    reads: list[Path] = []

    def read_bytes(path: Path) -> bytes:
        if path.name == glossary.name:
            reads.append(path)
            if len(reads) > reads_before_failing:
                raise failure
        return real(path)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)

    result = host(svc, "ApproveEdits", ids=[other, item])

    if isinstance(failure, FileNotFoundError) and reads_before_failing == 0:
        assert (result["approved_ids"], result["held"]) == ([other, item], [])
    else:
        code = (
            "pending_edit_changed"
            if isinstance(failure, FileNotFoundError)
            else "approval_files_unreadable"
        )
        assert result["approved_ids"] == [other]
        assert [(h["id"], h["code"]) for h in result["held"]] == [(item, code)]
        assert _pending(svc) == [item]
