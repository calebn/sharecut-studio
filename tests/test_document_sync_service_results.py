"""Typed result contracts and wire parity for ``podcast_mcp.services.document_sync.service``."""

from __future__ import annotations

import typing
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

import test_service_result_types as guard
from actors import HOST_PERSON
from podcast_mcp.models import EpisodeProject, ProjectMeta, SavedDocumentCommand, save_project
from podcast_mcp.models.actor import Guest
from podcast_mcp.models.history import StepOwners
from podcast_mcp.services import document_sync as doc_facade
from podcast_mcp.services.collaboration.share_capabilities import (
    GuestView,
    capabilities_for_role,
)
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.document_sync import (
    DocumentAppliedEvent,
    DocumentCommand,
    DocumentCommandSnapshot,
    DocumentCommentsSnapshot,
    DocumentDeltaPayload,
    DocumentDeltaSnapshot,
    DocumentDryRunCommandWire,
    DocumentDryRunReply,
    DocumentFileWire,
    DocumentFullSnapshot,
    DocumentHistoryWire,
    DocumentJournalSnapshot,
    DocumentPatchSnapshot,
    DocumentPollMeta,
    DocumentResyncSnapshot,
    DocumentRetryReply,
    DocumentReviewHeld,
    DocumentReviewResult,
    DocumentSnapshot,
    DocumentSplitOutcome,
    DocumentSplitPiece,
    DocumentSubmitAppliedReply,
    DocumentSubmitResult,
    DocumentSyncService,
    GuestDocumentCommandWire,
    GuestDocumentState,
    GuestDocumentSubmitReply,
    StoredConfirmationAsk,
    document_poll_meta,
    host_document_event,
)
from podcast_mcp.services.document_sync import applied_snapshots as applied_mod
from podcast_mcp.services.document_sync import reply_facts as reply_mod
from podcast_mcp.services.document_sync import service as service_mod
from podcast_mcp.services.document_sync import service_results as results_mod
from podcast_mcp.services.document_sync.guest_deltas import GuestDeltas
from podcast_mcp.services.document_sync.projection_delta import split
from podcast_mcp.services.session_sync import JournalCommandRow
from sync_helpers import _foreign_document_write


def _strict_validate(tp: Any, value: Any) -> Any:
    if hasattr(tp, "__required_keys__"):
        keys = set(value)
        assert tp.__required_keys__ <= keys <= (tp.__required_keys__ | tp.__optional_keys__)
    return TypeAdapter(tp).validate_python(value, strict=True, extra="forbid")


def test_public_service_result_types_exported_from_document_sync_facade() -> None:
    exported = (
        ("DocumentAppliedEvent", DocumentAppliedEvent),
        ("DocumentCommentsSnapshot", DocumentCommentsSnapshot),
        ("DocumentDeltaPayload", DocumentDeltaPayload),
        ("DocumentDeltaSnapshot", DocumentDeltaSnapshot),
        ("DocumentDryRunCommandWire", DocumentDryRunCommandWire),
        ("DocumentDryRunReply", DocumentDryRunReply),
        ("DocumentFileWire", DocumentFileWire),
        ("DocumentFullSnapshot", DocumentFullSnapshot),
        ("DocumentHistoryWire", DocumentHistoryWire),
        ("DocumentJournalSnapshot", DocumentJournalSnapshot),
        ("DocumentPatchSnapshot", DocumentPatchSnapshot),
        ("DocumentPollMeta", DocumentPollMeta),
        ("DocumentResyncSnapshot", DocumentResyncSnapshot),
        ("DocumentRetryReply", DocumentRetryReply),
        ("DocumentReviewHeld", DocumentReviewHeld),
        ("DocumentReviewResult", DocumentReviewResult),
        ("DocumentSplitOutcome", DocumentSplitOutcome),
        ("DocumentSplitPiece", DocumentSplitPiece),
        ("DocumentSubmitAppliedReply", DocumentSubmitAppliedReply),
        ("GuestDocumentCommandWire", GuestDocumentCommandWire),
        ("GuestDocumentState", GuestDocumentState),
        ("GuestDocumentSubmitReply", GuestDocumentSubmitReply),
        ("StoredConfirmationAsk", StoredConfirmationAsk),
    )
    for name, cls in exported:
        assert getattr(doc_facade, name) is cls
        assert getattr(results_mod, name) is cls
        assert name in doc_facade.__all__
        assert doc_facade._MODULE_BY_NAME[name] == "service_results"

    for union_name, union_val in (
        ("DocumentSnapshot", DocumentSnapshot),
        ("DocumentCommandSnapshot", DocumentCommandSnapshot),
        ("DocumentSubmitResult", DocumentSubmitResult),
    ):
        assert getattr(doc_facade, union_name) == union_val
        assert getattr(results_mod, union_name) == union_val
        assert union_name in doc_facade.__all__
        assert doc_facade._MODULE_BY_NAME[union_name] == "service_results"


