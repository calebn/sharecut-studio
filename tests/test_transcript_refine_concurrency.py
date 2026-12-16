"""Transcript-refine writes share the document mutation lock."""

from __future__ import annotations

import threading

from actors import HOST_PERSON
from podcast_mcp.edits.review_gate import ShareSource
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.guest_transcript_ops import guest_refine_waive
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.media.transcript_refine import TranscriptRefineService


def test_waive_does_not_overwrite_interleaved_document_command(
    minimal_project, monkeypatch
) -> None:
    """A stale waiver workspace cannot save over a command submitted mid-waive."""
    waiver = TranscriptRefineService(ProjectWorkspace.open(minimal_project))
    documents = DocumentSyncService.open(minimal_project)
    reloaded = threading.Event()
    command_started = threading.Event()
    release_waiver = threading.Event()
    failures: list[Exception] = []
    original_waive = REFINE_GATE.mark_waived

    def pause_in_waive(*args, **kwargs):
        reloaded.set()
        assert release_waiver.wait(timeout=2)
        return original_waive(*args, **kwargs)

    monkeypatch.setattr(REFINE_GATE, "mark_waived", pause_in_waive)

    original_submit = documents.submit

    def tracked_submit(*args, **kwargs):
        command_started.set()
        return original_submit(*args, **kwargs)

    monkeypatch.setattr(documents, "submit", tracked_submit)

    def run_waive() -> None:
        try:
            waiver.waive(reason="reviewed", source="user")
        except Exception as exc:
            failures.append(exc)

    def submit_comment() -> None:
        try:
            documents.submit(
                DocumentCommand(
                    type="AddComment",
                    payload={"body": "keep this", "author": "viewer", "timeline_start": 1.0},
                    client_id="viewer",
                    role="viewer",
                    client_seq=1,
                ),
                actor=HOST_PERSON,
            )
        except Exception as exc:
            failures.append(exc)

    waive_thread = threading.Thread(target=run_waive)
    waive_thread.start()
    assert reloaded.wait(timeout=2)

    command_thread = threading.Thread(target=submit_comment)
    command_thread.start()
    assert command_started.wait(timeout=2)
    command_thread.join(timeout=0.2)
    assert command_thread.is_alive()
    release_waiver.set()
    waive_thread.join(timeout=2)
    command_thread.join(timeout=2)

    assert not waive_thread.is_alive()
    assert not command_thread.is_alive()
    assert not failures
    comments = DocumentSyncService.open(minimal_project).comments_snapshot()["comments"]
    assert [comment["body"] for comment in comments] == ["keep this"]


def test_waive_if_needed_does_not_overwrite_concurrent_mark_done(
    minimal_project, monkeypatch
) -> None:
    """If another writer clears the gate while waive waits on the lock, waive writes nothing."""
    marker = TranscriptRefineService(ProjectWorkspace.open(minimal_project))
    waiver_ws = ProjectWorkspace.open(minimal_project)
    waiver = TranscriptRefineService(waiver_ws)
    marker_locked = threading.Event()
    waive_waiting = threading.Event()
    release_marker = threading.Event()
    waive_writes: list[str] = []
    waive_result: list[dict] = []
    failures: list[Exception] = []

    original_mark_done = REFINE_GATE.mark_done
    original_mark_waived = REFINE_GATE.mark_waived
    original_transaction = waiver_ws.transaction

    def pause_in_mark_done(*args, **kwargs):
        marker_locked.set()
        assert release_marker.wait(timeout=2)
        return original_mark_done(*args, **kwargs)

    def record_waive(*args, **kwargs):
        waive_writes.append("waived")
        return original_mark_waived(*args, **kwargs)

    def tracked_transaction(*args, **kwargs):
        waive_waiting.set()
        return original_transaction(*args, **kwargs)

    monkeypatch.setattr(REFINE_GATE, "mark_done", pause_in_mark_done)
    monkeypatch.setattr(REFINE_GATE, "mark_waived", record_waive)
    monkeypatch.setattr(waiver_ws, "transaction", tracked_transaction)

    def run_mark_done() -> None:
        try:
            marker.mark_checked(notes="checked", source="user")
        except Exception as exc:
            failures.append(exc)

    def run_waive() -> None:
        try:
            waive_result.append(
                dict(waiver.waive_if_needed(reason="cut anyway", source=ShareSource("share:ed1")))
            )
        except Exception as exc:
            failures.append(exc)

    marker_thread = threading.Thread(target=run_mark_done)
    marker_thread.start()
    assert marker_locked.wait(timeout=2)

    waive_thread = threading.Thread(target=run_waive)
    waive_thread.start()
    assert waive_waiting.wait(timeout=2)
    waive_thread.join(timeout=0.2)
    assert waive_thread.is_alive()

    release_marker.set()
    marker_thread.join(timeout=2)
    waive_thread.join(timeout=2)

    assert not marker_thread.is_alive()
    assert not waive_thread.is_alive()
    assert not failures
    assert not waive_writes
    assert len(waive_result) == 1
    assert waive_result[0]["status"] == "done"
    assert waive_result[0]["clear"] is True

    persisted = TranscriptRefineService(ProjectWorkspace.open(minimal_project)).gate_status()
    assert persisted["status"] == "done"
    assert persisted["clear"] is True

    guest_view = guest_refine_waive(
        ProjectWorkspace.open(minimal_project), ShareSource("share:ed2"), reason="late waive"
    )
    assert guest_view["status"] == "done"
    assert guest_view["clear"] is True
    assert not waive_writes
