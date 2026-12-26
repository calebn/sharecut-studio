"""Tests that all 5 PipelineService project-writer sites route through submit_system (#3115)."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from actors import HOST_PERSON
from podcast_mcp.engines.reconciliation_state import (
    audio_state_fingerprint,
    mark_reconciliation_fresh,
    mark_reconciliation_stale,
)
from podcast_mcp.models import Clip, MediaAsset, PipelineRun, Track, TrackRole
from podcast_mcp.project.store import (
    WriteGrantKind,
    reset_write_counts_for_tests,
    write_counts,
    write_grant,
    write_guard_mode,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import (
    SYSTEM_MUTATION,
    DocumentCommand,
    DocumentSyncService,
    document_hub_key,
)
from podcast_mcp.services.pipeline import service as svc_module
from podcast_mcp.services.pipeline.service import PipelineService
from podcast_mcp.services.session_sync import get_hub


def _add_dialogue(project_path: Path) -> ProjectWorkspace:
    ws = ProjectWorkspace.open(project_path)

    def seed(p: Any) -> None:
        p.tracks.append(
            Track(
                id="host",
                label="Host",
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
            )
        )
        p.clips.append(
            Clip(
                id="c_host",
                track_id="host",
                source_start=0.0,
                source_end=10.0,
                timeline_start=0.0,
            )
        )

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before seed", "after seed", seed)
    reset_write_counts_for_tests()
    return ProjectWorkspace.open(project_path)


def _assert_system_pipeline_rows(project_path: Path, *, before_seq: int) -> list[dict[str, Any]]:
    rows = DocumentSyncService.open(project_path).store.commands_after(before_seq)
    assert rows
    for row in rows:
        assert row["type"] == SYSTEM_MUTATION
        assert row["client_id"] == "system:pipeline"
        assert row["role"] == "agent"
        audit = row["audit"]
        assert audit is not None
        assert audit["actor_kind"] == "system"
        assert audit["outcome"] == "applied"
        assert audit["file_before"] is not None
        assert audit["file_after"] is not None
    return rows


def test_write_grant_kind_drops_legacy_pipeline_run() -> None:
    assert not hasattr(WriteGrantKind, "LEGACY_PIPELINE_RUN")
    assert "legacy_pipeline_run" not in [kind.value for kind in WriteGrantKind]


def test_pipeline_run_journals_system_mutations_and_publishes_to_hub(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert write_guard_mode() == "strict"
    ws = _add_dialogue(minimal_project)
    get_hub().clear_for_tests()

    class _FakeRunner:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def run(self, project: Any, **kwargs: Any) -> PipelineRun:
            project.meta.name = "After Pipeline"
            if (saved := kwargs.get("saved")) is not None:
                saved.persist()
            if (on_step := kwargs.get("on_step_complete")) is not None:
                on_step("analyze_fillers_pauses")
            return PipelineRun(id="run-1", started_at="2026-01-01T00:00:00Z")

    monkeypatch.setattr(svc_module, "PipelineRunner", _FakeRunner)

    async def _run_subscribed() -> list[dict[str, Any]]:
        loop = asyncio.get_running_loop()
        key = document_hub_key(ws.project)
        queue = get_hub().subscribe(key, loop)
        try:
            PipelineService(ws).run(only_step="analyze_fillers_pauses")
            return [await asyncio.wait_for(queue.get(), timeout=2.0) for _ in range(4)]
        finally:
            get_hub().unsubscribe(key, queue)

    events = asyncio.run(_run_subscribed())
    assert write_counts() == {"dispatcher": 4}
    rows = _assert_system_pipeline_rows(minimal_project, before_seq=0)
    assert [row["payload"]["label"] for row in rows] == [
        "before pipeline run",
        "pipeline step",
        "after analyze_fillers_pauses",
        "after pipeline run",
    ]
    assert len(events) == 4
    assert all(event["type"] == "Applied" for event in events)
    assert all(event["command"]["type"] == SYSTEM_MUTATION for event in events)
    assert ProjectWorkspace.open(minimal_project).project.meta.name == "After Pipeline"


def test_set_envelopes_direct_uses_submit_system_and_document_command_keeps_single_row(
    minimal_project: Path,
) -> None:
    assert write_guard_mode() == "strict"
    ws = _add_dialogue(minimal_project)
    get_hub().clear_for_tests()

    async def _run_direct() -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        key = document_hub_key(ws.project)
        queue = get_hub().subscribe(key, loop)
        try:
            counts = PipelineService(ws).set_envelopes(
                {"host": [{"id": "p1", "time": 0.0, "value": 0.5}]},
                operation="set_envelope",
                label="set envelope",
            )
            assert counts == {"host": 1}
            return await asyncio.wait_for(queue.get(), timeout=2.0)
        finally:
            get_hub().unsubscribe(key, queue)

    event = asyncio.run(_run_direct())
    assert write_counts() == {"dispatcher": 1}
    rows = _assert_system_pipeline_rows(minimal_project, before_seq=0)
    assert len(rows) == 1
    assert event["type"] == "Applied"
    assert event["command"]["type"] == SYSTEM_MUTATION

    # Submitting SetEnvelope via the document dispatcher journals exactly one SetEnvelope row
    # without nesting a duplicate SystemMutation or clobbering last_command.
    reset_write_counts_for_tests()
    doc_svc = DocumentSyncService.open(minimal_project)
    reply = doc_svc.submit(
        DocumentCommand(
            type="SetEnvelope",
            payload={
                "track_id": "host",
                "expected_points": [{"id": "p1", "time": 0.0, "value": 0.5}],
                "points": [{"id": "p1", "time": 0.0, "value": 0.8}],
            },
            client_id="tab-1",
            role="editor",
            client_seq=1,
        ),
        actor=HOST_PERSON,
    )
    assert reply["ok"] is True
    assert write_counts() == {"dispatcher": 1}
    after_rows = doc_svc.store.commands_after(1)
    assert [row["type"] for row in after_rows] == ["SetEnvelope"]
    saved_last = ProjectWorkspace.open(minimal_project).project.document_sync.last_command
    assert saved_last is not None
    assert saved_last.type == "SetEnvelope"


def test_render_preview_and_reconcile_after_render_use_submit_system(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert write_guard_mode() == "strict"
    ws = _add_dialogue(minimal_project)
    get_hub().clear_for_tests()

    def fake_rerender(project: Any, **_kwargs: Any) -> dict[str, Any]:
        mark_reconciliation_stale(project)
        return {"ok": True, "path": "premix.wav"}

    monkeypatch.setattr(svc_module, "rerender_preview", fake_rerender)

    async def _run_preview() -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        key = document_hub_key(ws.project)
        queue = get_hub().subscribe(key, loop)
        try:
            info = PipelineService(ws).render_preview(rerender=True)
            assert info["ok"] is True
            return await asyncio.wait_for(queue.get(), timeout=2.0)
        finally:
            get_hub().unsubscribe(key, queue)

    preview_event = asyncio.run(_run_preview())
    assert write_counts() == {"dispatcher": 1}
    assert preview_event["type"] == "Applied"
    assert preview_event["command"]["type"] == SYSTEM_MUTATION
    _assert_system_pipeline_rows(minimal_project, before_seq=0)

    # Reconcile after render also commits under dispatcher and journals a SystemMutation.
    reset_write_counts_for_tests()
    ws = ProjectWorkspace.open(minimal_project)
    fp = audio_state_fingerprint(ws.project, defaults=ws.effective_config())

    def fake_reconcile(project: Any, *, defaults: Any, **_kwargs: Any) -> dict[str, Any]:
        mark_reconciliation_fresh(project, defaults=defaults)
        return {"status_updates": 0}

    monkeypatch.setattr(
        "podcast_mcp.edits.transcript_reconcile.maybe_auto_reconcile", fake_reconcile
    )
    assert PipelineService(ws).reconcile_after_render(fp) is True
    assert write_counts() == {"dispatcher": 1}
    rows = _assert_system_pipeline_rows(minimal_project, before_seq=1)
    assert len(rows) == 1


def test_render_final_and_export_audio_use_submit_system(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert write_guard_mode() == "strict"
    ws = _add_dialogue(minimal_project)
    get_hub().clear_for_tests()

    class _FakeFinalRunner:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def run(self, project: Any, **kwargs: Any) -> PipelineRun:
            project.meta.name = "Final Rendered"
            if (saved := kwargs.get("saved")) is not None:
                saved.persist()
            return PipelineRun(id="run-final", started_at="2026-01-01T00:00:00Z")

    monkeypatch.setattr(svc_module, "PipelineRunner", _FakeFinalRunner)

    async def _run_final() -> list[dict[str, Any]]:
        loop = asyncio.get_running_loop()
        key = document_hub_key(ws.project)
        queue = get_hub().subscribe(key, loop)
        try:
            PipelineService(ws).render_final()
            return [await asyncio.wait_for(queue.get(), timeout=2.0) for _ in range(2)]
        finally:
            get_hub().unsubscribe(key, queue)

    final_events = asyncio.run(_run_final())
    assert write_counts() == {"dispatcher": 2}
    assert len(final_events) == 2
    assert all(event["command"]["type"] == SYSTEM_MUTATION for event in final_events)
    final_rows = _assert_system_pipeline_rows(minimal_project, before_seq=0)
    assert [row["payload"]["label"] for row in final_rows] == ["render final", "render final"]

    # Now exercise export_audio with both persist_project callback and post-lock save.
    reset_write_counts_for_tests()
    ws = ProjectWorkspace.open(minimal_project)
    before_seq = final_rows[-1]["server_seq"]
    mastered = ws.project.artifacts_dir() / "mastered.wav"
    mastered.parent.mkdir(parents=True, exist_ok=True)
    mastered.write_bytes(b"RIFF")

    monkeypatch.setattr(svc_module.pipeline_steps, "ensure_current_master", lambda _p, _d: mastered)
    monkeypatch.setattr(svc_module.pipeline_steps, "read_master_qc", lambda _p: None)

    def fake_export(project: Any, *_args: Any, **kwargs: Any) -> list[Path]:
        project.meta.name = "Exported Episode"
        if (persist_project := kwargs.get("persist_project")) is not None:
            persist_project()
        return [mastered]

    monkeypatch.setattr("podcast_mcp.export.episode.export_episode_deliverables", fake_export)

    async def _run_export() -> list[dict[str, Any]]:
        loop = asyncio.get_running_loop()
        key = document_hub_key(ws.project)
        queue = get_hub().subscribe(key, loop)
        try:
            res = PipelineService(ws).export_audio(formats=[])
            assert res.paths == [mastered]
            return [await asyncio.wait_for(queue.get(), timeout=2.0) for _ in range(2)]
        finally:
            get_hub().unsubscribe(key, queue)

    export_events = asyncio.run(_run_export())
    assert write_counts() == {"dispatcher": 2}
    assert len(export_events) == 2
    assert all(event["command"]["type"] == SYSTEM_MUTATION for event in export_events)
    export_rows = _assert_system_pipeline_rows(minimal_project, before_seq=before_seq)
    assert [row["payload"]["label"] for row in export_rows] == ["export audio", "export audio"]
    assert ProjectWorkspace.open(minimal_project).project.meta.name == "Exported Episode"


def test_pipeline_modules_and_gui_schemas_import_without_starlette() -> None:
    code = (
        "import sys; "
        "sys.modules['starlette'] = None; "
        "import podcast_mcp.gui.schemas; "
        "import podcast_mcp.services.pipeline.service; "
        "import podcast_mcp.services.pipeline.mutation; "
        "print('ok')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ok"
