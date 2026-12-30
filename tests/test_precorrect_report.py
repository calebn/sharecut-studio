from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp.tools.transcript import precorrect_report_tool, precorrect_transcript_tool
from podcast_mcp.models import (
    EpisodeProject,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.project.precorrect_report import (
    precorrect_report_path,
    precorrect_report_reference,
)
from podcast_mcp.project.store import ProjectStore, WriteGrantKind, write_grant
from podcast_mcp.project.transcript_context import ReplacementRule, TranscriptContext
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import DocumentSyncService, submit_host_history_command
from podcast_mcp.services.media import TranscriptPrecorrectService
from podcast_mcp.util.coded_error import CodedValueError


def prepare(path: Path) -> TranscriptPrecorrectService:
    project = load_project(path)
    project.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="teh", start=0, end=0.2)])
    ]
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project, path)
    service = TranscriptPrecorrectService(ProjectWorkspace.open(path))
    service.set_context(TranscriptContext(replacements=[ReplacementRule("teh", "the", "word")]))
    return service


def correction_rows(path: Path) -> list[dict]:
    """The journal without the word-list change ``prepare`` makes."""
    rows = DocumentSyncService.open(path).store.commands_after(0)
    return [row for row in rows if row["type"] == "PrecorrectTranscript"]


def words(path: Path) -> list[str]:
    return [word.text for word in load_project(path).transcripts[0].words]


def test_named_correction_report_survives_restart_undo_redo_and_next_report(
    minimal_project: Path,
) -> None:
    svc = prepare(minimal_project)
    source = minimal_project.parent / "raw" / "host.wav"
    original_audio = sha256(source.read_bytes()).digest()
    dry = svc.precorrect(dry_run=True)
    assert dry["report"]["dry_run"] is True
    assert words(minimal_project) == ["teh"]
    first = svc.precorrect(dry_run=False)
    command_id = first["command_id"]
    ref = precorrect_report_reference(command_id)
    assert words(minimal_project) == ["the"]
    assert first["report"]["glossary"]["count"] == 1
    sync = DocumentSyncService.open(minimal_project)
    rows = correction_rows(minimal_project)
    assert len(rows) == 1 and rows[0]["payload"] == {"result": ref}
    assert sync.ws.project.history.entries[-1].params["command_id"] == command_id
    assert set(rows[0]["payload"]["result"]) == {"report_id", "report_version"}
    submit_host_history_command(minimal_project, "UndoHistory", {}, unguarded=True)
    assert words(minimal_project) == ["teh"]
    assert (
        TranscriptPrecorrectService(ProjectWorkspace.open(minimal_project)).report(command_id)
        == first
    )
    submit_host_history_command(minimal_project, "RedoHistory", {}, unguarded=True)
    assert words(minimal_project) == ["the"]
    assert (
        TranscriptPrecorrectService(ProjectWorkspace.open(minimal_project)).report(command_id)
        == first
    )
    second = svc.precorrect(dry_run=False)
    assert second["report_id"] != first["report_id"]
    assert svc.report(command_id) == first
    assert sha256(source.read_bytes()).digest() == original_audio


def test_report_unavailable_retry_does_not_rerun_the_edit(
    minimal_project: Path,
) -> None:
    service = prepare(minimal_project)
    first = service.precorrect(dry_run=False)
    command_id = first["command_id"]
    artifact = precorrect_report_path(service.ws.project, command_id)
    original = artifact.read_bytes()
    artifact.write_text("{broken", encoding="utf-8")
    sync = DocumentSyncService.open(minimal_project)
    before = sync.store.commands_after(0)
    head = sync.ws.project.history.head_id()
    assert (
        json.loads(precorrect_report_tool(str(minimal_project), command_id))["report_status"]
        == "unavailable"
    )
    artifact.unlink()
    assert service.report(command_id)["report_status"] == "unavailable"
    artifact.write_bytes(original)
    assert service.report(command_id) == first
    sync = DocumentSyncService.open(minimal_project)
    assert sync.store.commands_after(0) == before
    assert sync.ws.project.history.head_id() == head
    assert words(minimal_project) == ["the"]


def test_uncommitted_edit_does_not_publish_its_staged_report(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = prepare(minimal_project)
    command_id = ""

    def fail(_store: ProjectStore, project: EpisodeProject) -> Path:
        nonlocal command_id
        saved = project.document_sync.last_command
        assert saved is not None
        command_id = saved.command_id
        assert precorrect_report_path(project, command_id).is_file()
        raise RuntimeError("simulated interruption before project commit")

    with monkeypatch.context() as patch:
        patch.setattr(ProjectStore, "commit", fail)
        with pytest.raises(RuntimeError, match="simulated interruption"):
            service.precorrect(dry_run=False)
    assert words(minimal_project) == ["teh"]
    with pytest.raises(CodedValueError, match="Correction report not found"):
        service.report(command_id)
    assert correction_rows(minimal_project) == []


def test_recovery_journals_reference_without_reading_or_rerunning_report(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = prepare(minimal_project)

    def fail(*_args, **_kwargs):
        raise RuntimeError("simulated interruption before journal append")

    with monkeypatch.context() as patch:
        patch.setattr(DocumentSyncService, "_append_and_publish", fail)
        with pytest.raises(RuntimeError, match="simulated interruption"):
            service.precorrect(dry_run=False)
    assert words(minimal_project) == ["the"]
    saved = load_project(minimal_project).document_sync.last_command
    assert saved is not None
    command_id = saved.command_id
    assert service.report(command_id)["report_status"] == "available"
    precorrect_report_path(service.ws.project, command_id).unlink()
    # A normal next edit repairs the absent journal row. It must not need the report.
    submit_host_history_command(minimal_project, "UndoHistory", {}, unguarded=True)
    rows = correction_rows(minimal_project)
    assert rows[0]["command_id"] == command_id
    assert rows[0]["payload"] == {"result": precorrect_report_reference(command_id)}
    assert service.report(command_id)["report_status"] == "unavailable"
    assert words(minimal_project) == ["teh"]


def test_cli_mcp_and_host_http_read_same_full_report(minimal_project: Path) -> None:
    prepare(minimal_project)
    result = json.loads(precorrect_transcript_tool(str(minimal_project), dry_run=False))
    command_id = result["command_id"]
    cli = CliRunner().invoke(
        app,
        [
            "transcript",
            "precorrect-report",
            "--project",
            str(minimal_project),
            "--command-id",
            command_id,
        ],
    )
    assert cli.exit_code == 0, cli.output
    assert json.loads(cli.output) == result
    client = TestClient(create_app(served_project=minimal_project))
    reply = client.get(
        "/api/transcript/precorrect/report",
        params={"path": str(minimal_project), "command_id": command_id},
    )
    assert reply.status_code == 200, reply.text
    assert reply.json() == result
