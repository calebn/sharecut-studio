from __future__ import annotations

from pathlib import Path

import pytest

from job_event_helpers import JobEventTap
from podcast_mcp.engines.stale_audio_streams import StaleStreamFile
from podcast_mcp.gui.job_events import gui_agent_job_progress_sink
from podcast_mcp.models import EpisodeProject, ProjectMeta
from podcast_mcp.services.jobs import (
    AgentJobFanInReporter,
    Job,
    JobManager,
    job_listener_count,
    shared_job_manager,
)
from podcast_mcp.services.jobs.reporter import JobProgressReporter
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import (
    PROGRESS_UPDATE_MIN_INTERVAL_SEC,
    CancelledProgress,
    bind_progress,
    progress_task,
)
from podcast_mcp.util.progress import task as task_mod


@pytest.fixture
def stepping_clock(monkeypatch):
    """Advance the progress update clock by the throttle interval on every read."""
    t = [0.0]

    def _tick() -> float:
        t[0] += PROGRESS_UPDATE_MIN_INTERVAL_SEC
        return t[0]

    monkeypatch.setattr(task_mod, "_update_clock", _tick)
    return t


def test_gui_agent_job_progress_sink_skips_without_studio_manager() -> None:
    import podcast_mcp.services.jobs.manager as jobs_mod

    prior = jobs_mod._SHARED_JOBS
    try:
        jobs_mod._SHARED_JOBS = None
        assert gui_agent_job_progress_sink() is None
    finally:
        jobs_mod._SHARED_JOBS = prior


def test_manager_catalog_shares_live_state_and_lock() -> None:
    """The facade and catalog must use one lock and one job identity table."""
    mgr = JobManager()
    assert mgr._lock is mgr._catalog._lock
    mgr._finished_limit = 1
    first = mgr.adopt_agent_job(tool_id="first", label="First", claim="first")
    assert mgr._catalog.get_job(first.id) is first
    with JobEventTap(first.id):
        assert job_listener_count(first.id) == 1
    mgr.complete_agent_job(first, status="ok")
    assert mgr.get_job(first.id) is first
    second = mgr.adopt_agent_job(tool_id="second", label="Second", claim="second")
    mgr.complete_agent_job(second, status="ok")
    assert mgr.get_job(first.id) is None
    assert mgr.get_job(second.id) is second


def test_instant_tool_does_not_create_agent_job() -> None:
    mgr = JobManager()
    sink = AgentJobFanInReporter(mgr)
    with bind_progress(sink), progress_task("list_clips_tool", "list_clips_tool", reporter=sink):
        pass
    sink._on_lazy_timer()
    assert mgr.status()["job"] is None
    assert mgr.status()["running_count"] == 0
    assert mgr._catalog._agent_live == {}


def test_rich_mcp_wrap_creates_agent_job_and_sse_payload(stepping_clock) -> None:
    mgr = JobManager()
    sink = AgentJobFanInReporter(mgr)
    with bind_progress(sink), progress_task("align_tracks", "align_tracks", reporter=sink) as task:
        task.advance(1, message="Scoring bleed windows")
        job = sink._job
        assert job is not None
        assert job.kind == "agent"
        assert job.tool_id == "align_tracks"
        snap = job.snapshot()
        assert snap["kind"] == "agent"
        assert snap["tool_id"] == "align_tracks"
        assert snap["label"] == "align_tracks"
        assert snap["message"] == "Scoring bleed windows"
        assert snap["project_path"] == ""
        with JobEventTap(job.id) as tap:
            task.advance(2, message="Still scoring")
            events = tap.drain()
        assert any(
            item.get("type") == "progress" and (item.get("job") or {}).get("kind") == "agent"
            for item in events
        )
    st = mgr.status()
    assert st["job"] is not None
    assert st["job"]["kind"] == "agent"
    assert st["job"]["status"] == "ok"
    assert st["running"] is False
    assert mgr._catalog._agent_live == {}


def test_agent_fanin_inherits_served_project_and_scopes_status(tmp_path) -> None:
    """Standalone agent wraps belong to the currently served project (#170)."""
    mgr = JobManager()
    served = (tmp_path / "served" / "episode.sharecut").resolve()
    other = (tmp_path / "other" / "episode.sharecut").resolve()
    mgr.set_served_project(served)
    sink = AgentJobFanInReporter(mgr)
    sink.start("align_tracks", "Align tracks")
    sink.update("align_tracks", 1, message="Scoring")
    assert sink._job is not None
    assert sink._job.project_path == str(served)
    assert [row["id"] for row in mgr.status(str(served))["jobs"]] == [sink._job.id]
    assert mgr.status(str(other))["jobs"] == []
    sink.end("align_tracks")


