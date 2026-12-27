"""Tests for DocumentSyncService.submit_system and migrated system writers (#3115)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from actors import HOST_PERSON
from podcast_mcp.models import (
    EpisodeProject,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.project.history.rollback import RollbackOutcome
from podcast_mcp.project.store import (
    ProjectStore,
    WriteGrantKind,
    reset_write_counts_for_tests,
    write_counts,
    write_grant,
    write_guard_mode,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.frozen_view import frozen_guest_event
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_document_event
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.document.align_accept import AlignAcceptService
from podcast_mcp.services.document_sync import (
    SYSTEM_MUTATION,
    DocumentCommand,
    DocumentSyncService,
    SystemHistorySpec,
    document_db_path,
    document_hub_key,
    submit_system_mutation,
)
from podcast_mcp.services.media.transcript_refine import (
    TranscriptChangedSinceReviewError,
    TranscriptRefineService,
)
from podcast_mcp.services.session_sync import cross_process_command, get_hub


def _seed_words(project_path: Path) -> None:
    proj = load_project(project_path)
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.0, end=0.2),
                TranscriptWord(text="world", start=0.3, end=0.5),
            ],
        )
    ]
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(proj, project_path)
    reset_write_counts_for_tests()


def test_submit_system_mutate_grants_journals_and_audits(minimal_project: Path) -> None:
    assert write_guard_mode() == "strict"
    ws = ProjectWorkspace.open(minimal_project)
    reset_write_counts_for_tests()

    returned = submit_system_mutation(
        ws,
        "rename episode",
        lambda p: (setattr(p.meta, "name", "Renamed"), p.meta.name)[1],
        mode="mutate",
        client_id="system:test",
        author="SysWorker",
        projection="full",
        history=SystemHistorySpec(
            before="before rename",
            after="after rename",
            operation="system_rename",
            params={"to": "Renamed"},
        ),
    )

    assert returned == "Renamed"
    assert write_counts() == {"dispatcher": 1}
    assert load_project(minimal_project).meta.name == "Renamed"

    svc = DocumentSyncService.open(minimal_project)
    row = svc.store.command_at(1)
    assert row is not None
    assert row["type"] == SYSTEM_MUTATION
    assert row["client_id"] == "system:test"
    assert row["role"] == "agent"
    assert row["client_seq"] == -1
    assert row["payload"] == {"label": "rename episode", "projection": "full"}

    audit = row["audit"]
    assert audit["actor_kind"] == "system"
    assert audit["actor_author"] == "SysWorker"
    assert audit["outcome"] == "applied"
    assert audit["file_before"] is not None
    assert audit["file_after"] is not None
    assert audit["file_after"] != audit["file_before"]

    persisted_audit = svc.store.audit_at(1)
    assert persisted_audit is not None
    assert persisted_audit.to_wire() == audit

    saved_cmd = load_project(minimal_project).document_sync.last_command
    assert saved_cmd is not None
    assert saved_cmd.command_id == row["command_id"]
    assert saved_cmd.type == SYSTEM_MUTATION

    # cross_process_command selects SystemMutation because Actor.system uses role="agent".
    picked = cross_process_command(svc.store, [1])
    assert picked is not None
    assert picked["command_id"] == row["command_id"]


def test_document_sync_service_submit_system_save_mode(minimal_project: Path) -> None:
    svc = DocumentSyncService.open(minimal_project)
    entries_before = len(svc.ws.project.history.entries)
    reset_write_counts_for_tests()

    value = svc.submit_system(
        "save meta",
        lambda p: (setattr(p.meta, "name", "Saved"), "ok")[1],
        mode="save",
        client_id="system:meta",
    )

    assert value == "ok"
    assert write_counts() == {"dispatcher": 1}
    reloaded = load_project(minimal_project)
    assert reloaded.meta.name == "Saved"
    assert len(reloaded.history.entries) == entries_before
    row = svc.store.command_at(1)
    assert row is not None
    assert row["type"] == SYSTEM_MUTATION
    assert row["audit"]["actor_kind"] == "system"
    assert row["audit"]["outcome"] == "applied"


def test_submit_system_save_merged_merges_concurrent_command_without_conflict(
    minimal_project: Path,
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    ws.checkpoint()

    # Concurrent document command writes to disk and updates document_sync.last_command.
    concurrent = DocumentSyncService.open(minimal_project).submit(
        DocumentCommand(
            type="AddComment",
            payload={"body": "from peer", "author": "Host", "timeline_start": 1.0},
            client_id="tab-1",
            role="viewer",
            client_seq=1,
        ),
        actor=HOST_PERSON,
    )
    assert concurrent["ok"] is True
    reset_write_counts_for_tests()

    # Pre-mutate in memory before calling submit_system_mutation to ensure mode="save_merged"
    # does not overwrite unsaved checkpointed state or conflict on document_sync.last_command.
    ws.project.meta.name = "Merged Title"

    result = submit_system_mutation(
        ws,
        "land pipeline step",
        lambda p: p.meta.name,
        mode="save_merged",
        client_id="system:pipeline",
        history=SystemHistorySpec(after="after pipeline step"),
    )

    assert result == "Merged Title"
    assert write_counts() == {"dispatcher": 1}

    reloaded = load_project(minimal_project)
    assert reloaded.meta.name == "Merged Title"
    assert [c.body for c in reloaded.review.comments] == ["from peer"]
    assert reloaded.document_sync.last_command is not None
    assert reloaded.document_sync.last_command.type == SYSTEM_MUTATION

    svc = DocumentSyncService.open(minimal_project)
    row = svc.store.command_at(2)
    assert row is not None
    assert row["type"] == SYSTEM_MUTATION
    assert row["client_id"] == "system:pipeline"
    assert row["audit"]["actor_kind"] == "system"
    assert row["audit"]["file_before"] is not None
    assert row["audit"]["file_after"] is not None
    assert row["audit"]["file_after"] != row["audit"]["file_before"]


def test_submit_system_save_skip_if_unchanged_noops_and_discards_empty_journal(
    minimal_project: Path,
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    db_path = document_db_path(ws.project)
    assert not db_path.exists()
    reset_write_counts_for_tests()

    out = submit_system_mutation(
        ws,
        "noop save",
        lambda _p: "untouched",
        mode="save",
        skip_if_unchanged=True,
    )

    assert out == "untouched"
    assert write_counts() == {}
    assert not db_path.exists()
    assert not db_path.parent.exists()
    assert ws.project.document_sync.last_command is None

    # Now mutate once so document.db exists, then verify a second no-op preserves it without new rows.
    changed = submit_system_mutation(
        ws,
        "real save",
        lambda p: (setattr(p.meta, "name", "Changed"), "saved")[1],
        mode="save",
        skip_if_unchanged=True,
    )
    assert changed == "saved"
    assert write_counts() == {"dispatcher": 1}
    assert db_path.is_file()
    last_before = ws.project.document_sync.last_command
    assert last_before is not None

    reset_write_counts_for_tests()
    again = submit_system_mutation(
        ws,
        "noop after existing journal",
        lambda _p: "still-untouched",
        mode="save",
        skip_if_unchanged=True,
    )
    assert again == "still-untouched"
    assert write_counts() == {}
    assert ws.project.document_sync.last_command == last_before
    svc = DocumentSyncService.open(minimal_project)
    assert len(svc.store.commands_after(0)) == 1


def test_submit_system_mutate_failure_invokes_on_failure_and_restores_last_command(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    db_path = document_db_path(ws.project)
    outcomes: list[RollbackOutcome] = []

    def fail_commit(_self: ProjectStore, _project: EpisodeProject) -> Path:
        raise RuntimeError("boom commit")

    monkeypatch.setattr(ProjectStore, "commit", fail_commit)

    with pytest.raises(RuntimeError, match="boom commit"):
        submit_system_mutation(
            ws,
            "failing mutate",
            lambda p: setattr(p.meta, "name", "Never"),
            mode="mutate",
            history=SystemHistorySpec(on_failure=outcomes.append),
        )

    assert outcomes == [RollbackOutcome.RESTORED]
    assert ws.project.document_sync.last_command is None
    assert not db_path.exists()
    assert load_project(minimal_project).meta.name != "Never"


def test_submit_system_crash_after_commit_reconciles_on_next_submit(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    original_commit = ProjectStore.commit

    def fail_after_commit(self: ProjectStore, project: EpisodeProject) -> Path:
        original_commit(self, project)
        raise RuntimeError("post-commit fault")

    monkeypatch.setattr(ProjectStore, "commit", fail_after_commit)

    with pytest.raises(RuntimeError, match="post-commit fault"):
        submit_system_mutation(
            ws,
            "committed before crash",
            lambda p: setattr(p.meta, "name", "Committed"),
            mode="save",
            client_id="system:crash",
        )

    monkeypatch.setattr(ProjectStore, "commit", original_commit)
    saved = load_project(minimal_project)
    assert saved.meta.name == "Committed"
    assert saved.document_sync.last_command is not None
    recovered_id = saved.document_sync.last_command.command_id

    svc = DocumentSyncService.open(minimal_project)
    reply = svc.submit(
        DocumentCommand(
            type="AddComment",
            payload={"body": "after crash", "author": "Host", "timeline_start": 0.5},
            client_id="tab-1",
            role="viewer",
            client_seq=1,
        ),
        actor=HOST_PERSON,
    )
    assert reply["server_seq"] == 2
    recovered = svc.store.command_at(1)
    assert recovered is not None
    assert recovered["command_id"] == recovered_id
    assert recovered["type"] == SYSTEM_MUTATION
    assert recovered["client_id"] == "system:crash"


def test_submit_system_mutate_undo_restores_editable_state_and_keeps_last_command(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    before_editable = ws.project.model_dump(mode="json", exclude={"history", "document_sync"})

    submit_system_mutation(
        ws,
        "rename episode",
        lambda p: setattr(p.meta, "name", "Mutated Title"),
        mode="mutate",
        client_id="system:undo-check",
    )
    saved_after_mutate = load_project(minimal_project).document_sync.last_command
    assert saved_after_mutate is not None
    assert saved_after_mutate.type == SYSTEM_MUTATION

    with write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ws).undo()
    ws.reload()
    assert (
        ws.project.model_dump(mode="json", exclude={"history", "document_sync"}) == before_editable
    )
    # document_sync is crash-recovery journal state outside ProjectStateSnapshot (#575).
    assert ws.project.document_sync.last_command == saved_after_mutate

    # A crash right after commit in mode="mutate" still leaves last_command on disk for recovery.
    original_commit = ProjectStore.commit

    def fail_after_commit(self: ProjectStore, project: EpisodeProject) -> Path:
        original_commit(self, project)
        raise RuntimeError("mutate post-commit fault")

    monkeypatch.setattr(ProjectStore, "commit", fail_after_commit)
    with pytest.raises(RuntimeError, match="mutate post-commit fault"):
        submit_system_mutation(
            ws,
            "mutate crash after commit",
            lambda p: setattr(p.meta, "name", "Mutate Committed"),
            mode="mutate",
            client_id="system:mutate-crash",
        )

    monkeypatch.setattr(ProjectStore, "commit", original_commit)
    crashed = load_project(minimal_project)
    assert crashed.meta.name == "Mutate Committed"
    assert crashed.document_sync.last_command is not None
    recovered_id = crashed.document_sync.last_command.command_id

    svc = DocumentSyncService.open(minimal_project)
    reply = svc.submit(
        DocumentCommand(
            type="AddComment",
            payload={"body": "after mutate crash", "author": "Host", "timeline_start": 0.5},
            client_id="tab-1",
            role="viewer",
            client_seq=1,
        ),
        actor=HOST_PERSON,
    )
    assert reply["server_seq"] == 3
    recovered = svc.store.command_at(2)
    assert recovered is not None
    assert recovered["command_id"] == recovered_id
    assert recovered["type"] == SYSTEM_MUTATION
    assert recovered["client_id"] == "system:mutate-crash"


def test_submit_system_skips_snapshot_without_listeners_and_publishes_to_subscriber(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    get_hub().clear_for_tests()
    snapshot_calls: list[str] = []
    original_snapshot = DocumentSyncService.document_snapshot

    def spy_snapshot(self: DocumentSyncService, *, projection: str = "shell") -> dict[str, Any]:
        snapshot_calls.append(projection)
        return original_snapshot(self, projection=projection)

    monkeypatch.setattr(DocumentSyncService, "document_snapshot", spy_snapshot)

    ws = ProjectWorkspace.open(minimal_project)
    submit_system_mutation(
        ws,
        "no listeners",
        lambda p: setattr(p.meta, "name", "Quiet"),
        mode="save",
    )
    assert snapshot_calls == []

    async def _run_with_listener() -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        key = document_hub_key(ws.project)
        queue = get_hub().subscribe(key, loop)
        try:
            submit_system_mutation(
                ws,
                "with listener",
                lambda p: setattr(p.meta, "name", "Live"),
                mode="save",
                client_id="system:ws",
                author="Watcher",
                projection="shell",
            )
            return await asyncio.wait_for(queue.get(), timeout=2.0)
        finally:
            get_hub().unsubscribe(key, queue)

    event = asyncio.run(_run_with_listener())
    assert snapshot_calls == ["shell"]
    assert event["type"] == "Applied"
    assert event["plane"] == "document"
    assert event["command"]["type"] == SYSTEM_MUTATION
    assert event["command"]["client_id"] == "system:ws"
    assert event["command"]["audit"]["actor_kind"] == "system"
    assert event["command"]["audit"]["actor_author"] == "Watcher"
    assert event["snapshot"]["file_before"] is not None
    assert "project" in event["snapshot"]

    guest_event = sanitize_guest_document_event(event)
    assert guest_event["command"] == {"type": SYSTEM_MUTATION}
    assert "Watcher" not in str(guest_event)

    frozen_event = frozen_guest_event(event)
    assert frozen_event["server_seq"] == event["server_seq"]
    assert "project" not in frozen_event["snapshot"]
    assert "patch" not in frozen_event["snapshot"]


def test_transcript_refine_service_uses_dispatcher_and_keeps_lock_order(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_words(minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    svc = TranscriptRefineService(ws)

    # Stale expected_fingerprint refuses without writing sidecar, project, or empty document.db.
    with pytest.raises(TranscriptChangedSinceReviewError):
        svc.mark_done(expected_fingerprint="wrong-fp")
    assert write_counts() == {}
    assert not document_db_path(ws.project).exists()

    # Verify single top-level ws.transaction() (no outer transaction inverting lock order).
    tx_depths: list[int] = []
    original_mark_done = svc.gate.mark_done

    def observe_depth(*args: Any, **kwargs: Any) -> dict[str, Any]:
        tx_depths.append(ws._transaction_depth)
        return original_mark_done(*args, **kwargs)

    monkeypatch.setattr(svc.gate, "mark_done", observe_depth)
    fp = svc.status()["fingerprint"]
    done = svc.mark_done(notes="checked", source="user", expected_fingerprint=fp)
    assert done["status"] == "done"
    assert tx_depths == [1]
    assert write_counts() == {"dispatcher": 1}

    # Repeat mark_checked while done is a true no-op (no project save, no extra journal row).
    reset_write_counts_for_tests()
    checked = svc.mark_checked(expected_fingerprint=fp)
    assert checked["status"] == "done"
    assert write_counts() == {}

    # Reopen writes once; repeating reopen while pending is a true no-op.
    reopened = svc.reopen(
        expected_status=str(done["status"]),
        expected_updated_at=str(done["updated_at"]),
    )
    assert reopened["status"] == "pending"
    assert write_counts() == {"dispatcher": 1}

    reset_write_counts_for_tests()
    reopened_again = svc.reopen(
        expected_status=str(done["status"]),
        expected_updated_at=str(done["updated_at"]),
    )
    assert reopened_again["status"] == "pending"
    assert write_counts() == {}

    # Inspect journal rows from refine gate.
    doc_svc = DocumentSyncService.open(minimal_project)
    rows = doc_svc.store.commands_after(0)
    assert [row["type"] for row in rows] == [SYSTEM_MUTATION, SYSTEM_MUTATION]
    assert all(row["client_id"] == "system:refine" for row in rows)
    assert all(row["audit"]["actor_kind"] == "system" for row in rows)

    # Non-transactional AlignAcceptService stays sidecar-only (no project commit).
    reset_write_counts_for_tests()
    AlignAcceptService(ws).mark_done(notes="aligned")
    assert write_counts() == {}


def test_review_service_publish_and_set_active_use_dispatcher_under_strict_guard(
    minimal_project: Path, sample_wav: Path
) -> None:
    assert write_guard_mode() == "strict"
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(proj, minimal_project)
    reset_write_counts_for_tests()

    ws = ProjectWorkspace.open(minimal_project)
    review = ReviewService(ws)
    version = review.publish(label="v1 strict")
    assert write_counts() == {"dispatcher": 1}

    reset_write_counts_for_tests()
    cleared = review.set_active(None)
    assert cleared == {"active_version_id": None}
    assert write_counts() == {"dispatcher": 1}

    doc_svc = DocumentSyncService.open(minimal_project)
    rows = doc_svc.store.commands_after(0)
    assert len(rows) == 2
    assert [row["type"] for row in rows] == [SYSTEM_MUTATION, SYSTEM_MUTATION]
    assert [row["client_id"] for row in rows] == ["system:review", "system:review"]
    assert rows[0]["payload"] == {"label": "publish review version", "projection": "full"}
    assert rows[1]["payload"] == {"label": "set active review version", "projection": "full"}
    for row in rows:
        assert row["audit"]["actor_kind"] == "system"
        assert row["audit"]["outcome"] == "applied"
        assert row["audit"]["file_before"] != row["audit"]["file_after"]
    assert version["id"] in [v.id for v in load_project(minimal_project).review.versions]
