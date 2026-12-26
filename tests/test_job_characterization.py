"""Characterization: Studio job fields, snapshot shape, SSE event order, lookup bounds, claims.

Pins what the pipeline-slot, agent and bootstrap jobs do today so the services/jobs
refactor (#1819) can move them without changing a byte the browser or MCP sees.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import get_args

import pytest

from host_session_helpers import untrusted_app
from job_event_helpers import JobEventTap
from podcast_mcp.engines.models.whisper import DEFAULT_WHISPER_MODEL
from podcast_mcp.gui.routes.diagnostics import _job_snapshots
from podcast_mcp.gui.schemas import DawExportStarted
from podcast_mcp.services.jobs import (
    GUEST_RENDER_KINDS,
    HeldApproval,
    Job,
    JobManager,
    StepTiming,
    guest_job_view,
)
from podcast_mcp.services.jobs.job import (
    GUEST_JOB_VIEW,
    cancelled_copy,
    guest_job_projection,
    guest_status_view,
)
from podcast_mcp.services.jobs.job_results import (
    BootstrapJobSnapshot,
    GuestJob,
    GuestJobsStatus,
    SlotJobKind,
    SlotJobSnapshot,
    StepTimingView,
)
from podcast_mcp.util.coded_error import CodedValueError

PIPELINE_SNAPSHOT_KEYS = {
    "id",
    "project_path",
    "from_step",
    "only_step",
    "kind",
    "label",
    "tool_id",
    "status",
    "current",
    "total",
    "message",
    "error",
    "error_code",
    "error_model",
    "result",
    "last_progress_at",
    "elapsed_sec",
    "unattended",
    "skip_steps",
    "steps",
}
BOOTSTRAP_SNAPSHOT_KEYS = {
    "id",
    "kind",
    "components",
    "failed_components",
    "whisper_model",
    "status",
    "current",
    "total",
    "message",
    "error",
    "download",
    "failure",
    "elapsed_sec",
    "result",
}


def test_pipeline_job_defaults_and_snapshot_shape() -> None:
    job = Job(id="p1", project_path="/proj/ep.json", from_step=None, only_step="clean")
    assert (job.status, job.kind, job.label, job.tool_id) == ("queued", "pipeline", None, None)
    assert (job.result, job.started_at, job.finished_at, job.last_progress_at) == (
        None,
        None,
        None,
        None,
    )
    assert (job.error, job.current, job.total, job.message) == (None, None, None, None)
    assert (job.unattended, job.skip_steps, job.config, job.cancel_requested) == (
        False,
        [],
        None,
        False,
    )
    assert (job.steps, job.result_step) == ([], None)
    assert job.snapshot() == {
        "id": "p1",
        "project_path": "/proj/ep.json",
        "from_step": None,
        "only_step": "clean",
        "kind": "pipeline",
        "label": None,
        "tool_id": None,
        "status": "queued",
        "current": None,
        "total": None,
        "message": None,
        "error": None,
        "error_code": None,
        "error_model": None,
        "result": None,
        "last_progress_at": None,
        "elapsed_sec": 0.0,
        "unattended": False,
        "skip_steps": [],
        "steps": [],
    }


def test_pipeline_snapshot_copies_mutable_fields_and_blanks_agent_project() -> None:
    job = Job(
        id="p2",
        project_path="/proj/ep.json",
        from_step="a",
        only_step=None,
        skip_steps=["x"],
        result={"k": 1},
        started_at=10.0,
        finished_at=12.345,
    )
    snap = job.snapshot()
    assert set(snap) == PIPELINE_SNAPSHOT_KEYS
    assert snap["elapsed_sec"] == round(12.345 - 10.0, 2)
    snap["skip_steps"].append("y")
    snap["result"]["k"] = 2
    assert job.skip_steps == ["x"]
    assert job.result == {"k": 1}
    job.kind = "agent"
    assert job.snapshot()["project_path"] == ""


def test_bootstrap_job_defaults_and_snapshot_shape() -> None:
    job = Job.bootstrap("b1", ["whisper"])
    assert (job.whisper_model, job.force, job.status) == (DEFAULT_WHISPER_MODEL, False, "queued")
    assert (job.started_at, job.finished_at, job.error) == (None, None, None)
    assert (job.current, job.total, job.message) == (None, None, None)
    assert (job.result, job.cancel_requested) == (None, False)
    snap = job.snapshot()
    assert set(snap) == BOOTSTRAP_SNAPSHOT_KEYS
    assert snap["kind"] == "bootstrap"
    assert snap["components"] == ["whisper"]
    assert snap["components"] is not job.components
    assert snap["failed_components"] == []
    assert snap["failed_components"] is not job.failed_components
    assert snap["elapsed_sec"] == 0.0


def _assert_ordered(snap, shape) -> None:
    assert list(snap) == [k for k in shape.__annotations__ if k in snap]
    assert set(snap) >= shape.__required_keys__


def test_slot_snapshot_wire_order_by_state() -> None:
    bare = Job(id="p", project_path="/p.json").snapshot()
    assert list(bare) == [
        k
        for k in SlotJobSnapshot.__annotations__
        if k not in {"retry_of", "item_id", "agent_run", "automatic", "step_progress"}
    ]
    _assert_ordered(bare, SlotJobSnapshot)

    retried = Job(id="r", project_path="/p.json", retry_of="p0").snapshot()
    assert list(retried)[:3] == ["id", "retry_of", "project_path"]
    _assert_ordered(retried, SlotJobSnapshot)

    approval = HeldApproval("cmd_1", "host", "editor", "studio", "click")
    held = Job(id="d", project_path="/p.json", kind="debleed", held=approval)
    assert list(held.snapshot())[:3] == ["id", "item_id", "project_path"]
    _assert_ordered(held.snapshot(), SlotJobSnapshot)

    agent = Job(id="a", project_path="/p.json", author="agent:claude-code").snapshot()
    assert list(agent)[:3] == ["id", "agent_run", "project_path"]
    _assert_ordered(agent, SlotJobSnapshot)

    job = Job(id="s", project_path="/p.json", status="running")
    job.steps = [StepTiming(name="transcribe_tracks", started_at=time.monotonic())]
    job._step_own = (1, 2)
    live = job.snapshot()
    assert list(live)[-1] == "step_progress"
    _assert_ordered(live, SlotJobSnapshot)

    job.steps[-1].reuse = {"reused": 1, "recomputed": 0}
    assert "reuse" not in job.snapshot()["steps"][0]

    job.status = "ok"
    job.steps[-1].status = "ok"
    ended = job.snapshot()
    assert "step_progress" not in ended
    assert list(ended)[-1] == "steps"
    assert ended["steps"][0]["reuse"] == {"reused": 1, "recomputed": 0}
    _assert_ordered(ended["steps"][0], StepTimingView)
    ended["steps"][0]["reuse"]["reused"] = 99
    assert job.steps[-1].reuse == {"reused": 1, "recomputed": 0}
    for status in ("error", "cancelled"):
        job.status = status
        assert "reuse" not in job.snapshot()["steps"][0]

    for kind in get_args(SlotJobKind):
        snap = Job(id=kind, project_path="/p.json", kind=kind).snapshot()
        _assert_ordered(snap, SlotJobSnapshot)
        if kind == "agent":
            assert snap["project_path"] == ""

    timing = StepTiming(name="a", started_at=0.0, finished_at=1.0).to_dict()
    _assert_ordered(timing, StepTimingView)
    assert "reuse" not in timing


def test_bootstrap_snapshot_shape_never_mixes_with_the_slot_shape() -> None:
    fresh = Job.bootstrap("b", ["whisper"])
    assert fresh.snapshot() == fresh.bootstrap_snapshot()
    assert list(fresh.snapshot()) == list(BootstrapJobSnapshot.__annotations__)

    failed = Job.bootstrap("b2", ["whisper"])
    failed.status = "error"
    failed.download = {"component": "whisper"}
    failed.failure = {"code": "x"}
    failed.failed_components = ["whisper"]
    failed.result = {"ok": False}
    assert list(failed.snapshot()) == list(BootstrapJobSnapshot.__annotations__)

    slot = Job(id="p", project_path="/p.json").snapshot()
    assert set(slot).isdisjoint(
        {"components", "failed_components", "whisper_model", "download", "failure"}
    )
    assert set(fresh.snapshot()).isdisjoint(
        {"project_path", "steps", "retry_of", "step_progress", "label", "tool_id", "error_model"}
    )


def test_guest_job_view_projection_shape() -> None:
    job = Job(
        id="r1",
        project_path=str(Path("/tmp/guest.json").resolve()),
        from_step=None,
        only_step=None,
        kind="render_preview",
        status="running",
    )
    assert guest_job_view(job, Path("/tmp/guest.json"), GUEST_RENDER_KINDS) == {
        "id": "r1",
        "status": "running",
        "current": None,
        "total": None,
        "message": "Rendering preview",
        "error": None,
    }
    assert guest_job_view(job, Path("/tmp/other.json"), GUEST_RENDER_KINDS) is None


GUEST_KEYS = ["id", "status", "current", "total", "message", "error"]
HOST_TEXTS = (
    "host label",
    "host says /home/host/secret.wav",
    "host failed /home/host/secret.wav",
    "host-tool",
    "host result text",
    "host model text",
    "host-retry-of",
)


def _host_texted_job(kind: str, status: str, project: Path) -> Job:
    return Job(
        id=f"g-{kind}-{status}",
        project_path=str(project.resolve()),
        kind=kind,
        status=status,
        label=HOST_TEXTS[0],
        message=HOST_TEXTS[1],
        error=HOST_TEXTS[2],
        tool_id=HOST_TEXTS[3],
        result={"note": HOST_TEXTS[4]},
        error_model={"detail": HOST_TEXTS[5]},
        retry_of=HOST_TEXTS[6],
        current=1,
        total=2,
    )


@pytest.mark.parametrize("status", ["queued", "running", "ok", "error", "cancelled"])
@pytest.mark.parametrize("kind", sorted(GUEST_JOB_VIEW))
def test_guest_projections_expose_only_the_six_safe_keys(kind, status, tmp_path) -> None:
    project = tmp_path / "guest.json"
    job = _host_texted_job(kind, status, project)
    view = GUEST_JOB_VIEW[kind]
    status_view = guest_status_view({"jobs": [job.snapshot()]}, project, {kind})
    rows = [
        guest_job_projection(job),
        guest_job_view(job, project, {kind}),
        *status_view["jobs"],
    ]
    assert len(rows) == 3
    for row in rows:
        assert list(row) == GUEST_KEYS == list(GuestJob.__annotations__)
        assert row["id"] == job.id
        assert row["status"] == status
        assert (row["current"], row["total"]) == (1, 2)
        assert row["message"] == (view.running if status not in view.terminal else None)
        assert row["error"] == (view.failed if status == "error" else None)
        dumped = json.dumps(row)
        assert not [text for text in HOST_TEXTS if text in dumped]


def test_guest_status_view_shape_and_exclusions(tmp_path) -> None:
    project = tmp_path / "guest.json"
    other = tmp_path / "other.json"
    assert list(GuestJobsStatus.__annotations__) == ["running", "job", "jobs"]
    kinds = {*GUEST_JOB_VIEW, "agent", "bootstrap", "bounce", "daw_export", "analyze"}
    assert guest_status_view({"jobs": []}, project, kinds) == {
        "running": False,
        "job": None,
        "jobs": [],
    }
    done = _host_texted_job("pipeline", "ok", project)
    done.id = "done"
    live = _host_texted_job("export", "running", project)
    live.id = "live"
    foreign = _host_texted_job("pipeline", "running", other)
    foreign.id = "foreign"
    hidden = [
        Job(id=f"hid-{kind}", project_path=str(project.resolve()), kind=kind, status="running")
        for kind in ("agent", "bounce", "daw_export", "analyze")
    ]
    snaps = [job.snapshot() for job in (done, live, foreign, *hidden)]
    snaps.append(Job.bootstrap("boot", ["whisper"]).snapshot())
    status = guest_status_view({"jobs": snaps}, project, kinds)
    assert list(status) == ["running", "job", "jobs"]
    assert [row["id"] for row in status["jobs"]] == ["done", "live"]
    assert status["running"] is True
    assert status["job"] == status["jobs"][1]
    only_done = guest_status_view({"jobs": [done.snapshot()]}, project, kinds)
    assert only_done["running"] is False
    assert only_done["job"] == only_done["jobs"][0]
    pipeline_only = guest_status_view({"jobs": snaps}, project, {"pipeline"})
    assert [row["id"] for row in pipeline_only["jobs"]] == ["done"]
    assert pipeline_only["running"] is False
    assert pipeline_only["job"] == pipeline_only["jobs"][0]
    newer = _host_texted_job("pipeline", "ok", project)
    newer.id = "newer"
    older = _host_texted_job("pipeline", "error", project)
    older.id = "older"
    no_live = guest_status_view({"jobs": [newer.snapshot(), older.snapshot()]}, project, kinds)
    assert [row["id"] for row in no_live["jobs"]] == ["newer", "older"]
    assert no_live["running"] is False
    assert no_live["job"] is not None
    assert no_live["job"]["id"] == "newer"


def test_guest_status_view_picks_the_first_live_row_of_two(tmp_path) -> None:
    project = tmp_path / "guest.json"
    path = str(project.resolve())
    rows = [
        Job(id="done-newest", project_path=path, kind="pipeline", status="ok"),
        Job(id="live-new", project_path=path, kind="export", status="running"),
        Job(id="live-old", project_path=path, kind="pipeline", status="queued"),
    ]
    view = guest_status_view({"jobs": [j.snapshot() for j in rows]}, project, set(GUEST_JOB_VIEW))
    assert [r["id"] for r in view["jobs"]] == ["done-newest", "live-new", "live-old"]
    assert view["running"] is True
    assert view["job"] == view["jobs"][1]
    assert view["job"] is not None
    assert view["job"]["id"] == "live-new"


def test_guest_projections_keep_none_fields_for_a_default_queued_job(tmp_path) -> None:
    project = tmp_path / "guest.json"
    job = Job(id="q1", project_path=str(project.resolve()), from_step=None, only_step=None)
    expected = {
        "id": "q1",
        "status": "queued",
        "current": None,
        "total": None,
        "message": GUEST_JOB_VIEW["pipeline"].running,
        "error": None,
    }
    projected = guest_job_projection(job)
    status = guest_status_view({"jobs": [job.snapshot()]}, project, {"pipeline"})
    assert list(projected) == list(status["jobs"][0]) == GUEST_KEYS
    assert projected == status["jobs"][0] == expected
    assert status["job"] == expected
    assert status["running"] is True


def test_review_status_routes_expose_the_guest_jobs_status_schema() -> None:
    openapi = untrusted_app().openapi()
    paths = openapi["paths"]
    for name in ("pipeline", "export", "speaker"):
        schema = paths[f"/api/review/{{token}}/daw/{name}/status"]["get"]["responses"]["200"][
            "content"
        ]["application/json"]["schema"]
        assert schema == {"$ref": "#/components/schemas/GuestJobsStatus"}
    schemas = openapi["components"]["schemas"]
    assert set(schemas["GuestJobsStatus"]["properties"]) == {"running", "job", "jobs"}
    assert set(schemas["GuestJob"]["properties"]) == set(GUEST_KEYS)


class _RenderSvc:
    def render_preview(self, *, progress, **_kwargs):
        progress.start("render", "Render preview", total=2)
        progress.update("render", 1, message="halfway")
        progress.update("render", 2)
        progress.end("render", message="done")
        return {"ok": True}


def _stub_services(monkeypatch) -> None:
    monkeypatch.setattr(
        "podcast_mcp.services.jobs.manager.ProjectWorkspace.open", lambda _p: object()
    )
    monkeypatch.setattr(
        "podcast_mcp.services.jobs.manager.PipelineService", lambda _ws: _RenderSvc()
    )


def test_pipeline_slot_job_publishes_status_then_progress_then_done(tmp_path, monkeypatch) -> None:
    _stub_services(monkeypatch)
    mgr = JobManager()
    job = Job(
        id="evt-order",
        project_path=str(tmp_path),
        from_step=None,
        only_step=None,
        kind="render_preview",
    )
    mgr._catalog._job = job
    with JobEventTap(job.id) as tap:
        mgr._run_job(job)
        events = tap.drain()
    types = [e["type"] for e in events]
    assert types[0] == "status"
    assert types[-1] == "done"
    assert set(types[1:-1]) == {"progress"}
    progress = [e for e in events if e["type"] == "progress"]
    assert [e["kind"] for e in progress] == ["start", "update", "update", "end"]
    assert {e["label"] for e in progress} == {"Render preview"}
    assert progress[1]["message"] == "halfway"
    assert set(events[0]["job"]) == PIPELINE_SNAPSHOT_KEYS
    assert events[0]["job"]["status"] == "running"
    assert events[-1]["job"]["status"] == "ok"
    assert events[-1]["job"]["message"] == "done"
    assert job.status == "ok"
    assert job.finished_at is not None
    assert job.last_progress_at is not None
    # The finished slot job is archived so a poll can still find it.
    assert mgr._catalog._finished[job.id] is job


def test_pipeline_slot_job_failure_event_order(tmp_path, monkeypatch) -> None:
    class Boom:
        def render_preview(self, **_kwargs):
            raise RuntimeError("explode at /secret/path now")

    monkeypatch.setattr(
        "podcast_mcp.services.jobs.manager.ProjectWorkspace.open", lambda _p: object()
    )
    monkeypatch.setattr("podcast_mcp.services.jobs.manager.PipelineService", lambda _ws: Boom())
    mgr = JobManager()
    job = Job(
        id="evt-fail",
        project_path=str(tmp_path),
        from_step=None,
        only_step=None,
        kind="render_preview",
    )
    mgr._catalog._job = job
    with JobEventTap(job.id) as tap:
        mgr._run_job(job)
        events = tap.drain()
    assert [e["type"] for e in events] == ["status", "done"]
    assert events[-1]["job"]["status"] == "error"
    assert events[-1]["job"]["error"] == "explode at"
    assert events[-1]["job"]["message"] == "explode at"


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (RuntimeError("Pipeline cancelled"), "cancelled"),
        (CodedValueError("cancelled tour.wav isn't there.", code="missing_media"), "error"),
        (FileNotFoundError(2, "No such file or directory", "cancelled tour.wav"), "error"),
    ],
)
def test_a_file_named_cancelled_does_not_make_a_failure_a_cancel(
    tmp_path, monkeypatch, failure, status
) -> None:
    def fail(*_args) -> None:
        raise failure

    monkeypatch.setattr(JobManager, "_execute_job", fail)
    job = Job(id="j1", project_path=str(tmp_path), kind="pipeline")
    JobManager()._run_job(job)
    assert job.status == status


def test_finished_job_lookup_is_bounded_to_eight_oldest_first() -> None:
    mgr = JobManager()
    jobs = []
    for i in range(10):
        job = mgr.adopt_agent_job(tool_id=f"t{i}", label=f"L{i}", claim=f"c{i}")
        mgr.complete_agent_job(job, status="ok")
        jobs.append(job)
    assert mgr._finished_limit == 8
    assert len(mgr._catalog._finished) == 8
    assert mgr.get_job(jobs[0].id) is None
    assert mgr.get_job(jobs[1].id) is None
    for job in jobs[2:]:
        assert mgr.get_job(job.id) is job


def test_recent_snapshots_lead_with_the_three_newest_downloads_and_respect_the_limit() -> None:
    mgr = JobManager()
    downloads = [Job.bootstrap(f"d{i}", ["rnnoise"]) for i in range(5)]
    for job in downloads[:4]:
        mgr._catalog._bootstrap_finished[job.id] = job
    mgr._catalog._bootstrap_job = downloads[4]
    for i in range(4):
        job = mgr.adopt_agent_job(tool_id=f"t{i}", label=f"L{i}", claim=f"c{i}")
        mgr.complete_agent_job(job, status="ok")

    snaps = mgr.recent_snapshots(limit=10)
    assert [s["id"] for s in snaps if s["kind"] == "bootstrap"] == ["d4", "d3", "d2"]
    assert [s["kind"] for s in snaps[:3]] == ["bootstrap"] * 3
    assert len(snaps) == 7
    assert len(mgr.recent_snapshots(limit=2)) == 2


def test_recent_snapshots_keep_the_live_job_when_downloads_and_history_fill_the_limit() -> None:
    mgr = JobManager()
    for i in range(3):
        mgr._catalog._bootstrap_finished[f"d{i}"] = Job.bootstrap(f"d{i}", ["rnnoise"])
    for i in range(8):
        job = mgr.adopt_agent_job(tool_id=f"t{i}", label=f"L{i}", claim=f"c{i}")
        mgr.complete_agent_job(job, status="ok")
    live = mgr.adopt_agent_job(tool_id="tl", label="LIVE", claim="cl")

    snaps = mgr.recent_snapshots(limit=10)
    assert len(snaps) == 10
    assert live.id in [s["id"] for s in snaps]
    assert [s["kind"] for s in snaps[:3]] == ["bootstrap"] * 3


def test_recent_snapshots_count_a_download_once_when_it_is_current_and_finished() -> None:
    mgr = JobManager()
    job = Job.bootstrap("d0", ["rnnoise"])
    mgr._catalog._bootstrap_finished[job.id] = job
    mgr._catalog._bootstrap_job = job
    for i in range(2):
        other = Job.bootstrap(f"d{i + 1}", ["rnnoise"])
        mgr._catalog._bootstrap_finished[other.id] = other
    ids = [s["id"] for s in mgr.recent_snapshots(limit=10)]
    assert sorted(ids) == ["d0", "d1", "d2"]


def test_slot_job_is_archived_when_a_successor_replaces_it(tmp_path, monkeypatch) -> None:
    _stub_services(monkeypatch)
    mgr = JobManager()
    first = mgr.start_render_preview(tmp_path / "ep.json")
    mgr.wait(first, timeout=5)
    second = mgr.start_render_preview(tmp_path / "ep.json")
    mgr.wait(second, timeout=5)
    assert mgr.get_job() is second
    assert mgr.get_job(first.id) is first
    assert {row["id"] for row in mgr.status()["jobs"]} == {first.id, second.id}


def test_agent_claim_semantics() -> None:
    mgr = JobManager()
    a = mgr.adopt_agent_job(tool_id="tool", label="Tool", claim="claim-1")
    assert a.kind == "agent"
    assert a.status == "running"
    assert a.tool_id == "tool"
    assert a.message == "Tool"
    assert a.started_at is not None
    assert a.snapshot()["project_path"] == ""
    # Same claim is the same job; another claim is another job.
    assert mgr.adopt_agent_job(tool_id="tool", label="Tool", claim="claim-1") is a
    b = mgr.adopt_agent_job(tool_id="tool", label="Tool", claim="claim-2")
    assert b is not a
    assert mgr.get_job(a.id) is a
    # The agent job never takes the pipeline slot.
    assert mgr.get_job() is None
    assert mgr.status()["running_count"] == 2
    # Completion is idempotent and releases the claim.
    mgr.complete_agent_job(a, status="error", error="first", message="m1")
    finished_at = a.finished_at
    mgr.complete_agent_job(a, status="ok", error="second", message="m2")
    assert (a.status, a.error, a.message, a.finished_at) == ("error", "first", "m1", finished_at)
    again = mgr.adopt_agent_job(tool_id="tool", label="Tool", claim="claim-1")
    assert again is not a
    assert mgr.get_job(a.id) is a  # archived


def test_agent_live_cap_cancels_the_oldest(monkeypatch) -> None:
    mgr = JobManager()
    ticks = iter(range(1000, 2000))
    monkeypatch.setattr(
        "podcast_mcp.services.jobs.catalog.time.monotonic", lambda: float(next(ticks))
    )
    jobs = [mgr.adopt_agent_job(tool_id=f"t{i}", label="L", claim=f"c{i}") for i in range(8)]
    with JobEventTap(jobs[0].id) as tap:
        newest = mgr.adopt_agent_job(tool_id="t8", label="L", claim="c8")
        events = tap.drain()
    assert jobs[0].status == "cancelled"
    assert jobs[0].message == "Replaced by newer activity"
    assert [e["type"] for e in events] == ["done"]
    assert set(mgr._catalog._agent_live) == {j.id for j in jobs[1:]} | {newest.id}
    assert mgr.get_job(jobs[0].id) is jobs[0]


def test_bootstrap_lifecycle_event_order_and_fields(monkeypatch) -> None:
    def fake_run(components, *, whisper_model, force, progress, **_extra):
        progress.start("bootstrap", "Downloading", total=2)
        progress.update("bootstrap", 1, message="half")
        progress.end("bootstrap", message="fin")
        return {"ok": True, "results": {}}

    monkeypatch.setattr("podcast_mcp.services.jobs.manager.run_bootstrap", fake_run)
    mgr = JobManager()
    job = Job.bootstrap("boot-1", ["whisper"])
    with JobEventTap(job.id) as tap:
        mgr._run_bootstrap_job(job)
        events = tap.drain()
    assert [e["type"] for e in events] == ["status", "progress", "progress", "progress", "done"]
    assert [e["kind"] for e in events if e["type"] == "progress"] == ["start", "update", "end"]
    assert events[0]["job"]["status"] == "running"
    assert set(events[0]["job"]) == BOOTSTRAP_SNAPSHOT_KEYS
    assert events[0]["job"]["failed_components"] == []
    assert events[1]["label"] == "Downloading"
    assert events[1]["elapsed_sec"] == 0.0
    last = events[-1]["job"]
    assert last["failed_components"] == []
    assert (last["status"], last["message"], last["result"]) == (
        "ok",
        "Bootstrap complete",
        {"ok": True, "results": {}},
    )
    assert job.finished_at is not None


def test_bootstrap_failed_component_sets_error(monkeypatch) -> None:
    monkeypatch.setattr(
        "podcast_mcp.services.jobs.manager.run_bootstrap",
        lambda *_a, **_k: {"ok": False, "results": {"whisper": {"ok": False, "error": "no net"}}},
    )
    job = Job.bootstrap("boot-2", ["whisper"])
    JobManager()._run_bootstrap_job(job)
    assert (job.status, job.error, job.message) == ("error", "no net", "no net")


def test_bootstrap_single_flight_and_archive(monkeypatch) -> None:
    monkeypatch.setattr(
        "podcast_mcp.services.jobs.manager.run_bootstrap",
        lambda *_a, **_k: {"ok": True, "results": {}},
    )
    mgr = JobManager()
    live = Job.bootstrap("live", ["whisper", "ffmpeg"])
    live.status = "running"
    mgr._catalog._bootstrap_job = live
    with pytest.raises(
        RuntimeError, match=r"Another download is already running \(whisper, ffmpeg\)"
    ):
        mgr.start_bootstrap(components=["rnnoise"])
    live.status = "ok"
    nxt, adopted = mgr.start_bootstrap(components=["whisper"])
    assert adopted is False
    assert nxt.id != "live"
    assert mgr.get_bootstrap_job() is nxt
    assert mgr.get_bootstrap_job("live") is live
    assert mgr.get_bootstrap_job("missing") is None
    assert mgr.cancel_bootstrap("live") is None
    assert mgr.cancel_bootstrap() is nxt


def test_finished_downloads_stay_findable_for_the_newest_eight_only(monkeypatch) -> None:
    monkeypatch.setattr(
        "podcast_mcp.services.jobs.manager.run_bootstrap",
        lambda *_a, **_k: {"ok": True, "results": {}},
    )
    mgr = JobManager()
    downloads = []
    for _ in range(11):
        download, adopted = mgr.start_bootstrap(components=["rnnoise"])
        assert adopted is False
        mgr.wait(download, timeout=5)
        downloads.append(download)
    assert list(mgr._catalog._bootstrap_finished) == [d.id for d in downloads[2:10]]
    assert mgr.get_bootstrap_job(downloads[1].id) is None
    assert all(mgr.get_bootstrap_job(d.id) is d for d in downloads[2:])


def test_bootstrap_slot_is_independent_of_the_pipeline_slot(monkeypatch) -> None:
    from podcast_mcp.services.jobs import JobSlotBusyError

    monkeypatch.setattr(
        "podcast_mcp.services.jobs.manager.run_bootstrap",
        lambda *_a, **_k: {"ok": True, "results": {}},
    )
    mgr = JobManager()
    pipeline = Job(id="p1", project_path="/tmp/p.json", status="running")
    mgr._catalog._job = pipeline
    download, _ = mgr.start_bootstrap(components=["whisper"])
    assert download.kind == "bootstrap"
    assert mgr.get_job() is pipeline
    assert mgr.get_bootstrap_job() is download
    download.status = "running"
    with pytest.raises(JobSlotBusyError, match="Another download is already running"):
        mgr.start_bootstrap(components=["rnnoise"])
    assert cancelled_copy("bootstrap") == "Bootstrap cancelled"


def test_snapshot_boundaries_stay_plain_dicts() -> None:
    job = Job(id="e", project_path="/p.json", kind="daw_export")
    started = DawExportStarted(job_id=job.id, job=dict(job.snapshot())).model_dump()
    assert type(started["job"]) is dict
    assert list(started["job"]) == list(job.snapshot())
    mgr = JobManager()
    mgr._archive_job(job)
    rows = _job_snapshots(SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(jobs=mgr))))
    assert rows == mgr.recent_snapshots(limit=10)
    assert rows
    assert all(type(r) is dict for r in rows)