def test_heartbeat_or_lazy_timer_creates_agent_job() -> None:
    mgr = JobManager()
    sink = AgentJobFanInReporter(mgr)
    sink.start("transcribe_tracks", "Transcribing tracks")
    assert sink._job is None
    sink.heartbeat("transcribe_tracks")
    assert sink._job is not None
    assert sink._job.kind == "agent"
    first = sink._job.last_progress_at
    assert first is not None
    headline = sink._job.message
    sink.heartbeat("transcribe_tracks")
    assert sink._job.message == headline
    assert sink._job.last_progress_at is not None
    assert sink._job.last_progress_at >= first
    sink.end("transcribe_tracks", message="done")
    assert sink._job.status == "ok"

    sink2 = AgentJobFanInReporter(mgr)
    sink2.start("mix_with_music", "Mix")
    sink2._on_lazy_timer()
    assert sink2._job is not None
    sink2.end("mix_with_music")


def test_agent_job_coexists_with_pipeline_job() -> None:
    mgr = JobManager()
    pipeline = Job(
        id="pipe",
        project_path="/tmp/p.json",
        from_step=None,
        only_step=None,
        status="running",
        started_at=1.0,
        kind="pipeline",
    )
    mgr._job = pipeline
    sink = AgentJobFanInReporter(mgr)
    sink.start("tighten_from_transcript", "tighten_from_transcript")
    sink.update("tighten_from_transcript", 1, message="Removing fillers")
    agent = sink._job
    assert agent is not None
    st = mgr.status()
    assert st["running_count"] == 2
    kinds = {row["kind"] for row in st["jobs"]}
    assert kinds == {"pipeline", "agent"}
    try:
        mgr.start(Path("/tmp/p.json"))
        raise AssertionError("pipeline lock should still apply")
    except RuntimeError as exc:
        assert "still running" in str(exc)
    sink.end("tighten_from_transcript")
    assert agent.status == "ok"
    assert pipeline.status == "running"


def test_agent_job_nested_fail_does_not_keep_child_headline_on_ok() -> None:
    mgr = JobManager()
    sink = AgentJobFanInReporter(mgr)
    sink.start("propose_edits", "Propose edits")
    sink.message("propose_edits", "Proposing")
    sink.start("word-probe", "Listening for missed words", total=4)
    sink.fail("word-probe", message="whisper weights missing")
    job = sink._job
    assert job is not None
    assert job.status == "running"
    assert job.error is None
    sink.end("propose_edits")
    assert job.status == "ok"
    assert job.error is None
    headline = job.message or ""
    assert "whisper weights missing" not in headline
    assert "failed" not in headline.lower()


def test_agent_job_fail_strips_traceback_and_does_not_stay_running() -> None:
    mgr = JobManager()
    sink = AgentJobFanInReporter(mgr)
    with pytest.raises(RuntimeError, match="boom"):
        with (
            bind_progress(sink),
            progress_task("align_tracks", "align_tracks", reporter=sink) as task,
        ):
            task.advance(1, message="working")
            raise RuntimeError("boom\nTraceback (most recent call last):\n  File")
    job = sink._job
    assert job is not None
    assert job.status == "error"
    assert job.error is not None
    assert "Traceback" not in job.error
    assert "File" not in job.error
    assert job.error.startswith("align_tracks failed")
    assert mgr.status()["running"] is False


def test_agent_job_cancel_maps_to_cancelled() -> None:
    mgr = JobManager()
    sink = AgentJobFanInReporter(mgr)
    sink.start("focus_from_transcript", "focus")
    sink.message("focus_from_transcript", "cutting tangents")
    sink.cancel("focus_from_transcript", message="stopped")
    assert sink._job is not None
    assert sink._job.status == "cancelled"
    assert sink._job.message == "stopped"
    assert sink._job.error is None


