"""Journal recovery, snapshot assembly, and path helpers for DocumentSyncService."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import Any, Protocol, cast
from uuid import uuid4

from podcast_mcp.edits.comments import comments_for_view
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.document_sync import SavedDocumentCommand
from podcast_mcp.models.history import StepOwners
from podcast_mcp.project.precorrect_report import precorrect_report_reference
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HistoryListResult, HistoryService
from podcast_mcp.services.document_sync import service_results as sr
from podcast_mcp.services.document_sync.applied_snapshots import (
    AppliedSnapshots,
    Predecessor,
    _delta_snapshot,
    build_applied_snapshots,
    published_applied,
)
from podcast_mcp.services.document_sync.commands import ClientRole, DocumentCommand
from podcast_mcp.services.document_sync.errors import (
    DocumentSequenceConflictError,
    same_command_edit,
)
from podcast_mcp.services.document_sync.journal_file import open_journal
from podcast_mcp.services.document_sync.page_views import page_views
from podcast_mcp.services.document_sync.projection_types import ViewProjection
from podcast_mcp.services.document_sync.registry import COMMANDS
from podcast_mcp.services.document_sync.snapshot_cache import (
    SnapshotKey,
    file_certificate,
    snapshot_cache,
    state_token,
)
from podcast_mcp.services.session_sync import (
    JournalCommandRow,
    SyncStore,
    cross_process_command,
    drop_cached_stores_under,
    session_dir_for_workspace,
)
from podcast_mcp.util.project_state import FileRevision, project_state_lock
from podcast_mcp.util.workspace_admission import WorkspaceRef, project_ref


class _DocumentHub(Protocol):
    def publish(self, key: str, event: Mapping[str, Any]) -> None: ...
    def unpublished_seqs(self, key: str, after: int | None, head: int) -> list[int]: ...
    def mark_published(self, key: str, seqs: Sequence[int]) -> None: ...


# Log to the service module logger so existing log assertions keep capturing recovery warnings.
_service_log = logging.getLogger("podcast_mcp.services.document_sync.service")

EXTERNAL_MUTATE = "ExternalMutate"
EXTERNAL_MUTATE_CLIENT_ID = "server:external"


def document_db_path_for_workspace(workspace: Path) -> Path:
    return session_dir_for_workspace(workspace) / "document.db"


def document_db_path(project: EpisodeProject) -> Path:
    return document_db_path_for_workspace(project.workspace_path())


def document_hub_key(project: EpisodeProject) -> str:
    return f"document:{project.workspace_path()}"


def document_submit_lock(project: EpisodeProject) -> threading.RLock:
    """Return the reentrant in-process read lock protecting document snapshots."""
    return project_state_lock(project)


def _open_store(db_path: Path, workspace_ref: WorkspaceRef | Path | None = None) -> SyncStore:
    """Cached store for ``db_path`` (creates it). Write to it only through ``DocumentSyncService.submit`` (project lock first)."""
    return open_journal(db_path, workspace_ref)


def _store_for(project: EpisodeProject) -> SyncStore:
    """Cached document.db store. Write only through ``DocumentSyncService.submit``."""
    return _open_store(document_db_path(project), project_ref(project))


def _history_wire(hist: HistoryListResult, edit_head_id: str) -> sr.DocumentHistoryWire:
    return {
        "cursor": hist.cursor,
        "head_id": hist.head_id,
        "edit_head_id": edit_head_id,
        "can_undo": hist.can_undo,
        "can_redo": hist.can_redo,
        "groups": [group.model_dump() for group in hist.groups],
        "snapshots": [saved.model_dump() for saved in hist.snapshots],
        "entries": [entry.model_dump() for entry in hist.entries],
    }


def existing_document_command(
    store: SyncStore, command: DocumentCommand
) -> JournalCommandRow | None:
    """The journal row a retry of ``command`` names, or None for a new edit (#377).

    Explicit ``client_seq``: the row at ``(client_id, client_seq)`` is a retry when it has
    the same ``command_id`` or (older clients mint a new id per attempt) the same type and
    payload; any other edit there raises ``DocumentSequenceConflictError``. A ``command_id``
    already journaled under another sequence must come from the same ``client_id`` and name
    the same edit.
    """
    if command.client_seq is not None:
        row = store.find_by_client_seq(command.client_id, command.client_seq)
        if row is not None:
            if row["command_id"] != command.command_id and not same_command_edit(row, command):
                raise DocumentSequenceConflictError(
                    f"client_seq {command.client_seq} of {command.client_id!r} already names a "
                    "different edit; send a new edit with a new client_seq"
                )
            return row
    row = store.find_by_command_id(command.command_id)
    if row is not None and (
        row["client_id"] != command.client_id or not same_command_edit(row, command)
    ):
        # Scoped to the sender: another client's command_id never returns its row (or result).
        raise DocumentSequenceConflictError("command_id already names a different edit")
    return row


def preview_command_result(
    ws: ProjectWorkspace,
    command: DocumentCommand,
    *,
    commands: Mapping[str, Any] = COMMANDS,
) -> Mapping[str, Any] | None:
    """What ``command`` returns without changing anything, or None when it is a real edit.

    Dispatches declaratively through ``CommandSpec.preview``: a dry run, or a Restore that
    plans to a conflict, reads the project and writes nothing, so neither leaves a journal
    row or advances ``server_seq``.
    """
    spec = commands.get(command.type)
    if spec is None or spec.preview is None:
        return None
    planned = spec.preview(ws, command.payload)
    return dict(planned) if planned is not None else None


def _journal_server_seq(store: SyncStore) -> int:
    return int((store.get_snapshot() or {}).get("server_seq") or 0)


def _journal_snapshot(_snap: object, appended: Mapping[str, Any]) -> sr.DocumentJournalSnapshot:
    return {
        "server_seq": int(appended["server_seq"]),
        "last_command_id": appended["command_id"],
        "last_type": appended["type"],
    }


def _empty_journal_snapshot() -> sr.DocumentJournalSnapshot:
    return {"server_seq": 0}


def _cleanup_committed_import_batch(project: EpisodeProject, payload: Mapping[str, Any]) -> None:
    batch_id = payload.get("batch_id")
    if isinstance(batch_id, str):
        from podcast_mcp.services.media import cleanup_staged_batch_best_effort

        cleanup_staged_batch_best_effort(project.workspace_path(), batch_id)


def journal_saved_command(store: SyncStore, project: EpisodeProject) -> JournalCommandRow | None:
    """Reconcile a command a crash saved to the project without its journal row (#575).

    The row keeps the saved command's own client_id/role/causation_id (whichever client
    submits next triggers it) and its ts_ns is the recovery time; payload.result is None.

    Returns the recovered journal row, or ``None`` when there is nothing to
    reconcile (no saved command, the journal has moved past its
    ``base_server_seq``, or it is already journaled).

    Call it under the project lock and outside ``store.write_transaction()``:
    ``append_and_apply`` then commits the recovered row on its own, before the next
    command's apply reads ``_journal_server_seq`` for its ``base_server_seq``. A later
    rollback of that command's transaction then cannot take the recovered row with it.
    """
    saved = project.document_sync.last_command
    if saved is None:
        return None
    server_seq = _journal_server_seq(store)
    if server_seq != saved.base_server_seq:
        if store.find_by_command_id(saved.command_id) is None:
            _service_log.warning(
                "Skipped saved document command %s: it is not in the journal, which stands "
                "at server_seq %d instead of its base_server_seq %d (document.db reset, "
                "restored or deleted since it was saved) (#575)",
                saved.command_id,
                server_seq,
                saved.base_server_seq,
            )
        return None
    if store.find_by_command_id(saved.command_id) is not None:
        if saved.type == "ImportMediaBatch":
            _cleanup_committed_import_batch(project, saved.payload)
        return None
    row, _snap, claimed = store.append_and_apply(
        command_id=saved.command_id,
        client_id=saved.client_id,
        client_seq=saved.client_seq,
        role=saved.role,
        type=saved.type,
        payload={
            **saved.payload,
            "result": (
                precorrect_report_reference(saved.command_id)
                if saved.type == "PrecorrectTranscript"
                else None
            ),
        },
        causation_id=saved.causation_id,
        apply_fn=_journal_snapshot,
        empty_snap_fn=_empty_journal_snapshot,
    )
    if claimed:
        return None
    if saved.type == "ImportMediaBatch":
        _cleanup_committed_import_batch(project, saved.payload)
    _service_log.warning(
        "Journaled a command saved without its journal row after a crash (#575): %s",
        saved.command_id,
    )
    return row


def log_if_saved_command_dropped(project: EpisodeProject, command_id: str) -> None:
    """Log when a handler's commit did not keep ``command_id`` as ``document_sync.last_command``.

    Invariant (#575): every handler commits the same in-memory ``ws.project`` the record
    was set on (ws.mutate / ProjectStore.commit, ws.save, ws.record_snapshot,
    ProjectWorkspace.undo/redo/goto, save_merged). A handler that commits a
    copy or replaces ``ws.project`` drops the record without an error. This logs rather
    than raises: raising would fail an edit that is already saved and skip its journal row.
    """
    kept = project.document_sync.last_command
    if kept is None or kept.command_id != command_id:
        _service_log.error(
            "Document command %s was applied without its document_sync.last_command "
            "record; a crash before its journal row cannot be recovered (#575)",
            command_id,
        )


def discard_empty_journal_files(
    store: SyncStore | None,
    db_path: Path,
    *,
    remove_session_dir: bool,
    remove_artifacts_dir: bool,
) -> None:
    """Remove a freshly created empty ``document.db`` when its first write rolls back."""
    drop_cached_stores_under(db_path)
    if store is not None:
        store.close()
    for suffix in ("", "-wal", "-shm", "-journal"):
        with suppress(OSError):
            Path(f"{db_path}{suffix}").unlink(missing_ok=True)
    for empty_dir, flag in (
        (db_path.parent, remove_session_dir),
        (db_path.parent.parent, remove_artifacts_dir),
    ):
        if flag:
            with suppress(OSError):
                empty_dir.rmdir()


def journal_creation_flags(
    db_path: Path, existing_store: SyncStore | None
) -> tuple[bool, bool, bool]:
    """Return ``(created_db, created_session_dir, created_artifacts_dir)`` for rollback cleanup."""
    created_db = not db_path.exists() and existing_store is None
    session_dir = db_path.parent
    created_session_dir = created_db and not session_dir.exists()
    artifacts_dir = session_dir.parent
    created_artifacts_dir = created_session_dir and not artifacts_dir.exists()
    return created_db, created_session_dir, created_artifacts_dir


def apply_projection_to_snapshot(
    api_snap: dict[str, Any],
    *,
    proj: ViewProjection,
    dumped: Mapping[str, Any],
    history: sr.DocumentHistoryWire,
    edit_head_id: str,
) -> None:
    """Merge projected view/patch payload into ``api_snap`` in place."""
    without_duplicate_entries = {k: v for k, v in history.items() if k != "entries"}
    if proj is ViewProjection.FULL:
        api_snap["history"] = without_duplicate_entries
    if proj in (ViewProjection.FULL, ViewProjection.SHELL):
        api_snap["project"] = {
            **dumped,
            "history": {**dumped["history"], "edit_head_id": edit_head_id},
        }
    else:
        if proj in (ViewProjection.DETAIL, ViewProjection.TRANSCRIPT_AUDIO) and isinstance(
            dumped.get("history"), dict
        ):
            dumped = {**dumped, "history": without_duplicate_entries}
        api_snap["patch"] = dumped


def publish_applied_event(
    row: JournalCommandRow,
    api_snap: sr.DocumentCommandSnapshot,
    *,
    project_key: str,
    project: EpisodeProject,
    workspace_path: Path,
    hub: _DocumentHub,
    history_owners: StepOwners,
    server_seq: int | None = None,
    snapshots: AppliedSnapshots | None = None,
    published_applied_fn: Callable[..., Mapping[str, Any]] = published_applied,
) -> sr.DocumentAppliedEvent:
    """Build and fan out an ``Applied`` event and schedule guest media pruning."""
    event: sr.DocumentAppliedEvent = {
        "type": "Applied",
        "plane": "document",
        "command": row,
        "snapshot": api_snap,
        "server_seq": row["server_seq"] if server_seq is None else server_seq,
    }
    published = published_applied_fn(
        event,
        project=project,
        history_owners=history_owners,
        snapshots=snapshots,
    )
    page_views.published(workspace_path, api_snap, snapshots.pages if snapshots else None)
    hub.publish(project_key, published)
    from podcast_mcp.services.media import schedule_guest_object_prune

    schedule_guest_object_prune(workspace_path, project)
    return event


def maybe_existing_store(
    existing_store_fn: Callable[[Path, WorkspaceRef | Path | None], SyncStore | None],
    db_path: Path,
    workspace_ref: WorkspaceRef | Path | None,
) -> SyncStore | None:
    return existing_store_fn(db_path, workspace_ref)


def snapshot_as_result(api_snap: dict[str, Any]) -> sr.DocumentSnapshot:
    return cast(sr.DocumentSnapshot, api_snap)


def stage_snapshot_entry(
    key: SnapshotKey,
    snapshot: dict[str, Any],
    *,
    current_key_fn: Callable[[str], SnapshotKey],
    writing: bool,
    pending_cache: dict[SnapshotKey, dict[str, Any]],
    server_seq_fn: Callable[[], int] | None = None,
) -> None:
    still_valid = (
        file_certificate(Path(key.path)) == key.revision and server_seq_fn() == key.head
        if not writing and server_seq_fn is not None
        else key == current_key_fn(key.projection)
    )
    if not still_valid:
        head = snapshot["server_seq"]
        snapshot.clear()
        snapshot.update(server_seq=head, resync=True)
        return
    snapshot["state_token"] = state_token(key)
    if writing:
        pending_cache[key] = snapshot
    else:
        snapshot_cache.put(key, snapshot)
        page_views.read(key.path, snapshot)


def flush_pending_snapshots(
    pending_cache: dict[SnapshotKey, dict[str, Any]],
    current_key_fn: Callable[[str], SnapshotKey],
) -> None:
    for key, snapshot in pending_cache.items():
        if key == current_key_fn(key.projection):
            snapshot_cache.put(key, snapshot)
            page_views.read(key.path, snapshot)


def resolve_snapshot_or_resync(
    projection: str,
    server_seq: int,
    file_before: sr.DocumentFileWire | None,
    *,
    document_snapshot_fn: Callable[[str], sr.DocumentSnapshot],
) -> sr.DocumentSnapshot:
    candidates = (projection, "shell") if projection != "shell" else ("shell",)
    for candidate in candidates:
        try:
            snap = document_snapshot_fn(candidate)
            if file_before is not None and "resync" not in snap:
                snap["file_before"] = file_before
            return snap
        except Exception:
            note = "; sending resync" if candidate == "shell" else "; falling back to shell"
            _service_log.warning(
                "Document %s snapshot failed at server_seq %d%s",
                candidate,
                server_seq,
                note,
                exc_info=True,
            )
    return {"server_seq": server_seq, "resync": True}


def _external_file_before(
    ws: ProjectWorkspace,
    file_revisions: tuple[FileRevision | None, FileRevision | None, int | None] | None,
) -> sr.DocumentFileWire | None:
    if file_revisions is None:
        return None
    before, after, after_ctime_ns = file_revisions
    if (
        before is not None
        and after is not None
        and ws.loaded_file_revision == after
        and file_certificate(ws.path) == (*after, after_ctime_ns)
    ):
        return sr.file_wire(before)
    return None


def publish_external_mutate(
    store: SyncStore,
    ws: ProjectWorkspace,
    *,
    projection: str,
    role: ClientRole,
    file_revisions: tuple[FileRevision | None, FileRevision | None, int | None] | None,
    snapshot_or_resync_fn: Callable[..., sr.DocumentSnapshot],
    publish_applied_fn: Callable[..., sr.DocumentAppliedEvent],
    guests_read: bool = False,
    delta_fn: Callable[..., sr.DocumentDeltaSnapshot | sr.DocumentResyncSnapshot] = _delta_snapshot,
) -> sr.DocumentAppliedEvent:
    resolved_path = str(ws.path.resolve())
    base_seq = _journal_server_seq(store)
    pages = (
        page_views.at(resolved_path, base_seq) if projection == ViewProjection.MIX.value else None
    )
    predecessor: Predecessor | None = None
    if pages is not None and pages.sections is not None and len(pages.tokens) == 1:
        from podcast_mcp.services.collaboration import hidden_edit_ids, host_only_comment_ids

        predecessor = Predecessor(
            pages,
            None,
            hidden_edit_ids(ws.project),
            host_only_comment_ids(ws.project),
        )
    row, _snap, _idempotent = store.append_and_apply(
        command_id=uuid4().hex,
        client_id=EXTERNAL_MUTATE_CLIENT_ID,
        client_seq=None,
        role=role,
        type=EXTERNAL_MUTATE,
        payload={"projection": projection},
        causation_id=None,
        apply_fn=_journal_snapshot,
        empty_snap_fn=_empty_journal_snapshot,
    )
    seq = int(row["server_seq"])
    file_before = _external_file_before(ws, file_revisions)
    if predecessor is not None:
        after = partial(snapshot_or_resync_fn, server_seq=seq, file_before=file_before)
        built = build_applied_snapshots(
            predecessor,
            after,
            snap_proj=projection,
            server_seq=seq,
            need_guest_snapshot=guests_read,
            delta_fn=delta_fn,
            project=ws.project,
            path=resolved_path,
        )
        return publish_applied_fn(row, built.api_snap, snapshots=built)
    # Never send a bare non-delta "mix" patch at seq = base_seq + 1: clients invalidate on it.
    fallback_proj = (
        ViewProjection.SHELL.value if projection == ViewProjection.MIX.value else projection
    )
    api_snap = snapshot_or_resync_fn(fallback_proj, seq)
    if file_before is not None and "resync" not in api_snap:
        api_snap["file_before"] = file_before
    return publish_applied_fn(row, api_snap)


def publish_foreign_head(
    store: SyncStore,
    project_key: str,
    after: int | None,
    *,
    hub: _DocumentHub,
    snapshot_or_resync_fn: Callable[[str, int], sr.DocumentSnapshot],
    publish_applied_fn: Callable[..., sr.DocumentAppliedEvent],
) -> sr.DocumentAppliedEvent | None:
    seq = _journal_server_seq(store)
    if not hub.unpublished_seqs(project_key, after, seq):
        return None
    # Shell, whatever the rows' own projections: they collapse into one event, and a
    # narrower view would drop another row's structural change.
    api_snap = snapshot_or_resync_fn("shell", seq)
    head = int(api_snap.get("server_seq") or seq)
    seqs = hub.unpublished_seqs(project_key, after, head)
    row = cross_process_command(store, seqs)
    if row is None:
        return None
    hub.mark_published(project_key, seqs)
    return publish_applied_fn(row, api_snap, server_seq=head)


def attach_open_certificate(
    path: Path, workspace_loaded_rev: FileRevision | None, before: object
) -> Any:
    after = file_certificate(path)
    if before == after and after is not None and workspace_loaded_rev == after[:4]:
        return after
    return None


def assemble_document_snapshot(
    ws: ProjectWorkspace,
    *,
    projection: str,
    server_seq: int,
    writing: bool,
    certificate: SnapshotKey,
    stage_fn: Callable[[SnapshotKey, dict[str, Any]], None],
    comments_patch_fn: Callable[[ProjectWorkspace], Mapping[str, Any]],
    dump_projection_fn: Callable[..., Mapping[str, Any]],
    view_with_words_fn: Callable[..., tuple[Mapping[str, Any], Callable[[str | None], None]]],
    comments_for_view_fn: Callable[[EpisodeProject], Any] = comments_for_view,
) -> sr.DocumentSnapshot:
    project = ws.project
    hist = HistoryService(ws).list_entries()
    edit_head_id = project.history.edit_head_id()
    history = _history_wire(hist, edit_head_id)
    proj = ViewProjection(projection)
    api_snap: dict[str, Any] = {
        "server_seq": server_seq,
        "comments": comments_for_view_fn(project),
        "active_version_id": project.review.active_version_id,
        "history": history,
    }
    file_wire = sr.file_wire(ws.loaded_file_revision)
    if file_wire is not None:
        api_snap["file"] = file_wire
    if proj is ViewProjection.COMMENTS:
        api_snap |= comments_patch_fn(ws)
        stage_fn(certificate, api_snap)
        return cast(sr.DocumentSnapshot, api_snap)
    dumped, remember_words = view_with_words_fn(
        ws,
        partial(dump_projection_fn, ws, projection=proj, history=hist),
        writing_shell=writing and proj is ViewProjection.SHELL,
    )
    apply_projection_to_snapshot(
        api_snap,
        proj=proj,
        dumped=dumped,
        history=history,
        edit_head_id=edit_head_id,
    )
    stage_fn(certificate, api_snap)
    remember_words(api_snap.get("state_token"))
    return snapshot_as_result(api_snap)


def has_precorrect_report_entry(
    project: EpisodeProject, store: SyncStore | None, command_id: str
) -> bool:
    """True when history or the sync journal records a ``PrecorrectTranscript`` command."""
    if any(
        entry.operation == "precorrect_transcript"
        and (entry.params or {}).get("command_id") == command_id
        for entry in project.history.entries
    ):
        return True
    row = None if store is None else store.find_by_command_id(command_id)
    return row is not None and row["type"] == "PrecorrectTranscript"


def rollback_empty_journal_if_needed(
    project: EpisodeProject,
    db_path: Path,
    previous_last_command: SavedDocumentCommand | None,
    *,
    created_db: bool,
    nested: bool,
    created_session_dir: bool,
    created_artifacts_dir: bool,
    discard_fn: Callable[..., None],
) -> None:
    """Remove an empty newly created journal when its initial write fails."""
    if created_db and not nested and project.document_sync.last_command == previous_last_command:
        discard_fn(
            db_path,
            remove_session_dir=created_session_dir,
            remove_artifacts_dir=created_artifacts_dir,
        )


def notify_document_changed_best_effort(
    project_path: str | Path,
    *,
    open_service_fn: Callable[[str | Path], Any],
    projection: str = "shell",
    role: ClientRole = "agent",
) -> None:
    """Journal best-effort ``ExternalMutate`` fanout and log failures without tokens."""
    try:
        open_service_fn(project_path).publish_document_changed(projection=projection, role=role)
    except Exception:
        _service_log.warning("Could not journal ExternalMutate for %s", project_path, exc_info=True)
