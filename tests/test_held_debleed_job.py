from __future__ import annotations

import shutil
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from hold_support import agent_command, head_seq, held_items, host, host_reply, journal
from podcast_mcp.edits import audio_quality
from podcast_mcp.engines import debleed_plan, room_tone_pool
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.actor import AgentSlug, HostAgent
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import AnalysisService
from podcast_mcp.services.document.debleed_prepare import prepare_debleed
from podcast_mcp.services.document_sync import DocumentSyncService, held_runs, render_locks
from podcast_mcp.services.jobs import held_run_job, shared_job_manager
from podcast_mcp.services.jobs import manager as jobs_manager
from podcast_mcp.services.jobs.job import Job
from podcast_mcp.util import project_state
from podcast_mcp.util.file_locks import shared_file_lock
from podcast_mcp.util.project_state import render_lock, render_lock_path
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
    manager = shared_job_manager(reset=True, studio_host=True)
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


def _set_bleed_flag(svc: DocumentSyncService, *, suppressed: bool, by_person: bool) -> None:
    def flag(project: Any) -> None:
        word = project.transcript_for_source("guest", None).words[0]
        word.suppressed, word.audibility_locked = suppressed, by_person

    _save(svc, flag)


def _restore_word(svc: DocumentSyncService) -> None:
    _set_bleed_flag(svc, suppressed=False, by_person=True)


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

    assert (job.status, job.message) == ("ok", "Removed bleed")
    assert (_steps(svc), _pending(svc), _debled(svc)) == (steps + 1, [], True)
    assert svc.ws.project.history.entries[-1].author == "agent:claude-code"
    assert job.result is not None
    assert job.result["history_head_id"] == svc.ws.project.history.head_id()
    changed = sum(t.debleed is not None for t in svc.ws.project.tracks)
    assert job.result["debleed_tracks"] == changed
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


@pytest.mark.parametrize("edit", [_retime_word, _restore_word])
def test_a_word_edit_during_the_prepare_is_not_prepared_again(
    reconciled: DocumentSyncService,
    jobs: jobs_manager.JobManager,
    prepare: Prepare,
    monkeypatch: pytest.MonkeyPatch,
    edit: Callable[[DocumentSyncService], None],
) -> None:
    _quick_dsp(monkeypatch)
    _set_bleed_flag(reconciled, suppressed=True, by_person=False)
    item = _hold(reconciled)
    steps = _steps(reconciled)
    edits = [edit]
    prepare.after = lambda: edits.pop()(reconciled) if edits else None
    _click(reconciled, [item])

    job = _finish(jobs, prepare)

    assert (job.status, job.error_code) == ("error", "debleed_stale")
    assert len(prepare.forced) == 1
    assert (_steps(reconciled), _pending(reconciled)) == (steps, [item])


class Render:
    def __init__(self, svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch) -> None:
        self.job_waits = threading.Event()
        self.free = threading.Event()
        self._project = svc.ws.project
        taken = threading.Event()
        real = project_state.acquire_file_lock

        def noted(lock: Any, *args: Any, **kwargs: Any) -> Any:
            if lock is shared_file_lock(
                render_lock_path(self._project)
            ) and threading.current_thread().name.startswith("pipeline-job-"):
                self.job_waits.set()
            return real(lock, *args, **kwargs)

        def hold() -> None:
            with render_lock(self._project):
                taken.set()
                self.free.wait(60)

        monkeypatch.setattr(project_state, "acquire_file_lock", noted)
        self.thread = threading.Thread(target=hold)
        self.thread.start()
        assert taken.wait(5)


@pytest.fixture
def render(svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch) -> Iterator[Render]:
    busy = Render(svc, monkeypatch)
    yield busy
    busy.free.set()
    busy.thread.join(10)