@pytest.mark.asyncio
async def test_install_mcp_progress_fans_into_shared_agent_job() -> None:
    from podcast_mcp.util.progress import (
        clear_progress_sinks,
        current_progress_task,
        install_mcp_progress,
        register_progress_sink,
    )

    clear_progress_sinks()
    shared_job_manager(reset=True)
    register_progress_sink(gui_agent_job_progress_sink)

    class FakeServer:
        def add_tool(self, fn, name=None, **kwargs):
            return None

        async def call_tool(self, name, arguments, context=None, *args, **kwargs):
            task = current_progress_task()
            assert task is not None
            task.advance(1, message="working")
            return {"ok": name}

    server = FakeServer()
    install_mcp_progress(server)
    try:
        result = await server.call_tool("align_tracks", {})
        assert result["ok"] == "align_tracks"
        st = shared_job_manager().status()
        assert st["job"] is not None
        assert st["job"]["kind"] == "agent"
        assert st["job"]["tool_id"] == "align_tracks"
        assert st["job"]["status"] == "ok"
    finally:
        clear_progress_sinks()
        shared_job_manager(reset=True)


def test_agent_fanin_child_events_helpers_and_lookups() -> None:
    from podcast_mcp.services.jobs.job import short_fail_message

    assert short_fail_message(None) is None
    assert short_fail_message("   ") is None
    assert short_fail_message("Traceback (most recent call last):") is None
    assert short_fail_message("Traceback (most recent call last):", phase="align") == "align"
    assert short_fail_message("\n", phase="mix") == "mix"

    mgr = JobManager()
    mgr._job = Job(
        id="done-pipe",
        project_path="/tmp/ep.json",
        from_step=None,
        only_step=None,
        status="ok",
        kind="pipeline",
    )
    assert mgr.listening_progress_reporter() is None

    pipe = Job(
        id="pipe-live",
        project_path="/tmp/ep.json",
        from_step=None,
        only_step=None,
        status="running",
        started_at=1.0,
        kind="pipeline",
    )
    mgr._job = pipe
    sink = AgentJobFanInReporter(mgr)
    sink.start("align_tracks", "align_tracks", total=4)
    sink.update("align_tracks", 1, total=4, message="go")
    job = sink._job
    assert job is not None
    assert mgr.get_job(job.id) is job
    claimed = mgr.adopt_agent_job(
        tool_id="align_tracks",
        label="align_tracks",
        claim=sink._claim,
    )
    assert claimed is job
    assert job.project_path == "/tmp/ep.json"

    wrap_headline = job.message
    sink.start("child", "Child pass", total=2)
    assert job.message == wrap_headline
    sink.update("child", 1, message="child work")
    sink.message("child", "child headline")
    sink.end("child", message="child done")
    sink.start("child2", "c2")
    sink.fail("child2", message="child boom", phase="mid")
    sink.start("child3", "c3")
    sink.cancel("child3", message="child stop")
    sink.heartbeat("align_tracks", message="still going")
    sink.update("align_tracks", 2, message="again")
    sink.end("align_tracks", message="wrap done")
    assert job.status == "ok"
    mgr.complete_agent_job(job, status="error", message="nope")
    assert job.status == "ok"
    assert mgr.get_job(job.id) is job

    sink2 = AgentJobFanInReporter(mgr)
    sink2.start("late", "late")
    sink2._closed = True
    sink2.start("late", "late")
    sink2._wrap_task_id = None
    sink2._on_lazy_timer()

    shared_job_manager(reset=True)
    assert gui_agent_job_progress_sink() is not None