def test_document_sync_service_has_zero_bare_dict_returns() -> None:
    counts = guard._counts()
    assert "document_sync/service.py" not in counts
    assert "document_sync/service_results.py" not in counts
    assert "document_sync/applied_snapshots.py" not in counts
    assert "document_sync/reply_facts.py" not in counts


def test_typeddict_required_and_optional_keys() -> None:
    assert DocumentFileWire.__required_keys__ == frozenset({"mtime_ns", "size"})
    assert DocumentFileWire.__optional_keys__ == frozenset()

    assert DocumentHistoryWire.__required_keys__ == frozenset(
        {"cursor", "head_id", "edit_head_id", "can_undo", "can_redo", "groups", "snapshots"}
    )
    assert DocumentHistoryWire.__optional_keys__ == frozenset({"entries"})

    assert DocumentJournalSnapshot.__required_keys__ == frozenset({"server_seq"})
    assert DocumentJournalSnapshot.__optional_keys__ == frozenset({"last_command_id", "last_type"})

    assert DocumentPollMeta.__required_keys__ == frozenset({"mtime_ns", "size"})
    assert DocumentPollMeta.__optional_keys__ == frozenset({"server_seq"})

    assert StoredConfirmationAsk.__required_keys__ == frozenset()
    assert StoredConfirmationAsk.__optional_keys__ == frozenset({"needs_confirmation"})

    assert DocumentResyncSnapshot.__required_keys__ == frozenset({"server_seq", "resync"})
    assert DocumentResyncSnapshot.__optional_keys__ == frozenset()

    common_snap = {"server_seq", "comments", "active_version_id", "history", "state_token"}
    assert DocumentCommentsSnapshot.__required_keys__ == frozenset(common_snap)
    assert DocumentCommentsSnapshot.__optional_keys__ == frozenset({"file", "file_before"})

    assert DocumentFullSnapshot.__required_keys__ == frozenset({*common_snap, "project"})
    assert DocumentFullSnapshot.__optional_keys__ == frozenset({"file", "file_before"})

    assert DocumentPatchSnapshot.__required_keys__ == frozenset({*common_snap, "patch"})
    assert DocumentPatchSnapshot.__optional_keys__ == frozenset({"file", "file_before"})

    assert DocumentDeltaPayload.__required_keys__ == frozenset(
        {"base_seq", "base_token", "audience", "projection", "operations"}
    )
    assert DocumentDeltaSnapshot.__required_keys__ == frozenset({"server_seq", "delta"})
    assert DocumentDeltaSnapshot.__optional_keys__ == frozenset(
        {"file", "file_before", "active_version_id", "state_token"}
    )

    assert GuestDocumentState.__required_keys__ == frozenset({"snapshot", "_history_owners"})
    assert DocumentAppliedEvent.__required_keys__ == frozenset(
        {"type", "plane", "command", "snapshot", "server_seq"}
    )
    assert DocumentDryRunReply.__required_keys__ == frozenset(
        {"ok", "type", "command", "server_seq"}
    )
    assert DocumentDryRunReply.__optional_keys__ == frozenset({"dry_run", "restore_conflicts"})
    assert DocumentRetryReply.__required_keys__ == frozenset(
        {"ok", "type", "command", "snapshot", "server_seq", "idempotent"}
    )
    assert DocumentRetryReply.__optional_keys__ == frozenset(
        {"needs_confirmation", "review_result", "split_outcome", "outcome", "proposal_ids"}
    )
    assert DocumentSubmitAppliedReply.__required_keys__ == (
        DocumentAppliedEvent.__required_keys__ | {"ok", "history_head_id"}
    )
    assert DocumentSubmitAppliedReply.__optional_keys__ == frozenset(
        {
            "can_undo",
            "needs_confirmation",
            "restore_conflicts",
            "review_result",
            "split_outcome",
            "guest_step",
            "invalidated_run",
            "outcome",
            "proposal_ids",
        }
    )


