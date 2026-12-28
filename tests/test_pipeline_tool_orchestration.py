"""Focused tests for ``podcast_mcp.services.pipeline.tool_orchestration`` (#7018, Part of #6492)."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

import podcast_mcp.services.jobs as jobs_facade
import podcast_mcp.services.pipeline.tool_orchestration as tool_orchestration
from podcast_mcp.mcp.tools import pipeline as mcp_pipeline
from podcast_mcp.models import EpisodeProject, Track, TrackRole
from podcast_mcp.models.actor import DEFAULT_AGENT_SLUG, HostAgent, acting_as
from podcast_mcp.models.agent_policy import AgentReview
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import FEED_NOT_WRITTEN
from podcast_mcp.services.jobs import StepTiming
from podcast_mcp.services.pipeline import (
    ExportCancellationResult,
    HostCommandPayload,
    OnnxOverrideUnsupportedError,
    PipelineRunError,
    PipelineRunHooks,
    PipelineRunOutcome,
    PipelineRunRequest,
    PipelineRunResult,
    StudioHeldJobSummary,
    StudioPipelineRunSummary,
    cancel_studio_export,
    config_store,
    execute_studio_pipeline_run,
    last_studio_pipeline_run,
    list_studio_held_runs,
    orchestrate_export_audio,
    orchestrate_pipeline_run,
    orchestrate_render_final,
    prepare_agent_run_configs,
    update_working_pipeline_config,
)
from podcast_mcp.util.coded_error import CodedPermissionError
from podcast_mcp.util.model_missing import ModelMissing


def _make_ws(tmp_path: Path, *, agent_review: AgentReview = "off") -> ProjectWorkspace:
    proj_dir = tmp_path / "ep"
    proj_dir.mkdir(parents=True, exist_ok=True)
    project = EpisodeProject.create("Test Ep", str(proj_dir))
    project.meta.agent_review = agent_review
    project.tracks = [Track(id="host", label="Host", role=TrackRole.DIALOGUE)]
    path = proj_dir / "ep.podcast"
    with write_grant(WriteGrantKind.DISPATCHER):
        ProjectWorkspace(project=project, path=path).save()
    return ProjectWorkspace.open(path)


def test_prepare_agent_run_configs_uses_working_set_and_refuses_held_unattended(
    tmp_path: Path,
) -> None:
    ws = _make_ws(tmp_path, agent_review="off")
    store = config_store()
    store.put(
        ws.path,
        config={"mix": {"target_lufs": -14.0}},
        enabled_steps=["ingest_tracks", "transcribe_tracks"],
    )
    working = store.get(ws.path)
    prepared = prepare_agent_run_configs(
        ws,
        working,
        PipelineRunRequest(force_transcribe=True),
    )
    assert prepared.staged is not None
    assert prepared.staged["mix"]["target_lufs"] == -14.0
    assert prepared.skip_steps is not None
    assert "export_deliverables" in prepared.skip_steps
    assert prepared.run_config is not None
    assert prepared.run_config["transcribe"]["overwrite"] is True

    held_ws = _make_ws(tmp_path / "held", agent_review="required")
    with (
        acting_as(HostAgent(DEFAULT_AGENT_SLUG, "test")),
        pytest.raises(CodedPermissionError) as exc_info,
    ):
        prepare_agent_run_configs(held_ws, None, PipelineRunRequest(unattended=True))
    assert exc_info.value.code == "actor_not_permitted"


def test_studio_job_summaries_dedupe_and_normalize_stopped_storage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(jobs_facade, "studio_job_manager", lambda: None)
    assert last_studio_pipeline_run("/tmp/ep.podcast") is None
    assert list_studio_held_runs("/tmp/ep.podcast") == []

    fake_manager = SimpleNamespace(
        status=lambda _path: {
            "jobs": [
                {
                    "item_id": "item-1",
                    "kind": "storage_sync",
                    "status": "ok",
                    "error": None,
                    "error_code": None,
                    "result": {"stopped_for_recording": True},
                },
                {
                    "item_id": "item-1",
                    "kind": "storage_sync",
                    "status": "error",
                    "error": "older",
                    "error_code": "old",
                    "result": {},
                },
                {
                    "item_id": "item-2",
                    "kind": "pipeline",
                    "status": "error",
                    "error": "boom",
                    "error_code": "pipeline_failed",
                    "steps": [{"name": "ingest_tracks", "status": "ok"}],
                },
            ]
        }
    )
    monkeypatch.setattr(jobs_facade, "studio_job_manager", lambda: fake_manager)

    last = last_studio_pipeline_run("/tmp/ep.podcast")
    assert last == StudioPipelineRunSummary(
        item_id="item-2",
        status="error",
        error="boom",
        error_code="pipeline_failed",
        steps=[{"name": "ingest_tracks", "status": "ok"}],
    )
    held = list_studio_held_runs("/tmp/ep.podcast")
    assert held == [
        StudioHeldJobSummary(
            item_id="item-1",
            kind="storage_sync",
            status="stopped",
            error=None,
            error_code="stopped_for_recording",
            result={"stopped_for_recording": True},
        ),
        StudioHeldJobSummary(
            item_id="item-2",
            kind="pipeline",
            status="error",
            error="boom",
            error_code="pipeline_failed",
            result=None,
        ),
    ]
    formatted = mcp_pipeline._format_held_runs("/tmp/ep.podcast")
    assert "result" in formatted[0]
    assert "result" not in formatted[1]


@pytest.mark.parametrize(
    ("status", "error_model", "error_code", "expected_exc"),
    [
        (
            "error",
            {
                "id": "whisper",
                "model": "base.en",
                "label": "Whisper base",
                "purpose": "transcription",
                "size": "140 MB",
                "size_bytes": 140_000_000,
                "command": "podcast bootstrap",
                "state": "missing",
            },
            None,
            ModelMissing,
        ),
        ("error", None, OnnxOverrideUnsupportedError.code, OnnxOverrideUnsupportedError),
        ("error", None, "custom_fail", PipelineRunError),
        ("cancelled", None, None, PipelineRunError),
    ],
)
def test_execute_studio_pipeline_run_maps_errors_and_cancellation(
    tmp_path: Path,
    status: str,
    error_model: dict[str, str] | None,
    error_code: str | None,
    expected_exc: type[Exception],
) -> None:
    ws = _make_ws(tmp_path)
    fake_job = SimpleNamespace(
        _lock=threading.Lock(),
        status=status,
        message="Pipeline cancelled",
        steps=[StepTiming(name="ingest_tracks", started_at=0.0, status="ok", summary="2 tracks")],
        error="raw error",
        error_code=error_code,
        error_model=error_model,
        error_detail="detail error",
    )
    fake_jobs: Any = SimpleNamespace(
        start=lambda *_a, **_k: fake_job,
        wait=lambda _job: None,
    )
    with pytest.raises(expected_exc) as exc_info:
        execute_studio_pipeline_run(
            fake_jobs,
            ws,
            from_step=None,
            only_step=None,
            skip_steps=None,
            unattended=False,
            run_config=None,
            hooks=PipelineRunHooks(
                ensure_override_supported=lambda *_a, **_k: None,
                ensure_whisper=lambda *_a, **_k: None,
                ensure_word_aligner=lambda *_a, **_k: None,
            ),
        )
    if expected_exc is PipelineRunError:
        assert "ok    ingest_tracks: 2 tracks" in str(exc_info.value)


def test_orchestrate_pipeline_run_direct_and_update_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _make_ws(tmp_path)
    monkeypatch.setattr(jobs_facade, "studio_job_manager", lambda: None)

    fake_service = MagicMock()
    fake_service.run.return_value = PipelineRunResult(
        last_step="ingest_tracks",
        steps=[],
    )

    def fake_cls(_ws: ProjectWorkspace) -> Any:
        return fake_service

    outcome = orchestrate_pipeline_run(
        ws,
        PipelineRunRequest(only_step="ingest_tracks"),
        hooks=PipelineRunHooks(pipeline_service_cls=fake_cls),
    )
    assert isinstance(outcome, PipelineRunOutcome)
    assert outcome.held_payload is None
    assert outcome.text is not None
    assert outcome.text.startswith("Completed through ingest_tracks")

    updated = update_working_pipeline_config(ws, enabled_steps=["ingest_tracks"])
    assert updated["enabled_steps"] == ["ingest_tracks"]


def test_orchestrate_pipeline_run_holds_for_host_without_mutating_config_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held_ws = _make_ws(tmp_path / "held_run", agent_review="required")
    store = config_store()
    store.put(held_ws.path, config={"mix": {"duck_db": -12.0}})
    before = store.get(held_ws.path)
    put_calls: list[Any] = []
    monkeypatch.setattr(store, "put", lambda *a, **k: put_calls.append((a, k)))
    held_calls: list[Any] = []

    def _fake_hold(project_path: Path | str, planned: Any) -> HostCommandPayload:
        held_calls.append((project_path, planned))
        return HostCommandPayload({"status": "pending_host_approval", "item_id": "item-9"})

    monkeypatch.setattr(tool_orchestration, "hold_agent_pipeline_run", _fake_hold)
    with acting_as(HostAgent(DEFAULT_AGENT_SLUG, "test")):
        outcome = orchestrate_pipeline_run(
            held_ws,
            PipelineRunRequest(only_step="ingest_tracks", config={"mix": {"duck_db": -18.0}}),
        )
    assert outcome == PipelineRunOutcome(
        held_payload={"status": "pending_host_approval", "item_id": "item-9"}
    )
    assert len(held_calls) == 1
    assert put_calls == []
    assert store.peek(held_ws.path) == before


def test_render_export_and_cancel_orchestration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _make_ws(tmp_path, agent_review="off")
    service = MagicMock()
    service.ws = ws
    service.export_audio.return_value = SimpleNamespace(job_result=lambda: {"files": ["a.mp3"]})
    payload = orchestrate_export_audio(ws, service).payload
    assert payload == {"files": ["a.mp3"]}

    held_ws = _make_ws(tmp_path / "held", agent_review="required")
    held_service = MagicMock()
    held_service.ws = held_ws
    held_service.export_audio.return_value = SimpleNamespace(
        job_result=lambda: {"files": ["b.mp3"]}
    )
    with acting_as(HostAgent(DEFAULT_AGENT_SLUG, "test")):
        held_payload = orchestrate_export_audio(held_ws, held_service).payload
        assert held_payload == {"files": ["b.mp3"], "feed": FEED_NOT_WRITTEN}

        held_service.render_final.return_value = Path("/tmp/final.wav")
        final_outcome = orchestrate_render_final(held_ws, held_service)
        assert final_outcome.path == Path("/tmp/final.wav")
        assert final_outcome.feed_note == FEED_NOT_WRITTEN

    monkeypatch.setattr(tool_orchestration, "export_in_progress", lambda _p: False)
    idle = cancel_studio_export(ws, jobs=None)
    assert idle == ExportCancellationResult(
        cancelled=False, status="idle", project_path=str(ws.path)
    )

    fake_jobs: Any = SimpleNamespace(cancel_export=lambda _p: SimpleNamespace(id="job-9"))
    cancelled = cancel_studio_export(ws, jobs=fake_jobs)
    assert cancelled == ExportCancellationResult(
        cancelled=True, job_id="job-9", project_path=str(ws.path)
    )
    assert json.loads(mcp_pipeline.cancel_export_tool(str(ws.path)))["status"] == "idle"