def test_agent_fanin_closed_and_child_before_job() -> None:
    from podcast_mcp.services.jobs.job import short_fail_message
    from podcast_mcp.services.jobs.reporter import SsePublishReporter

    mgr = JobManager()
    sink = AgentJobFanInReporter(mgr)
    sink.start("wrap", "wrap")
    sink.start("child", "child")
    sink.end("child")
    sink.start("c2", "c2")
    sink.fail("c2", message="boom")
    sink.start("c3", "c3")
    sink.cancel("c3", message="stop")
    sink._closed = True
    sink.update("wrap", 1, message="late")
    sink.message("wrap", "late-msg")
    assert sink._job is None
    sink.end("wrap")

    instant = AgentJobFanInReporter(mgr)
    instant.start("quick", "quick")
    instant.cancel("quick", message="never mind")
    assert instant._job is None

    with_job = AgentJobFanInReporter(mgr)
    with_job.start("slow", "slow")
    with_job.message("slow", "working")
    with_job.start("nested", "nested")
    with_job.end("nested")
    with_job.start("nested-fail", "nf")
    with_job.fail("nested-fail", message="nf")
    with_job.start("nested-cancel", "nc")
    with_job.cancel("nested-cancel", message="nc")
    with_job.end("slow")

    racing = AgentJobFanInReporter(mgr)
    racing.start("race", "race")
    real_adopt = mgr.adopt_agent_job

    def _adopt(*, tool_id: str, label: str, claim: str, project_path: str = "") -> Job:
        job = real_adopt(
            tool_id=tool_id,
            label=label,
            claim=claim,
            project_path=project_path,
        )
        racing._closed = True
        racing._terminal = None
        return job

    mgr.adopt_agent_job = _adopt  # type: ignore[method-assign]
    racing.update("race", 1, message="mid")
    assert racing._job is not None
    assert racing._job.status in ("cancelled", "ok", "error")

    dup = AgentJobFanInReporter(mgr)
    dup.start("dup", "dup")
    real2 = mgr.adopt_agent_job
    pre = Job(
        id="pre-existing",
        project_path="",
        from_step=None,
        only_step=None,
        kind="agent",
        status="running",
    )

    captured: list[Job] = []

    def _adopt_dup(
        *,
        tool_id: str,
        label: str,
        claim: str,
        project_path: str = "",
    ) -> Job:
        job = real2(
            tool_id=tool_id,
            label=label,
            claim=claim,
            project_path=project_path,
        )
        captured.append(job)
        dup._job = pre
        return job

    mgr.adopt_agent_job = _adopt_dup  # type: ignore[method-assign]
    dup.update("dup", 1, message="keep-existing")
    assert dup._job is pre
    assert captured[0].status == "cancelled"
    assert captured[0].id not in mgr._catalog._agent_live

    only_agent = JobManager()
    agent_live = only_agent.adopt_agent_job(
        tool_id="t",
        label="T",
        claim="c1",
        project_path="/tmp/p.json",
    )
    assert only_agent.get_job(agent_live.id) is agent_live
    st = only_agent.status()
    assert st["job"]["kind"] == "agent"
    assert st["running_count"] == 1
    only_agent.complete_agent_job(agent_live, status="ok", message="done")
    st2 = only_agent.status()
    assert st2["running"] is False
    assert st2["job"]["id"] == agent_live.id

    sse_mgr = JobManager()
    ghost = SsePublishReporter(sse_mgr)
    ghost.start("t", "nope")
    sse_mgr._job = Job(
        id="sse",
        project_path="/tmp/p.json",
        from_step=None,
        only_step=None,
        status="running",
        started_at=1.0,
    )
    with JobEventTap("sse") as tap:
        reporter = SsePublishReporter(sse_mgr)
        reporter.start("t", "lab")
        reporter.update("t", 1, message="m")
        assert tap.drain() == []
    reporter.start("pipeline", "lab")
    reporter.update("pipeline", 1, message="m")
    long_fail = short_fail_message("x" * 250)
    assert long_fail is not None and len(long_fail) == 200
    assert short_fail_message("/Users/host/secret/episode.sharecut", phase="align") == "align"
    assert short_fail_message("failed at /Users/host/secret/episode.sharecut") == "failed at"


def test_ensure_job_completes_orphan_when_post_adopt_raises() -> None:
    mgr = JobManager()
    sink = AgentJobFanInReporter(mgr)
    sink.start("wrap", "wrap")

    def _boom(job: Job) -> Job:
        raise RuntimeError("reporter failed")

    import podcast_mcp.services.jobs.reporter as jobs_mod

    orig = jobs_mod.JobProgressReporter
    jobs_mod.JobProgressReporter = _boom  # type: ignore[misc, assignment]
    try:
        with pytest.raises(RuntimeError, match="reporter failed"):
            sink.update("wrap", 1, message="mid")
    finally:
        jobs_mod.JobProgressReporter = orig
    assert mgr._catalog._agent_live == {}
    finished = list(mgr._catalog._finished.values())
    assert finished
    assert finished[-1].status == "cancelled"


def test_agent_live_cap_evicts_oldest() -> None:
    mgr = JobManager()
    mgr._agent_live_limit = 2
    first = mgr.adopt_agent_job(tool_id="a", label="A", claim="c1")
    second = mgr.adopt_agent_job(tool_id="b", label="B", claim="c2")
    third = mgr.adopt_agent_job(tool_id="c", label="C", claim="c3")
    assert first.status == "cancelled"
    assert first.id not in mgr._catalog._agent_live
    assert set(mgr._catalog._agent_live) == {second.id, third.id}


