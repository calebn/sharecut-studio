from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.models import PipelineRun, PipelineStepLog, load_project, save_project
from podcast_mcp.pipeline import steps as pipeline_steps
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.pipeline.service import PipelineRunner
from source_review_helpers import finite_primary_recording


def _stub_run(steps: list[PipelineStepLog]) -> PipelineRun:
    return PipelineRun(id="run1", started_at=datetime.now(UTC).isoformat(), steps=steps)


def _patch_runner(monkeypatch, run: PipelineRun) -> None:
    monkeypatch.setattr(PipelineRunner, "run", lambda self, project, **kwargs: run)


def test_export_ran_with_failing_qc_gives_not_ok(minimal_project: Path, monkeypatch) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    project = load_project(minimal_project)
    qc_path = pipeline_steps.export_qc_path(project)
    qc_path.write_text(
        json.dumps({"ok": False, "issues": ["bad thing"], "warnings": []}), encoding="utf-8"
    )
    run = _stub_run([PipelineStepLog(step="export_deliverables", started_at="t", status="ok")])
    _patch_runner(monkeypatch, run)

    from podcast_mcp.services.pipeline import PipelineService

    result = PipelineService(ws).run(only_step="export_deliverables")

    assert result.ok is False
    assert result.export_qc == {"ok": False, "issues": ["bad thing"], "warnings": []}
    assert result.export_qc_path == qc_path


def test_no_export_step_ignores_stale_failing_file(minimal_project: Path, monkeypatch) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    project = load_project(minimal_project)
    qc_path = pipeline_steps.export_qc_path(project)
    qc_path.write_text(
        json.dumps({"ok": False, "issues": ["stale"], "warnings": []}), encoding="utf-8"
    )
    run = _stub_run([PipelineStepLog(step="ingest_tracks", started_at="t", status="ok")])
    _patch_runner(monkeypatch, run)

    from podcast_mcp.services.pipeline import PipelineService

    result = PipelineService(ws).run(only_step="ingest_tracks")

    assert result.export_qc is None
    assert result.ok is True


def test_corrupt_qc_file_gives_not_ok_unreadable(minimal_project: Path, monkeypatch) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    project = load_project(minimal_project)
    qc_path = pipeline_steps.export_qc_path(project)
    qc_path.write_text("not json", encoding="utf-8")
    run = _stub_run([PipelineStepLog(step="export_deliverables", started_at="t", status="ok")])
    _patch_runner(monkeypatch, run)

    from podcast_mcp.services.pipeline import PipelineService

    result = PipelineService(ws).run(only_step="export_deliverables")

    assert result.ok is False
    assert result.export_qc is not None
    assert "unreadable" in result.export_qc["issues"][0]


def test_missing_qc_file_after_export_gives_not_ok(minimal_project: Path, monkeypatch) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    project = load_project(minimal_project)
    qc_path = pipeline_steps.export_qc_path(project)
    qc_path.unlink(missing_ok=True)
    run = _stub_run([PipelineStepLog(step="export_deliverables", started_at="t", status="ok")])
    _patch_runner(monkeypatch, run)

    from podcast_mcp.services.pipeline import PipelineService

    result = PipelineService(ws).run(only_step="export_deliverables")

    assert result.ok is False
    assert result.export_qc == {
        "ok": False,
        "issues": ["export_qc.json missing after export"],
        "warnings": [],
    }
    assert result.export_qc_path == qc_path


def test_ok_qc_gives_ok_true(minimal_project: Path, monkeypatch) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    project = load_project(minimal_project)
    qc_path = pipeline_steps.export_qc_path(project)
    qc_path.write_text(json.dumps({"ok": True, "issues": [], "warnings": []}), encoding="utf-8")
    run = _stub_run([PipelineStepLog(step="export_deliverables", started_at="t", status="ok")])
    _patch_runner(monkeypatch, run)

    from podcast_mcp.services.pipeline import PipelineService

    result = PipelineService(ws).run(only_step="export_deliverables")

    assert result.ok is True
    assert result.export_qc == {"ok": True, "issues": [], "warnings": []}


def test_write_export_qc_writes_atomically(minimal_project: Path, monkeypatch) -> None:
    import podcast_mcp.util.atomic_json as atomic_json
    from podcast_mcp.config.defaults import load_defaults

    project = load_project(minimal_project)
    calls: list[Path] = []
    real = atomic_json.write_json_atomic

    def spy(path, payload, **kwargs):
        calls.append(path)
        return real(path, payload, **kwargs)

    monkeypatch.setattr(atomic_json, "write_json_atomic", spy)
    qc = pipeline_steps.write_export_qc(project, defaults=load_defaults())
    assert calls == [pipeline_steps.export_qc_path(project)]
    assert pipeline_steps.read_export_qc(project) == qc


def test_format_export_qc_lines_and_job_result(tmp_path: Path) -> None:
    from podcast_mcp.services.pipeline import PipelineRunResult, format_export_qc_lines

    assert format_export_qc_lines(None, None) == []
    res = PipelineRunResult(
        last_step="export_deliverables",
        steps=[],
        export_qc={"ok": False, "issues": ["bad"], "warnings": ["w"], "timebase": {"x": 1}},
        export_qc_path=tmp_path / "export_qc.json",
    )
    assert res.qc_report_lines() == [
        f"Export QC: FAILED (1 issue), 1 warning ({tmp_path / 'export_qc.json'})",
        "  - bad",
    ]
    assert res.job_result() == {
        "export_qc": {"ok": False, "issues": ["bad"], "warnings": ["w"]},
        "export_qc_path": str(tmp_path / "export_qc.json"),
    }
    assert PipelineRunResult(last_step="x", steps=[]).job_result() is None
    assert (
        format_export_qc_lines({"ok": False, "issues": ["a", "b"], "warnings": []}, "qc.json")[0]
        == "Export QC: FAILED (2 issues), 0 warnings (qc.json)"
    )