def test_document_sync_service_runtime_type_hints() -> None:
    assert typing.get_type_hints(service_mod._file_wire)["return"] == DocumentFileWire | None
    assert typing.get_type_hints(service_mod._history_wire)["return"] is DocumentHistoryWire
    assert (
        typing.get_type_hints(service_mod.existing_document_command)["return"]
        == JournalCommandRow | None
    )
    assert typing.get_type_hints(service_mod._stored_asks)["return"] is StoredConfirmationAsk
    assert typing.get_type_hints(service_mod.dry_run_result)["return"] == Mapping[str, Any] | None
    assert typing.get_type_hints(service_mod._journal_snapshot)["return"] is DocumentJournalSnapshot
    assert (
        typing.get_type_hints(service_mod._empty_journal_snapshot)["return"]
        is DocumentJournalSnapshot
    )
    assert (
        typing.get_type_hints(service_mod.journal_saved_command)["return"]
        == JournalCommandRow | None
    )
    assert typing.get_type_hints(service_mod._projected_state)["return"] == Mapping[str, Any]
    assert (
        typing.get_type_hints(service_mod._delta_snapshot)["return"]
        == DocumentDeltaSnapshot | DocumentResyncSnapshot
    )
    assert typing.get_type_hints(host_document_event)["return"] == Mapping[str, Any]
    assert typing.get_type_hints(applied_mod._projected_state)["return"] == Mapping[str, Any]
    assert (
        typing.get_type_hints(applied_mod._delta_snapshot)["return"]
        == DocumentDeltaSnapshot | DocumentResyncSnapshot
    )
    assert typing.get_type_hints(applied_mod.host_document_event)["return"] == Mapping[str, Any]
    assert typing.get_type_hints(reply_mod._stored_asks)["return"] is StoredConfirmationAsk
    assert (
        typing.get_type_hints(reply_mod.build_dry_run_reply)["return"]
        == DocumentDryRunReply | GuestDocumentSubmitReply
    )
    assert (
        typing.get_type_hints(reply_mod.build_retry_reply)["return"]
        == DocumentRetryReply | GuestDocumentSubmitReply
    )
    assert (
        typing.get_type_hints(reply_mod.build_applied_reply)["return"]
        == DocumentSubmitAppliedReply | GuestDocumentSubmitReply
    )
    assert typing.get_type_hints(document_poll_meta)["return"] is DocumentPollMeta

    assert typing.get_type_hints(DocumentSyncService._before_snapshot)["return"] == DocumentSnapshot
    assert (
        typing.get_type_hints(DocumentSyncService.document_snapshot)["return"] == DocumentSnapshot
    )
    assert (
        typing.get_type_hints(DocumentSyncService.comments_snapshot)["return"] == DocumentSnapshot
    )
    assert (
        typing.get_type_hints(DocumentSyncService._snapshot_or_resync)["return"] == DocumentSnapshot
    )
    assert typing.get_type_hints(DocumentSyncService._publish_applied)["return"] is (
        DocumentAppliedEvent
    )
    assert typing.get_type_hints(DocumentSyncService.guest_document_state)["return"] is (
        GuestDocumentState
    )
    assert typing.get_type_hints(DocumentSyncService.submit)["return"] == DocumentSubmitResult
    assert typing.get_type_hints(DocumentSyncService._submit)["return"] == DocumentSubmitResult
    assert typing.get_type_hints(DocumentSyncService.publish_document_changed)["return"] is (
        DocumentAppliedEvent
    )
    assert (
        typing.get_type_hints(DocumentSyncService.publish_cross_process_head)["return"]
        == DocumentAppliedEvent | None
    )
    assert typing.get_type_hints(DocumentSyncService._apply)["return"] == Mapping[str, Any]
    assert (
        typing.get_type_hints(DocumentSyncService._apply_saving_command)["return"]
        == Mapping[str, Any]
    )