def test_agent_publish_skips_without_subscriber_and_bounds_queue() -> None:
    from podcast_mcp.services.jobs import JOB_EVENT_QUEUE_MAX

    mgr = JobManager()
    job = mgr.adopt_agent_job(tool_id="t", label="T", claim="c")
    reporter = JobProgressReporter(job)
    reporter.message("t", "silent")
    assert not job.has_listeners()
    with JobEventTap(job.id) as tap:
        reporter.message("t", "live")
        events = tap.drain()
        assert events
        assert events[-1].get("message") == "live"
        for i in range(JOB_EVENT_QUEUE_MAX + 8):
            job.publish({"type": "progress", "n": i})
        queued = tap.drain()
    assert len(queued) <= JOB_EVENT_QUEUE_MAX


def test_sse_wrap_events_stay_off_pipeline_when_agent_has_listeners() -> None:
    from podcast_mcp.services.jobs.reporter import SsePublishReporter

    mgr = JobManager()
    pipe = Job(
        id="pipe",
        project_path="/tmp/p.json",
        from_step=None,
        only_step=None,
        status="running",
        started_at=1.0,
        kind="pipeline",
        message="Pipeline",
    )
    mgr._job = pipe
    agent = mgr.adopt_agent_job(tool_id="align_tracks", label="align", claim="c")
    with JobEventTap(agent.id) as agent_tap:
        assert not pipe.has_listeners()
        assert mgr.listening_progress_reporter() is None
        wrap = SsePublishReporter(mgr)
        wrap.message("align_tracks", "should not land on pipeline")
        assert any(item.get("kind") == "message" for item in agent_tap.drain())
        wrap.message("align_tracks", "still agent-owned")
        kinds = [item.get("kind") for item in agent_tap.drain()]
        assert "message" in kinds


def _patch_fake_pipeline(
    monkeypatch,
    proj: Path,
    export_qc: dict | None,
    project: EpisodeProject | None = None,
    steps: list | None = None,
) -> None:
    """Route MCP pipeline_run and the Studio job manager to a fake PipelineService."""
    from podcast_mcp.services.pipeline import PipelineRunResult

    fake_project = project or EpisodeProject.create("fake", str(proj.parent))

    class FakeWs:
        path = proj
        project = fake_project

        @classmethod
        def open(cls, _path):
            return cls()

    class FakeSvc:
        def run(self, **_kwargs):
            return PipelineRunResult(
                last_step="ingest_tracks",
                steps=list(steps or []),
                export_qc=export_qc,
                export_qc_path=proj.parent / "export_qc.json",
            )

    monkeypatch.setattr("podcast_mcp.mcp.tools.pipeline.ProjectWorkspace.open", FakeWs.open)
    monkeypatch.setattr("podcast_mcp.mcp.tools.pipeline.PipelineService", lambda _ws: FakeSvc())
    monkeypatch.setattr("podcast_mcp.services.jobs.manager.ProjectWorkspace.open", FakeWs.open)
    monkeypatch.setattr(
        "podcast_mcp.services.jobs.pipeline_run_job.PipelineService", lambda _ws: FakeSvc()
    )
    monkeypatch.setattr(
        "podcast_mcp.services.pipeline.config.config_store",
        lambda: type(
            "Store",
            (),
            {
                "get": staticmethod(lambda _p: None),
                "peek": staticmethod(lambda _p: None),
                "put": staticmethod(lambda *_a, **_k: None),
            },
        )(),
    )


def test_pipeline_run_uses_studio_job_lock(tmp_path, monkeypatch) -> None:
    from podcast_mcp.mcp.tools import pipeline as mcp_pipeline
    from podcast_mcp.services.jobs import shared_job_manager

    proj = tmp_path / "ep.json"
    proj.write_text("{}")
    _patch_fake_pipeline(monkeypatch, proj, {"ok": True, "issues": [], "warnings": []})

    mgr = shared_job_manager(reset=True)
    busy = Job(
        id="busy",
        project_path=str(proj),
        from_step=None,
        only_step=None,
        status="running",
        kind="pipeline",
    )
    mgr._job = busy
    with pytest.raises(RuntimeError, match="still running"):
        mcp_pipeline.pipeline_run(str(proj), only_step="ingest_tracks", use_working_set=False)

    mgr._job = None
    out = mcp_pipeline.pipeline_run(str(proj), only_step="ingest_tracks", use_working_set=False)
    assert "ingest_tracks" in out
    assert "Export QC: ok (0 issues), 0 warnings" in out
    shared_job_manager(reset=True)


