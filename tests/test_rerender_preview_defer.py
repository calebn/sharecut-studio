from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.reconciliation_state import (
    audio_state_fingerprint,
    mark_reconciliation_fresh,
    reconciliation_is_stale,
)
from podcast_mcp.models import Clip, EpisodeProject, MediaAsset, Track, TrackRole
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.pipeline.preview import rerender_preview


def _project(tmp_path) -> EpisodeProject:
    proj = EpisodeProject.create("t", str(tmp_path))
    proj.ensure_dirs()
    (proj.artifacts_dir() / "premix.wav").write_bytes(b"x")
    return proj


def _render(proj: EpisodeProject, **kwargs):
    with (
        patch("podcast_mcp.services.pipeline.preview.PipelineRunner") as runner_cls,
        patch("podcast_mcp.services.pipeline.preview.maybe_auto_reconcile") as auto_rec,
    ):
        runner_cls.return_value.run = MagicMock()
        auto_rec.return_value = {"status_updates": 0}
        info = rerender_preview(proj, defaults=load_defaults(), **kwargs)
    return info, auto_rec


def _add_dialogue(proj: EpisodeProject) -> None:
    proj.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=12.0),
        )
    )
    proj.clips.append(
        Clip(id="c_host", track_id="host", source_start=0.0, source_end=12.0, timeline_start=0.0)
    )


def _fresh_then_edited(proj: EpisodeProject) -> None:
    _add_dialogue(proj)
    mark_reconciliation_fresh(proj, defaults=load_defaults())
    assert proj.reconciliation_stale is False
    assert not reconciliation_is_stale(proj, defaults=load_defaults())
    proj.clips[0].fade_in_ms = 250
    assert proj.reconciliation_stale is False
    assert reconciliation_is_stale(proj, defaults=load_defaults())


def test_deferred_render_returns_at_premix_time_and_leaves_reconcile_stale(tmp_path) -> None:
    proj = _project(tmp_path)
    _fresh_then_edited(proj)

    info, auto_rec = _render(proj, defer_reconcile=True)

    auto_rec.assert_not_called()
    assert info["ok"] is True
    assert info["path"] == str(proj.artifacts_dir() / "premix.wav")
    assert info["reconciliation_deferred"] is True
    assert info["reconcile_fingerprint"] == audio_state_fingerprint(proj, defaults=load_defaults())
    assert "reconciliation" not in info
    assert proj.reconciliation_stale is True


def test_deferred_render_with_a_missing_premix_does_not_report_a_deferral(tmp_path) -> None:
    proj = EpisodeProject.create("t", str(tmp_path))
    proj.ensure_dirs()

    info, auto_rec = _render(proj, defer_reconcile=True)

    auto_rec.assert_not_called()
    assert info["ok"] is False
    assert "reconciliation_deferred" not in info
    assert "reconcile_fingerprint" not in info


def test_a_gated_track_reconciles_before_the_gate_even_when_deferring(tmp_path) -> None:
    proj = _project(tmp_path)
    proj.tracks.append(
        Track(id="host", label="Host", role=TrackRole.DIALOGUE, transcript_gate=True)
    )

    info, auto_rec = _render(proj, defer_reconcile=True)

    auto_rec.assert_called_once()
    assert "reconciliation_deferred" not in info
    assert "reconcile_fingerprint" not in info


def test_the_default_render_reconciles_inline(tmp_path) -> None:
    proj = _project(tmp_path)

    info, auto_rec = _render(proj)

    auto_rec.assert_called_once()
    assert "reconciliation_deferred" not in info
    assert info["reconciliation"] == {"status_updates": 0, "stale": False}


def test_a_fresh_project_has_nothing_to_defer(tmp_path) -> None:
    proj = _project(tmp_path)
    mark_reconciliation_fresh(proj, defaults=load_defaults())

    info, auto_rec = _render(proj, defer_reconcile=True)

    auto_rec.assert_not_called()
    assert "reconciliation_deferred" not in info