def _propose_pending_edit(monkeypatch, *, fail_after: bool = False) -> None:
    """Stub the runner so a step proposes one pending edit and saves, as Find hits does."""
    from podcast_mcp.edits.transcript_cuts import append_remove_decision

    def run(self, project, *, on_step_complete=None, **_kwargs):
        append_remove_decision(
            project, "host", 1.0, 1.5, reason="find-hits-proof", defaults=load_defaults()
        )
        if on_step_complete is not None:
            on_step_complete("analyze_fillers_pauses")
        if fail_after:
            raise RuntimeError("later step failed")
        return _stub_run([PipelineStepLog(step="analyze_fillers_pauses", started_at="t")])

    monkeypatch.setattr(PipelineRunner, "run", run)


def _drain_document_events(queue, loop, *, count: int, timeout_s: float = 2.0) -> list[dict]:
    import asyncio

    async def collect() -> list[dict]:
        return [await asyncio.wait_for(queue.get(), timeout_s) for _ in range(count)]

    return loop.run_until_complete(collect())


def test_preview_refresh_pushes_fresh_mix_to_document_subscribers(
    minimal_project: Path,
) -> None:
    import asyncio

    from podcast_mcp.engines.play_audit import premix_is_stale
    from podcast_mcp.services.document import EpisodeService
    from podcast_mcp.services.document_sync import document_hub_key
    from podcast_mcp.services.pipeline import PipelineService
    from podcast_mcp.services.session_sync.hub import get_hub

    project = load_project(minimal_project)
    finite_primary_recording(project, 2)
    save_project(project, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    pipeline = PipelineService(ws)
    assert pipeline.render_preview()["ok"] is True
    EpisodeService(ws).set_track_volume("host", -3.0)
    assert premix_is_stale(ws.project, ws.effective_config()) is True

    key = document_hub_key(ws.project)
    loop = asyncio.new_event_loop()
    queue = get_hub().subscribe(key, loop)
    try:
        assert pipeline.render_preview()["ok"] is True
        assert premix_is_stale(ws.project, ws.effective_config()) is False
        event = _drain_document_events(queue, loop, count=1)[0]
    finally:
        get_hub().unsubscribe(key, queue)
        loop.close()

    assert event["type"] == "Applied"
    assert event["command"]["type"] == "SystemMutation"
    assert event["snapshot"]["project"]["render_status"]["premix"]["is_stale"] is False


def _pending_edits_after(events: list[dict]) -> list[dict]:
    pending: list[dict] = []
    for event in events:
        snap = event["snapshot"]
        if "project" in snap:
            pending = list(snap["project"]["pending_edits"])
            continue
        for op in snap.get("delta", {}).get("operations", []):
            if op["section"] != "pending_edits":
                continue
            if op["type"] == "replace":
                pending = list(op["value"])
            elif op["type"] == "rows":
                for splice in reversed(op["splices"]):
                    idx = splice["index"]
                    pending[idx : idx + splice["delete"]] = list(splice["insert"])
                for upd in op["updates"]:
                    row = dict(pending[upd["index"]])
                    for key in upd.get("unset", ()):
                        row.pop(key, None)
                    row.update(upd.get("set", {}))
                    pending[upd["index"]] = row
    return pending


def test_run_pushes_proposed_pending_edits_to_document_subscribers(
    minimal_project: Path, monkeypatch
) -> None:
    import asyncio

    from podcast_mcp.services.document_sync import document_hub_key
    from podcast_mcp.services.pipeline import PipelineService
    from podcast_mcp.services.session_sync.hub import get_hub

    _propose_pending_edit(monkeypatch)
    project = load_project(minimal_project)
    finite_primary_recording(project, 2)
    save_project(project, minimal_project)
    key = document_hub_key(load_project(minimal_project))
    loop = asyncio.new_event_loop()
    queue = get_hub().subscribe(key, loop)
    try:
        PipelineService(ProjectWorkspace.open(minimal_project)).run(
            only_step="analyze_fillers_pauses"
        )
        events = _drain_document_events(queue, loop, count=3)
    finally:
        get_hub().unsubscribe(key, queue)
        loop.close()

    assert all(e["type"] == "Applied" for e in events)
    assert all(e["command"]["type"] == "SystemMutation" for e in events)
    pending = _pending_edits_after(events)
    assert [p["reason"] for p in pending] == ["find-hits-proof"]


def test_failed_run_still_pushes_the_steps_that_saved(minimal_project: Path, monkeypatch) -> None:
    import asyncio

    import pytest

    from podcast_mcp.services.document_sync import document_hub_key
    from podcast_mcp.services.pipeline import PipelineService
    from podcast_mcp.services.session_sync.hub import get_hub

    _propose_pending_edit(monkeypatch, fail_after=True)
    project = load_project(minimal_project)
    finite_primary_recording(project, 2)
    save_project(project, minimal_project)
    key = document_hub_key(load_project(minimal_project))
    loop = asyncio.new_event_loop()
    queue = get_hub().subscribe(key, loop)
    try:
        with pytest.raises(RuntimeError, match="later step failed"):
            PipelineService(ProjectWorkspace.open(minimal_project)).run(
                only_step="analyze_fillers_pauses"
            )
        events = _drain_document_events(queue, loop, count=2)
    finally:
        get_hub().unsubscribe(key, queue)
        loop.close()

    assert all(e["command"]["type"] == "SystemMutation" for e in events)
    assert [p["reason"] for p in _pending_edits_after(events)] == ["find-hits-proof"]