def test_document_sync_service_wire_parity(minimal_project: Path) -> None:
    svc = DocumentSyncService.open(minimal_project)

    # 1. Poll meta before and after journal creation + file wire + history wire
    meta_before = document_poll_meta(minimal_project)
    assert type(meta_before) is dict
    _strict_validate(DocumentPollMeta, meta_before)
    assert meta_before["server_seq"] == 0

    assert service_mod._file_wire(None) is None
    file_wire = service_mod._file_wire(svc.ws.loaded_file_revision)
    assert file_wire is not None
    _strict_validate(DocumentFileWire, file_wire)

    hist_wire = service_mod._history_wire(
        HistoryService(svc.ws).list_entries(), svc.project.history.edit_head_id()
    )
    _strict_validate(DocumentHistoryWire, hist_wire)

    # 2. Snapshot variants + GuestDocumentState
    comments_snap = svc.comments_snapshot()
    _strict_validate(DocumentCommentsSnapshot, comments_snap)
    _strict_validate(DocumentSnapshot, comments_snap)

    shell_snap = svc.document_snapshot(projection="shell")
    _strict_validate(DocumentFullSnapshot, shell_snap)
    _strict_validate(DocumentSnapshot, shell_snap)

    detail_snap = svc.document_snapshot(projection="detail")
    _strict_validate(DocumentPatchSnapshot, detail_snap)
    _strict_validate(DocumentSnapshot, detail_snap)

    guest_state = svc.guest_document_state(projection="shell")
    _strict_validate(GuestDocumentState, guest_state)
    assert isinstance(guest_state["_history_owners"], StepOwners)

    # 3. Journal snapshot helpers + dry run + stored asks
    empty_j = service_mod._empty_journal_snapshot()
    _strict_validate(DocumentJournalSnapshot, empty_j)
    full_j = service_mod._journal_snapshot(
        empty_j, {"server_seq": 1, "command_id": "c1", "type": "AddComment"}
    )
    _strict_validate(DocumentJournalSnapshot, full_j)
    assert service_mod._stored_asks({}) == {}
    _strict_validate(
        StoredConfirmationAsk,
        service_mod._stored_asks({"payload": {"result": {"needs_confirmation": {"ok": False}}}}),
    )

    # 4. Submit applied + delta + retry + host_document_event
    cmd = DocumentCommand(
        type="AddComment",
        payload={"body": "note", "author": "Host", "timeline_start": 0.5},
        client_id="host-test",
        role="host",
        client_seq=1,
    )
    applied = svc.submit(cmd, actor=HOST_PERSON)
    _strict_validate(DocumentSubmitAppliedReply, applied)
    _strict_validate(DocumentSubmitResult, applied)
    assert "delta" in applied["snapshot"]
    _strict_validate(DocumentDeltaSnapshot, applied["snapshot"])

    filtered = host_document_event(
        {**applied, "_guest_deltas": object(), "_history_owners": StepOwners(None, None)}
    )
    assert "_guest_deltas" not in filtered
    assert "_history_owners" not in filtered

    retry = svc.submit(cmd, actor=HOST_PERSON)
    _strict_validate(DocumentRetryReply, retry)
    _strict_validate(DocumentSubmitResult, retry)

    existing = service_mod.existing_document_command(svc.store, cmd)
    assert existing is not None
    _strict_validate(JournalCommandRow, existing)

    meta_after = document_poll_meta(minimal_project)
    _strict_validate(DocumentPollMeta, meta_after)
    assert meta_after["server_seq"] == 1

    # 5. Dry-run reply (RestoreAppliedEdit with dry_run=True)
    dry_cmd = DocumentCommand(
        type="RestoreAppliedEdit",
        payload={"ids": ["missing"], "dry_run": True},
        client_id="host-test",
        role="host",
        client_seq=2,
    )
    dry_reply = svc.submit(dry_cmd, actor=HOST_PERSON)
    _strict_validate(DocumentDryRunReply, dry_reply)
    _strict_validate(DocumentSubmitResult, dry_reply)

    # 6. Guest submit reply (applied + retry + dry-run)
    guest_cmd = DocumentCommand(
        type="AddComment",
        payload={"body": "guest note", "author": "Guest", "timeline_start": 0.8},
        client_id="guest:s1",
        role="guest",
        client_seq=1,
    )
    guest_applied = svc.submit(guest_cmd, audience="guest", actor=HOST_PERSON)
    _strict_validate(GuestDocumentSubmitReply, guest_applied)
    _strict_validate(DocumentSubmitResult, guest_applied)

    guest_retry = svc.submit(guest_cmd, audience="guest", actor=HOST_PERSON)
    _strict_validate(GuestDocumentSubmitReply, guest_retry)
    _strict_validate(DocumentSubmitResult, guest_retry)

    guest_dry = svc.submit(
        DocumentCommand(
            type="RestoreAppliedEdit",
            payload={"ids": ["missing"], "dry_run": True},
            client_id="guest:s1",
            role="guest",
            client_seq=2,
        ),
        audience="guest",
        actor=HOST_PERSON,
    )
    _strict_validate(GuestDocumentSubmitReply, guest_dry)
    _strict_validate(DocumentSubmitResult, guest_dry)

    # 7. External change & cross-process head
    ext_event = svc.publish_document_changed()
    _strict_validate(DocumentAppliedEvent, ext_event)

    _foreign_document_write(svc.project)
    cross_event = svc.publish_cross_process_head(ext_event["server_seq"])
    assert cross_event is not None
    _strict_validate(DocumentAppliedEvent, cross_event)