def _service(minimal_project, monkeypatch, result: dict):
    from pathlib import Path

    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.pipeline import service as svc_module
    from podcast_mcp.services.pipeline.service import PipelineService
    from podcast_mcp.util.project_state import render_lock_held

    ws = ProjectWorkspace.open(Path(minimal_project))
    rerender_kwargs: list[dict] = []
    scheduled: list[tuple] = []

    def fake_rerender(p, **kwargs):
        rerender_kwargs.append(kwargs)
        return dict(result)

    def fake_reserve(path, fingerprint):
        scheduled.append(("reserve", path, fingerprint))
        return True

    def fake_start(path, fingerprint):
        scheduled.append(("start", path, fingerprint, render_lock_held(ws.project)))

    monkeypatch.setattr(svc_module, "rerender_preview", fake_rerender)
    monkeypatch.setattr(svc_module, "reserve_reconcile", fake_reserve)
    monkeypatch.setattr(svc_module, "start_reserved_reconcile", fake_start)
    return PipelineService(ws), ws, rerender_kwargs, scheduled


def test_service_schedules_the_reconcile_after_the_render_lock_is_released_when_deferred_and_ok(
    minimal_project, monkeypatch
) -> None:
    service, ws, rerender_kwargs, scheduled = _service(
        minimal_project,
        monkeypatch,
        {"ok": True, "path": "p", "reconciliation_deferred": True, "reconcile_fingerprint": "fp"},
    )

    service.render_preview(defer_reconcile=True)

    assert rerender_kwargs[0]["defer_reconcile"] is True
    assert scheduled == [("reserve", ws.path, "fp"), ("start", ws.path, "fp", False)]


def test_service_does_not_schedule_when_the_render_is_not_ok(minimal_project, monkeypatch) -> None:
    service, _ws, _kwargs, scheduled = _service(
        minimal_project,
        monkeypatch,
        {"ok": False, "path": None, "reconciliation_deferred": True, "reconcile_fingerprint": "fp"},
    )

    service.render_preview(defer_reconcile=True)

    assert scheduled == []


def test_service_does_not_schedule_when_nothing_was_deferred(minimal_project, monkeypatch) -> None:
    service, _ws, rerender_kwargs, scheduled = _service(
        minimal_project, monkeypatch, {"ok": True, "path": "p"}
    )

    service.render_preview()

    assert rerender_kwargs[0]["defer_reconcile"] is False
    assert scheduled == []


def _deferred_service(minimal_project, monkeypatch):
    return _service(
        minimal_project,
        monkeypatch,
        {"ok": True, "path": "p", "reconciliation_deferred": True, "reconcile_fingerprint": "fp"},
    )


def test_service_reserves_then_pushes_then_starts_the_thread(minimal_project, monkeypatch) -> None:
    service, _ws, _kwargs, scheduled = _deferred_service(minimal_project, monkeypatch)
    real_publish = DocumentSyncService._publish_applied

    def spy_publish(self, *args, **kwargs):
        scheduled.append(("notified",))
        return real_publish(self, *args, **kwargs)

    monkeypatch.setattr(DocumentSyncService, "_publish_applied", spy_publish)

    service.render_preview(defer_reconcile=True)

    assert [item[0] for item in scheduled] == ["reserve", "notified", "start"]


def test_service_still_starts_the_thread_when_the_push_raises(minimal_project, monkeypatch) -> None:
    import pytest

    service, _ws, _kwargs, scheduled = _deferred_service(minimal_project, monkeypatch)

    def boom(self, *_args, **_kwargs):
        raise RuntimeError("push failed")

    monkeypatch.setattr(DocumentSyncService, "_publish_applied", boom)

    with pytest.raises(RuntimeError):
        service.render_preview(defer_reconcile=True)

    assert [item[0] for item in scheduled] == ["reserve", "start"]


def test_service_starts_nothing_when_a_reconcile_already_runs(minimal_project, monkeypatch) -> None:
    from podcast_mcp.services.pipeline import service as svc_module

    service, _ws, _kwargs, scheduled = _deferred_service(minimal_project, monkeypatch)
    monkeypatch.setattr(svc_module, "reserve_reconcile", lambda *_a: False)

    service.render_preview(defer_reconcile=True)

    assert scheduled == []


def test_a_fresh_premix_with_only_the_reconcile_stale_still_defers_and_starts_the_thread(
    tmp_path,
) -> None:
    proj = _project(tmp_path)
    _fresh_then_edited(proj)
    proj.reconciliation_stale = True

    info, auto_rec = _render(proj, defer_reconcile=True)

    auto_rec.assert_not_called()
    assert info["reconciliation_deferred"] is True
    assert info["reconcile_fingerprint"]