def test_pipeline_run_studio_job_reports_failed_export_qc(tmp_path, monkeypatch) -> None:
    from podcast_mcp.mcp.tools import pipeline as mcp_pipeline

    proj = tmp_path / "ep.json"
    proj.write_text("{}")
    _patch_fake_pipeline(
        monkeypatch, proj, {"ok": False, "issues": ["bad thing"], "warnings": ["w"]}
    )

    def _no_direct_run(_ws):
        raise AssertionError("pipeline_run must go through the Studio job manager")

    monkeypatch.setattr("podcast_mcp.mcp.tools.pipeline.PipelineService", _no_direct_run)
    mgr = shared_job_manager(reset=True)
    try:
        out = mcp_pipeline.pipeline_run(str(proj), only_step="ingest_tracks", use_working_set=False)
        assert mgr._job is not None
        assert mgr._job.result == {
            "export_qc": {"ok": False, "issues": ["bad thing"], "warnings": ["w"]},
            "export_qc_path": str(proj.parent / "export_qc.json"),
        }
    finally:
        shared_job_manager(reset=True)
    lines = out.splitlines()
    assert lines[0] == "Completed through ingest_tracks"
    assert lines[1] == f"Export QC: FAILED (1 issue), 1 warning ({proj.parent / 'export_qc.json'})"
    assert lines[2] == "  - bad thing"


def test_pipeline_run_studio_job_reports_each_step_summary(tmp_path, monkeypatch) -> None:
    from podcast_mcp.mcp.tools import pipeline as mcp_pipeline
    from podcast_mcp.models import PipelineStepLog

    proj = tmp_path / "ep.json"
    proj.write_text("{}")
    note = "2 tracks ingested; clock drift not corrected: guest (g.wav)"
    steps = [PipelineStepLog(step="ingest_tracks", started_at="t0", message=note)]
    _patch_fake_pipeline(monkeypatch, proj, None, steps=steps)
    shared_job_manager(reset=True)
    try:
        out = mcp_pipeline.pipeline_run(str(proj), only_step="ingest_tracks", use_working_set=False)
    finally:
        shared_job_manager(reset=True)
    assert out.splitlines() == [
        "Completed through ingest_tracks",
        f"  ok    ingest_tracks: {note}",
    ]


_DRIFT_NOTE = "offset 4.5 s; clock drift not corrected: guest (g.wav)"
_LONG_REFUSAL = (
    "Re-transcribe would replace edited transcripts for "
    + ", ".join(f"track {n}" for n in range(40))
    + ". Run attended, or use Re-transcribe in Studio."
)


def _stops_after_align(monkeypatch, stop: BaseException) -> None:
    """A Studio pipeline that finishes align with a note, starts export, then stops."""

    class StoppingSvc:
        def run(self, *, progress, **_kwargs):
            progress.message("pipeline", "Running align_tracks")
            progress.update(
                "pipeline", 1, total=2, message=f"Completed align_tracks: {_DRIFT_NOTE}"
            )
            progress.message("pipeline", "Running export_deliverables")
            raise stop

    monkeypatch.setattr(
        "podcast_mcp.services.jobs.pipeline_run_job.PipelineService", lambda _ws: StoppingSvc()
    )


@pytest.mark.parametrize(
    ("stop", "code", "first"),
    [
        (RuntimeError("encoder crashed"), "pipeline_failed", "encoder crashed"),
        (CancelledProgress("Pipeline cancelled"), "pipeline_cancelled", "cancelled"),
    ],
    ids=["failed", "cancelled"],
)
def test_pipeline_run_studio_job_error_lists_the_steps_it_finished(
    tmp_path, monkeypatch, stop, code, first
) -> None:
    from podcast_mcp.mcp.tools import pipeline as mcp_pipeline

    proj = tmp_path / "ep.json"
    proj.write_text("{}")
    _patch_fake_pipeline(monkeypatch, proj, None)
    _stops_after_align(monkeypatch, stop)
    shared_job_manager(reset=True)
    try:
        with pytest.raises(mcp_pipeline.PipelineRunError) as raised:
            mcp_pipeline.pipeline_run(str(proj), only_step="ingest_tracks", use_working_set=False)
    finally:
        shared_job_manager(reset=True)
    assert raised.value.code == code
    lines = str(raised.value).splitlines()
    assert first in lines[0].lower()
    assert lines[1:] == ["Finished before it stopped:", f"  ok    align_tracks: {_DRIFT_NOTE}"]