def test_journal_saved_command_wire_parity(minimal_project: Path) -> None:
    svc = DocumentSyncService.open(minimal_project)
    assert service_mod.journal_saved_command(svc.store, svc.project) is None

    proj: EpisodeProject = svc.project
    proj.document_sync.last_command = SavedDocumentCommand(
        command_id="crash-cmd-1",
        client_id="host-test",
        client_seq=99,
        role="host",
        type="AddComment",
        payload={"body": "crash", "author": "Host", "timeline_start": 0.2},
        causation_id=None,
        base_server_seq=0,
    )
    save_project(proj)
    recovered = service_mod.journal_saved_command(svc.store, proj)
    assert recovered is not None
    _strict_validate(JournalCommandRow, recovered)


def test_extracted_snapshot_and_reply_builders_host_and_guest() -> None:
    from podcast_mcp.edits.edit_log import (
        GUEST_LOCAL_RESTORE_MESSAGE,
        LOCAL_RESTORE_REQUIRES_HISTORY,
    )

    assert service_mod._projected_state is applied_mod._projected_state
    assert service_mod._delta_snapshot is applied_mod._delta_snapshot
    assert service_mod.host_document_event is applied_mod.host_document_event
    assert service_mod._stored_asks is reply_mod._stored_asks

    before_snap = {
        "server_seq": 1,
        "state_token": "tok-1",
        "project": {"tracks": [{"id": "t1"}]},
        "comments": [],
        "history": {"cursor": 0},
    }
    after_snap = {
        "server_seq": 2,
        "state_token": "tok-2",
        "active_version_id": None,
        "project": {"tracks": [{"id": "t1"}]},
        "comments": [{"id": "c1", "body": "hi"}],
        "history": {"cursor": 1},
    }
    assert applied_mod._projected_state(after_snap) == {
        "tracks": [{"id": "t1"}],
        "comments": [{"id": "c1", "body": "hi"}],
        "history": {"cursor": 1},
    }
    host_delta = applied_mod._delta_snapshot(before_snap, after_snap, "shell")
    _strict_validate(DocumentDeltaSnapshot, host_delta)
    assert host_delta["delta"]["audience"] == "host"
    guest_deltas = GuestDeltas(
        "episode",
        split(applied_mod._projected_state(before_snap)),
        split(applied_mod._projected_state(after_snap)),
        (frozenset(), frozenset()),
        {
            "server_seq": 2,
            "state_token": "tok-2",
            "base_seq": 1,
            "base_token": "tok-1",
            "projection": "shell",
        },
    )
    guest_delta = guest_deltas.for_view(GuestView.COMMENTER)
    _strict_validate(DocumentDeltaSnapshot, guest_delta)
    assert guest_delta["delta"]["audience"] == "guest"

    huge_after = {
        **after_snap,
        "comments": [{"id": f"c{i}", "body": "x" * 2048} for i in range(1200)],
    }
    resync_delta = applied_mod._delta_snapshot(before_snap, huge_after, "shell")
    _strict_validate(DocumentResyncSnapshot, resync_delta)
    assert resync_delta == {"server_seq": 2, "resync": True}

    restore_cmd = DocumentCommand(
        type="RestoreAppliedEdit",
        payload={"ids": ["e1"], "dry_run": True},
        client_id="client-1",
        role="host",
        client_seq=1,
    )
    planned_conflict = {
        "status": "conflict",
        "conflicts": [{"id": "e1", "code": LOCAL_RESTORE_REQUIRES_HISTORY, "message": "host msg"}],
    }
    host_dry = reply_mod.build_dry_run_reply(
        restore_cmd, planned_conflict, server_seq=4, audience="host"
    )
    _strict_validate(DocumentDryRunReply, host_dry)
    assert host_dry["dry_run"] is True
    assert host_dry["restore_conflicts"][0]["message"] == "host msg"

    guest_dry = reply_mod.build_dry_run_reply(
        restore_cmd, planned_conflict, server_seq=4, audience="guest"
    )
    _strict_validate(GuestDocumentSubmitReply, guest_dry)
    assert guest_dry["command"] == {"type": "RestoreAppliedEdit"}
    assert guest_dry["restore_conflicts"][0]["message"] == GUEST_LOCAL_RESTORE_MESSAGE

    existing_row: JournalCommandRow = {
        "server_seq": 5,
        "command_id": "cmd-5",
        "client_id": "client-1",
        "client_seq": 2,
        "role": "host",
        "type": "ApproveEdits",
        "payload": {
            "ids": ["e1"],
            "result": {
                "count": 1,
                "held": [],
                "approved_ids": ["e1"],
                "needs_confirmation": {"ok": False},
            },
        },
        "causation_id": None,
        "ts_ns": 123,
    }
    retry_snap: DocumentSnapshot = {"server_seq": 5, "resync": True}
    project = EpisodeProject(meta=ProjectMeta(name="retry", workspace_dir="."))
    owners_called = 0

    def _owners() -> StepOwners:
        nonlocal owners_called
        owners_called += 1
        return StepOwners("host", None)

    host_retry = reply_mod.build_retry_reply(
        existing_row, retry_snap, project, _owners, audience="host"
    )
    _strict_validate(DocumentRetryReply, host_retry)
    assert owners_called == 0
    assert host_retry["needs_confirmation"] == {"ok": False}
    assert host_retry["review_result"] == {"count": 1, "held": [], "approved_ids": ["e1"]}

    guest_retry = reply_mod.build_retry_reply(
        existing_row, retry_snap, project, _owners, audience="guest"
    )
    _strict_validate(GuestDocumentSubmitReply, guest_retry)
    assert owners_called == 1
    assert guest_retry["command"] == {"type": "ApproveEdits"}
    assert guest_retry["_history_owners"] == StepOwners("host", None)

    split_cmd = DocumentCommand(
        type="SplitAtTime",
        payload={"at_time": 1.5, "track_ids": ["t1"]},
        client_id="client-1",
        role="host",
        client_seq=3,
    )
    applied_event: DocumentAppliedEvent = {
        "type": "Applied",
        "plane": "document",
        "command": {**existing_row, "server_seq": 6, "type": "SplitAtTime"},
        "snapshot": {"server_seq": 6, "resync": True},
        "server_seq": 6,
    }
    split_result = {
        "operation": "split_clips_at",
        "at_time": 1.5,
        "first_right_pieces": [{"track_id": "t1", "clip_id": "c2"}],
        "guest_step": True,
    }
    host_applied = reply_mod.build_applied_reply(
        split_cmd,
        applied_event,
        split_result,
        audience="host",
        head_before="h1",
        head_after="h2",
        host_can_undo=True,
        guest_deltas=None,
        history_owners=StepOwners("guest", None),
    )
    _strict_validate(DocumentSubmitAppliedReply, host_applied)
    assert host_applied["history_head_id"] == "h2"
    assert host_applied["can_undo"] is True
    assert host_applied["guest_step"] is True
    assert host_applied["split_outcome"] == {
        "kind": "split",
        "times": [1.5],
        "pieces": [{"track_id": "t1", "clip_id": "c2"}],
    }

    guest_applied = reply_mod.build_applied_reply(
        split_cmd,
        applied_event,
        split_result,
        audience="guest",
        head_before="h1",
        head_after="h1",
        host_can_undo=None,
        actor=Guest("s1", "client-1", frozenset(capabilities_for_role("commenter")), None),
        guest_deltas=guest_deltas,
        history_owners=StepOwners("guest", None),
    )
    _strict_validate(GuestDocumentSubmitReply, guest_applied)
    assert guest_applied["history_head_id"] is None
    assert guest_applied["command"] == {"type": "SplitAtTime"}
    assert guest_applied["snapshot"]["delta"]["audience"] == "guest"
    assert guest_applied["_history_owners"] == StepOwners("guest", None)