def test_a_render_in_progress_delays_the_commit_not_the_click(
    svc: DocumentSyncService, jobs: jobs_manager.JobManager, prepare: Prepare, render: Render
) -> None:
    item = _hold(svc)
    prepare.gate.set()

    result = _click(svc, [item])

    assert [h["code"] for h in result["held"]] == ["running"]
    assert render.job_waits.wait(30)
    assert not _debled(svc)
    render.free.set()
    job = _finish(jobs)
    assert (job.status, job.error) == ("ok", None)
    assert _debled(svc)


def test_stop_while_another_render_delays_the_commit_leaves_the_item_pending(
    svc: DocumentSyncService, jobs: jobs_manager.JobManager, prepare: Prepare, render: Render
) -> None:
    item = _hold(svc)
    steps = _steps(svc)
    prepare.gate.set()
    _click(svc, [item])
    assert render.job_waits.wait(30)

    live = jobs.get_job()
    assert live is not None
    jobs.cancel(live.id)

    assert jobs.wait(live, timeout=10).status == "cancelled"
    render.free.set()
    assert (_steps(svc), _pending(svc), _debled(svc)) == (steps, [item], False)


def test_a_render_that_outlasts_the_wait_fails_the_job_as_project_busy(
    svc: DocumentSyncService,
    jobs: jobs_manager.JobManager,
    prepare: Prepare,
    render: Render,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for module in (held_run_job, render_locks):
        monkeypatch.setattr(module, "REQUEST_RENDER_LOCK_TIMEOUT_SEC", 0.5)
    item = _hold(svc)
    prepare.gate.set()
    _click(svc, [item])

    job = _finish(jobs)

    assert (job.status, job.error_code) == ("error", "project_busy")
    assert _pending(svc) == [item]


def test_stop_once_the_commit_has_the_locks_does_not_apply_it(
    svc: DocumentSyncService,
    jobs: jobs_manager.JobManager,
    prepare: Prepare,
    render: Render,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = _hold(svc)
    steps = _steps(svc)
    prepare.gate.set()
    real = project_state.acquire_file_lock

    def stop_on_acquire(lock: Any, *args: Any, **kwargs: Any) -> Any:
        out = real(lock, *args, **kwargs)
        live = jobs.get_job()
        if live is not None and render.free.is_set() and render.job_waits.is_set():
            jobs.cancel(live.id)
        return out

    monkeypatch.setattr(project_state, "acquire_file_lock", stop_on_acquire)
    _click(svc, [item])
    assert render.job_waits.wait(30)
    render.free.set()

    assert _finish(jobs).status == "cancelled"
    assert (_steps(svc), _pending(svc)) == (steps, [item])


def test_stop_during_the_commit_reports_the_step_that_landed(
    svc: DocumentSyncService,
    jobs: jobs_manager.JobManager,
    prepare: Prepare,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = _hold(svc)
    real = AnalysisService.apply_debleed_tracks

    def stopped(self: AnalysisService, **kwargs: Any) -> Any:
        live = jobs.get_job()
        assert live is not None
        jobs.cancel(live.id)
        return real(self, **kwargs)

    monkeypatch.setattr(AnalysisService, "apply_debleed_tracks", stopped)
    _click(svc, [item])

    job = _finish(jobs, prepare)

    assert (_debled(svc), _pending(svc)) == (True, [])
    assert (job.status, job.message) == ("ok", "Removed bleed")


def test_approving_after_stop_says_it_is_stopping_and_works_once_it_has(
    svc: DocumentSyncService, jobs: jobs_manager.JobManager, prepare: Prepare
) -> None:
    item = _hold(svc)
    _click(svc, [item])
    assert prepare.entered.wait(30)
    stopped = jobs.get_job()
    assert stopped is not None
    jobs.cancel(stopped.id)

    (held,) = _click(svc, [item], "click-2")["held"]

    assert held["code"] == "job_slot_busy"
    assert "stopping" in held["reason"]
    assert _finish(jobs, prepare).status == "cancelled"
    (held,) = _click(svc, [item], "click-3")["held"]
    assert held["code"] == "running"
    assert _finish(jobs).status == "ok"
    assert _pending(svc) == []


def test_only_an_approval_that_cuts_waits_for_room_tone(
    svc: DocumentSyncService,
    jobs: jobs_manager.JobManager,
    prepare: Prepare,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits: list[str] = []

    def wait(*_args: Any, **_kwargs: Any) -> list[str]:
        waits.append(threading.current_thread().name)
        return []

    monkeypatch.setattr(room_tone_pool, "await_room_tone_pools", wait)
    item = _hold(svc)
    _click(svc, [item])
    assert _finish(jobs, prepare).status == "ok"
    assert waits == []

    other = _hold(svc, "SetExpectedSpeakerCount", count=2)
    _click(svc, [_hold(svc), other], "click-2")
    assert len(waits) == 1


@pytest.mark.parametrize("asked", [True, False])
def test_a_host_switch_during_the_run_wins_over_the_approved_one(
    svc: DocumentSyncService, jobs: jobs_manager.JobManager, prepare: Prepare, asked: bool
) -> None:
    host(svc, "SetTrackDebleed", track_id="guest", enabled=asked)
    item = _hold(svc, "SetTrackDebleed", track_id="guest", enabled=asked)
    _click(svc, [item])
    assert prepare.entered.wait(30)
    if asked:
        host(svc, "SetTrackDebleed", track_id="guest", enabled=False)
    else:
        _save(svc, lambda p: setattr(p.track_by_id("guest"), "debleed_disabled", False))

    job = _finish(jobs, prepare)

    assert (job.status, job.error_code) == ("error", "pending_edit_changed")
    assert _pending(svc) == [item]
    assert svc.ws.project.track_by_id("guest").debleed_disabled is asked


def test_a_disable_is_named_as_turning_bleed_removal_off(
    svc: DocumentSyncService, jobs: jobs_manager.JobManager, prepare: Prepare
) -> None:
    item = _hold(svc, "SetTrackDebleed", track_id="guest", enabled=False)

    reply = host_reply(svc, "ApproveEdits", ids=[item], command_id="click")
    assert [h["code"] for h in reply["review_result"]["held"]] == ["running"]
    result = reply["command"]["payload"]["result"]

    assert result["held"][0]["reason"] == "Turning off bleed removal in the background"
    job = _finish(jobs, prepare)
    assert (job.label, job.message) == (
        "Turn off bleed removal",
        "Turned off bleed removal",
    )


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


def _bypass_guest(svc: DocumentSyncService, _monkeypatch: pytest.MonkeyPatch) -> None:
    host(svc, "SetTrackDebleed", track_id="guest", enabled=False)


def _guest_is_music(svc: DocumentSyncService, _monkeypatch: pytest.MonkeyPatch) -> None:
    host(svc, "SetTrackMeta", track_id="guest", role="music")


def _remove_guest(svc: DocumentSyncService, _monkeypatch: pytest.MonkeyPatch) -> None:
    host(svc, "RemoveTrack", track_id="guest")


def _turn_debleed_off(_svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch) -> None:
    real = ProjectWorkspace.effective_config

    def off(self: ProjectWorkspace) -> Any:
        return {**real(self), "debleed": {"enabled": False}}

    monkeypatch.setattr(ProjectWorkspace, "effective_config", off)


_HELD_RUNS = [
    ("DebleedTracks", {"force": False}),
    ("SetTrackDebleed", {"track_id": "host", "enabled": True}),
]


@pytest.mark.parametrize(
    "leave_nothing", [_bypass_guest, _guest_is_music, _remove_guest, _turn_debleed_off]
)
@pytest.mark.parametrize(("command_type", "payload"), _HELD_RUNS)
def test_a_run_left_with_nothing_to_work_on_keeps_the_item_pending(
    svc: DocumentSyncService,
    jobs: jobs_manager.JobManager,
    prepare: Prepare,
    monkeypatch: pytest.MonkeyPatch,
    command_type: str,
    payload: dict[str, Any],
    leave_nothing: Callable[[DocumentSyncService, pytest.MonkeyPatch], None],
) -> None:
    item = _hold(svc, command_type, **payload)
    _click(svc, [item])
    assert prepare.entered.wait(30)
    leave_nothing(svc, monkeypatch)
    steps = _steps(svc)

    job = _finish(jobs, prepare)

    assert (job.status, job.error_code) == ("error", "replay_not_applied")
    assert (_steps(svc), _pending(svc), _debled(svc)) == (steps, [item], False)


@pytest.mark.parametrize(("command_type", "payload"), _HELD_RUNS)
def test_an_inline_approval_with_nothing_to_work_on_keeps_the_item_pending(
    svc: DocumentSyncService,
    monkeypatch: pytest.MonkeyPatch,
    command_type: str,
    payload: dict[str, Any],
) -> None:
    monkeypatch.setattr(jobs_manager, "_SHARED_JOBS", None)
    item = _hold(svc, command_type, **payload)
    _bypass_guest(svc, monkeypatch)

    (held,) = _click(svc, [item])["held"]

    assert held["code"] == "replay_not_applied"
    assert _pending(svc) == [item]


def test_turning_on_one_of_two_bypassed_tracks_applies_the_switch_and_says_so(
    svc: DocumentSyncService, jobs: jobs_manager.JobManager, prepare: Prepare
) -> None:
    for track_id in ("host", "guest"):
        host(svc, "SetTrackDebleed", track_id=track_id, enabled=False)
    item = _hold(svc, "SetTrackDebleed", track_id="host", enabled=True)
    _click(svc, [item])

    job = _finish(jobs, prepare)

    assert (job.status, job.message) == ("ok", "Turned on bleed removal")
    assert (_pending(svc), _debled(svc)) == ([], False)
    assert svc.ws.project.track_by_id("host").debleed_disabled is False


def test_a_run_that_finds_every_track_clean_still_applies(
    svc: DocumentSyncService,
    jobs: jobs_manager.JobManager,
    prepare: Prepare,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran = _quick_dsp(monkeypatch)
    item = _hold(svc, force=True)
    _click(svc, [item])

    job = _finish(jobs, prepare)

    assert (job.status, job.error_code, len(ran)) == ("ok", None, 1)
    assert (_pending(svc), _debled(svc)) == ([], False)


@pytest.mark.parametrize(
    ("named", "status", "code", "runs"),
    [(True, "error", "debleed_stale", 1), (False, "ok", None, 2)],
)
def test_suppressing_bleed_mid_run_fails_it_only_when_the_words_are_named(
    reconciled: DocumentSyncService,
    jobs: jobs_manager.JobManager,
    prepare: Prepare,
    monkeypatch: pytest.MonkeyPatch,
    named: bool,
    status: str,
    code: str | None,
    runs: int,
) -> None:
    _quick_dsp(monkeypatch)
    found = [{"track_id": "guest", "source_id": None, "word_index": 1}]
    monkeypatch.setattr(audio_quality, "bleed_words", lambda *_a, **_k: found)
    item = _hold(reconciled, force=True)
    words = [{"track_id": "guest", "word_index": 1}] if named else None
    edits = [lambda: host(reconciled, "SuppressBleed", words=words)]
    prepare.after = lambda: edits.pop()() if edits else None
    _click(reconciled, [item])

    job = _finish(jobs, prepare)

    assert reconciled.ws.project.transcript_for_source("guest", None).words[1].suppressed
    assert (job.status, job.error_code, len(prepare.forced)) == (status, code, runs)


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
    digest = held_runs._files_read
    reads: list[Path] = []

    def read_bytes(path: Path) -> bytes:
        if path.name == glossary.name:
            reads.append(path)
            if len(reads) > reads_before_failing:
                raise failure
        return real(path)

    def files_read(project: EpisodeProject) -> list[tuple[str, str]]:
        with monkeypatch.context() as patch:
            patch.setattr(Path, "read_bytes", read_bytes)
            return digest(project)

    monkeypatch.setattr(held_runs, "_files_read", files_read)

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