@pytest.mark.parametrize(
    ("stop", "code", "first"),
    [
        (
            RuntimeError('Traceback (most recent call last):\n  File "/opt/host/secret.py"'),
            "pipeline_failed",
            "Pipeline failed",
        ),
        (
            CodedValueError(
                "Re-transcribe would replace edits", code="transcript_overwrite_refused"
            ),
            "transcript_overwrite_refused",
            "Re-transcribe would replace edits",
        ),
        (
            CodedValueError(_LONG_REFUSAL, code="transcript_overwrite_refused"),
            "transcript_overwrite_refused",
            _LONG_REFUSAL,
        ),
        (
            CodedValueError(
                "Model failed to load (/opt/host/models/x.onnx): bad graph\nUse the default model.",
                code="stem_missing",
            ),
            "stem_missing",
            "Model failed to load: bad graph",
        ),
    ],
    ids=[
        "traceback_stays_out",
        "coded_failure_keeps_its_code",
        "long_coded_failure_stays_whole",
        "coded_failure_loses_host_paths",
    ],
)
def test_a_failed_pipeline_run_error_line_and_code(
    tmp_path, monkeypatch, stop, code, first
) -> None:
    from podcast_mcp.mcp.tools import pipeline as mcp_pipeline

    proj = tmp_path / "ep.json"
    proj.write_text("{}")
    _patch_fake_pipeline(monkeypatch, proj, None)
    _stops_after_align(monkeypatch, stop)
    shared_job_manager(reset=True)
    try:
        with pytest.raises(mcp_pipeline.PipelineRunError) as raised:
            mcp_pipeline.pipeline_run(str(proj), only_step="ingest_tracks", use_working_set=False)
    finally:
        shared_job_manager(reset=True)
    assert raised.value.code == code
    text = str(raised.value)
    assert text.splitlines()[0] == first
    assert "secret.py" not in text and "Traceback" not in text and "/opt/host" not in text
    assert f"  ok    align_tracks: {_DRIFT_NOTE}" in text


def test_a_long_coded_failure_stays_short_in_the_job_snapshot(tmp_path, monkeypatch) -> None:
    from podcast_mcp.mcp.tools import pipeline as mcp_pipeline

    proj = tmp_path / "ep.json"
    proj.write_text("{}")
    _patch_fake_pipeline(monkeypatch, proj, None)
    _stops_after_align(
        monkeypatch, CodedValueError(_LONG_REFUSAL, code="transcript_overwrite_refused")
    )
    mgr = shared_job_manager(reset=True)
    try:
        with pytest.raises(mcp_pipeline.PipelineRunError):
            mcp_pipeline.pipeline_run(str(proj), only_step="ingest_tracks", use_working_set=False)
        assert mgr._job is not None
        snap = mgr._job.snapshot()
    finally:
        shared_job_manager(reset=True)
    assert "error_detail" not in snap
    assert len(snap["error"]) <= 200 < len(_LONG_REFUSAL)
    assert len(snap["message"]) <= 200


def test_a_cancel_request_during_the_run_lists_the_steps_it_finished(tmp_path, monkeypatch) -> None:
    from podcast_mcp.mcp.tools import pipeline as mcp_pipeline
    from podcast_mcp.services.pipeline import PipelineRunResult

    proj = tmp_path / "ep.json"
    proj.write_text("{}")
    _patch_fake_pipeline(monkeypatch, proj, None)

    class CancelledMidRun:
        def run(self, *, progress, **_kwargs):
            progress.message("pipeline", "Running align_tracks")
            progress.update(
                "pipeline", 1, total=2, message=f"Completed align_tracks: {_DRIFT_NOTE}"
            )
            progress.message("pipeline", "Running export_deliverables")
            assert shared_job_manager().cancel() is not None
            return PipelineRunResult(last_step="align_tracks", steps=[])

    monkeypatch.setattr(
        "podcast_mcp.services.jobs.pipeline_run_job.PipelineService", lambda _ws: CancelledMidRun()
    )
    shared_job_manager(reset=True)
    try:
        with pytest.raises(mcp_pipeline.PipelineRunError) as raised:
            mcp_pipeline.pipeline_run(str(proj), only_step="ingest_tracks", use_working_set=False)
    finally:
        shared_job_manager(reset=True)
    assert raised.value.code == "pipeline_cancelled"
    lines = str(raised.value).splitlines()
    assert lines[1:] == ["Finished before it stopped:", f"  ok    align_tracks: {_DRIFT_NOTE}"]


