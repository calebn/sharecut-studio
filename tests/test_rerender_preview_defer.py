from __future__ import annotations

from unittest.mock import MagicMock, patch

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.reconciliation_state import (
    audio_state_fingerprint,
    mark_reconciliation_fresh,
    reconciliation_is_stale,
)
from podcast_mcp.models import Clip, EpisodeProject, MediaAsset, Track, TrackRole
from podcast_mcp.project.store import WriteGrantKind, write_grant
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

    def fake_schedule(path, fingerprint):
        scheduled.append((path, fingerprint, render_lock_held(ws.project)))

    monkeypatch.setattr(svc_module, "rerender_preview", fake_rerender)
    monkeypatch.setattr(svc_module, "reconcile_in_background", fake_schedule)
    monkeypatch.setattr("podcast_mcp.services.document_sync.after_agent_mutation", lambda _ws: None)
    return PipelineService(ws), ws, rerender_kwargs, scheduled


def test_service_schedules_the_reconcile_after_the_render_lock_is_released_when_deferred_and_ok(
    minimal_project, monkeypatch
) -> None:
    service, ws, rerender_kwargs, scheduled = _service(
        minimal_project,
        monkeypatch,
        {"ok": True, "path": "p", "reconciliation_deferred": True, "reconcile_fingerprint": "fp"},
    )

    with write_grant(WriteGrantKind.LEGACY_PIPELINE_RUN):
        service.render_preview(defer_reconcile=True)

    assert rerender_kwargs[0]["defer_reconcile"] is True
    assert scheduled == [(ws.path, "fp", False)]


def test_service_does_not_schedule_when_the_render_is_not_ok(minimal_project, monkeypatch) -> None:
    service, _ws, _kwargs, scheduled = _service(
        minimal_project,
        monkeypatch,
        {"ok": False, "path": None, "reconciliation_deferred": True, "reconcile_fingerprint": "fp"},
    )

    with write_grant(WriteGrantKind.LEGACY_PIPELINE_RUN):
        service.render_preview(defer_reconcile=True)

    assert scheduled == []


def test_service_does_not_schedule_when_nothing_was_deferred(minimal_project, monkeypatch) -> None:
    service, _ws, rerender_kwargs, scheduled = _service(
        minimal_project, monkeypatch, {"ok": True, "path": "p"}
    )

    with write_grant(WriteGrantKind.LEGACY_PIPELINE_RUN):
        service.render_preview()

    assert rerender_kwargs[0]["defer_reconcile"] is False
    assert scheduled == []


def test_service_starts_the_reconcile_only_after_the_jobs_own_notification(
    minimal_project, monkeypatch
) -> None:
    service, _ws, _kwargs, _scheduled = _service(
        minimal_project,
        monkeypatch,
        {"ok": True, "path": "p", "reconciliation_deferred": True, "reconcile_fingerprint": "fp"},
    )
    from podcast_mcp.services.pipeline import service as svc_module

    order: list[str] = []
    monkeypatch.setattr(
        "podcast_mcp.services.document_sync.after_agent_mutation",
        lambda _ws: order.append("notified"),
    )
    monkeypatch.setattr(
        svc_module, "reconcile_in_background", lambda *_a: order.append("reconcile-started")
    )

    with write_grant(WriteGrantKind.LEGACY_PIPELINE_RUN):
        service.render_preview(defer_reconcile=True)

    assert order == ["notified", "reconcile-started"]