def test_the_view_pushed_after_a_deferred_render_reports_the_reconcile_pending(
    minimal_project, monkeypatch
) -> None:
    from pathlib import Path

    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document import EditService
    from podcast_mcp.services.pipeline import reconcile_background as rb
    from podcast_mcp.services.pipeline import service as svc_module
    from podcast_mcp.services.pipeline.service import PipelineService

    ws = ProjectWorkspace.open(Path(minimal_project))
    seen: list[bool] = []
    thread = MagicMock()
    started_during_push: list[int] = []
    monkeypatch.setattr(
        svc_module,
        "rerender_preview",
        lambda _p, **_k: {
            "ok": True,
            "path": "p",
            "reconciliation_deferred": True,
            "reconcile_fingerprint": "fp",
        },
    )
    monkeypatch.setattr(rb, "threading", SimpleNamespace(Thread=thread))

    real_publish = DocumentSyncService._publish_applied

    def spy_publish(self, *args, **kwargs):
        seen.append(EditService(self.ws).render_status()["reconciliation"]["pending"])
        started_during_push.append(thread.call_count)
        return real_publish(self, *args, **kwargs)

    monkeypatch.setattr(DocumentSyncService, "_publish_applied", spy_publish)
    rb._running.clear()
    try:
        PipelineService(ws).render_preview(defer_reconcile=True)
    finally:
        rb._running.clear()

    assert seen == [True]
    assert started_during_push == [0]
    assert thread.call_count == 1


def test_the_policy_reconciles_on_render_only_when_neither_switch_turns_it_off() -> None:
    from podcast_mcp.engines.analysis_policy import AnalysisPolicy

    assert AnalysisPolicy().reconciles_on_render is True
    assert AnalysisPolicy(reconcile_on_render=False).reconciles_on_render is False
    assert AnalysisPolicy(transcript_mode="off").reconciles_on_render is False


def test_post_pipeline_cancel_cooperatively_cancels_running_render_preview(
    minimal_project, monkeypatch
) -> None:
    import threading
    from pathlib import Path

    import pytest

    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.pipeline import runner as runner_module
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.util.project_state import render_lock

    in_assemble = threading.Event()
    release_assemble = threading.Event()
    assemble_calls = 0
    mix_calls = 0

    def fake_assemble(project: EpisodeProject, _defaults: dict) -> str:
        nonlocal assemble_calls
        assemble_calls += 1
        if assemble_calls == 1:
            in_assemble.set()
            assert release_assemble.wait(timeout=5)
        return "assembled"

    def fake_mix(project: EpisodeProject, _defaults: dict) -> str:
        nonlocal mix_calls
        mix_calls += 1
        project.artifacts_dir().mkdir(parents=True, exist_ok=True)
        (project.artifacts_dir() / "premix.wav").write_bytes(b"RIFF")
        return "mixed"

    monkeypatch.setitem(runner_module._STEP_MAP, "assemble_timeline", fake_assemble)
    monkeypatch.setitem(runner_module._STEP_MAP, "mix_with_music", fake_mix)

    app = create_app()
    client = TestClient(app)

    started = client.post("/api/pipeline/render-preview", json={"path": str(minimal_project)})
    assert started.status_code == 200
    job_id = started.json()["job"]["id"]
    assert in_assemble.wait(timeout=5)

    cancelled = client.post("/api/pipeline/cancel", json={"job_id": job_id})
    assert cancelled.status_code == 200
    release_assemble.set()

    job = app.state.jobs.get_job(job_id)
    assert job is not None
    done = app.state.jobs.wait(job, timeout=5.0)
    assert done.status == "cancelled"
    assert done.error is None
    assert done.message == "Render preview cancelled"
    assert mix_calls == 0

    # Project file remains intact and render_lock is released cleanly.
    ws = ProjectWorkspace.open(Path(minimal_project))
    with render_lock(ws.project, timeout=1.0):
        pass

    # A follow-up render_preview runs to completion.
    follow_up = client.post("/api/pipeline/render-preview", json={"path": str(minimal_project)})
    assert follow_up.status_code == 200
    next_job = app.state.jobs.get_job(follow_up.json()["job"]["id"])
    assert next_job is not None
    done_next = app.state.jobs.wait(next_job, timeout=5.0)
    assert done_next.status == "ok"
    assert mix_calls == 1