@pytest.mark.asyncio
async def test_a_failed_pipeline_run_reaches_the_mcp_client_with_its_finished_steps(
    tmp_path, monkeypatch
) -> None:
    from mcp.client import Client

    from podcast_mcp.mcp import server as mcp_server

    proj = tmp_path / "ep.json"
    proj.write_text("{}")
    direct = EpisodeProject.create("fake", str(tmp_path))
    direct.meta.agent_review = "off"
    _patch_fake_pipeline(monkeypatch, proj, None, direct)
    _stops_after_align(monkeypatch, RuntimeError("encoder crashed"))
    shared_job_manager(reset=True)
    try:
        async with Client(mcp_server.mcp) as client:
            result = await client.call_tool(
                "pipeline_run",
                {"project_path": str(proj), "only_step": "ingest_tracks", "use_working_set": False},
            )
    finally:
        shared_job_manager(reset=True)
    assert result.is_error
    assert result.structured_content["error_code"] == "pipeline_failed"
    text = result.content[0].text
    assert "encoder crashed" in text
    assert f"  ok    align_tracks: {_DRIFT_NOTE}" in text


def test_pipeline_run_studio_job_appends_stale_notice(tmp_path, monkeypatch) -> None:
    from podcast_mcp.mcp.tools import pipeline as mcp_pipeline

    proj = tmp_path / "ep.json"
    proj.write_text("{}")
    old = EpisodeProject(meta=ProjectMeta(name="old", workspace_dir=str(tmp_path)))
    _patch_fake_pipeline(monkeypatch, proj, {"ok": True, "issues": [], "warnings": []}, old)
    monkeypatch.setattr(
        "podcast_mcp.services.pipeline.service.stale_stream_files",
        lambda _project: [StaleStreamFile("raw/x.mkv", ("a",), 2, 1)],
    )
    shared_job_manager(reset=True)
    try:
        out = mcp_pipeline.pipeline_run(str(proj), only_step="ingest_tracks", use_working_set=False)
    finally:
        shared_job_manager(reset=True)
    last = out.splitlines()[-1]
    assert last.startswith("Stale audio streams")
    assert "raw/x.mkv" in last


def test_pipeline_run_wrap_does_not_create_agent_job() -> None:
    mgr = JobManager()
    sink = AgentJobFanInReporter(mgr)
    sink.start("pipeline_run", "pipeline_run")
    sink.update("pipeline_run", 1, message="Running ingest")
    sink._on_lazy_timer()
    assert sink._job is None
    assert mgr._catalog._agent_live == {}
    sink.end("pipeline_run")


def test_wait_timeout_and_sse_helpers() -> None:
    from podcast_mcp.services.jobs import studio_job_manager
    from podcast_mcp.services.jobs.job import _token_looks_like_abs_path, short_fail_message

    assert _token_looks_like_abs_path(".,;") is False
    assert short_fail_message(r"C:\host\secret\episode.sharecut", phase="align") == "align"
    studio_job_manager()

    mgr = JobManager()
    live = Job(
        id="wait-me",
        project_path="/tmp/p.json",
        from_step=None,
        only_step=None,
        status="running",
    )
    with pytest.raises(TimeoutError, match="wait-me"):
        mgr.wait(live, timeout=0.01)
    live.status = "ok"
    assert mgr.wait(live) is live

    job = mgr.adopt_agent_job(tool_id="t", label="T", claim="c-end")
    with JobEventTap(job.id) as tap:
        mgr.complete_agent_job(job, status="ok", message="done")
        assert tap.drain()[-1]["type"] == "done"


def test_agent_finalize_closes_reporter_if_complete_raises(monkeypatch) -> None:
    mgr = JobManager()
    sink = AgentJobFanInReporter(mgr)
    sink.start("wrap", "wrap")
    sink.message("wrap", "working")
    reporter = sink._job_reporter
    assert reporter is not None

    def _boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("complete failed")

    monkeypatch.setattr(mgr, "complete_agent_job", _boom)
    with pytest.raises(RuntimeError, match="complete failed"):
        sink.end("wrap", message="done")
    assert reporter._closed
    assert sink._job_reporter is None

    mgr2 = JobManager()
    closed_fan = AgentJobFanInReporter(mgr2)
    closed_fan.start("late", "late")
    closed_fan.message("late", "go")
    closed_fan.end("late")
    closed_fan.update("late", 1, message="after-close")
    closed_fan.message("late", "after-msg")
    closed_fan.heartbeat("late")
