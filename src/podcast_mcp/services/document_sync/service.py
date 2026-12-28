"""Document sync authority - typed commands → services → log → fanout."""

from __future__ import annotations

import copy
import logging
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypeVar, cast
from uuid import uuid4

from podcast_mcp.edits.audio_check_override import OVERRIDE_FLAG, audio_check_override
from podcast_mcp.edits.bleed_restore_targets import BleedRestoreChangedError
from podcast_mcp.edits.clip_auto_reduction import ClipAutoReductionChangedError
from podcast_mcp.edits.clip_fades import ClipFadeChangedError
from podcast_mcp.edits.clip_gain import ClipGainChangedError
from podcast_mcp.edits.comments import comments_for_view
from podcast_mcp.edits.decisions import PendingEditChangedError
from podcast_mcp.edits.edit_author import authoring_edits
from podcast_mcp.edits.range_target import RangeChangedError
from podcast_mcp.edits.transcript_correct import TranscriptTextChangedError
from podcast_mcp.edits.transcript_timing import TranscriptTimingChangedError
from podcast_mcp.models import EpisodeProject, SavedDocumentCommand
from podcast_mcp.models.actor import Guest, Intent, SubmitActor, acting_as
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.models.history import StepOwners
from podcast_mcp.project.history import StaleHistoryError
from podcast_mcp.project.precorrect_report import precorrect_report_reference
from podcast_mcp.project.store import WriteGrantKind, commit_landed, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    HISTORY_RERENDER_ERRORS,
    HistoryListResult,
    HistoryService,
)
from podcast_mcp.services.document_sync import gate_recheck, proposals
from podcast_mcp.services.document_sync import service_results as sr
from podcast_mcp.services.document_sync.actor import audit_kind
from podcast_mcp.services.document_sync.agent_forms import shape_agent_payload
from podcast_mcp.services.document_sync.applied_snapshots import (
    AppliedSnapshots,
    Predecessor,
    build_applied_snapshots,
    has_guest_listeners,
    hold_predecessor,
    published_applied,
)
from podcast_mcp.services.document_sync.applied_snapshots import _delta_snapshot as _delta_snapshot
from podcast_mcp.services.document_sync.applied_snapshots import (
    _projected_state as _projected_state,
)
from podcast_mcp.services.document_sync.applied_snapshots import (
    host_document_event as host_document_event,
)
from podcast_mcp.services.document_sync.commands import (
    PROGRAMMATIC_COMMAND,
    ClientRole,
    DocumentCommand,
    TrustedCommandContext,
)
from podcast_mcp.services.document_sync.errors import (
    DocumentSequenceConflictError,
    names_missing_target,
    same_command_edit,
)
from podcast_mcp.services.document_sync.expected_file import check_expected_file
from podcast_mcp.services.document_sync.handlers import history as history_handlers
from podcast_mcp.services.document_sync.handlers.comments import (
    attach_guest_comment_context,
    guest_comment_repeat,
    guest_repeat_reply,
)
from podcast_mcp.services.document_sync.own_items import authorize_own_targets
from podcast_mcp.services.document_sync.policy import Gate, apply_scoped_sharing_gate, open_gate
from podcast_mcp.services.document_sync.projection_types import (
    ViewProjection,
    parse_view_projection,
)
from podcast_mcp.services.document_sync.registry import COMMANDS, apply_command
from podcast_mcp.services.document_sync.render_locks import request_render_lock
from podcast_mcp.services.document_sync.reply_facts import (
    RestoreConflictsAsk as RestoreConflictsAsk,
)
from podcast_mcp.services.document_sync.reply_facts import (
    ReviewReplyAsk as ReviewReplyAsk,
)
from podcast_mcp.services.document_sync.reply_facts import (
    _review_reply_facts as _review_reply_facts,
)
from podcast_mcp.services.document_sync.reply_facts import (
    _split_reply_facts as _split_reply_facts,
)
from podcast_mcp.services.document_sync.reply_facts import (
    _stored_asks as _stored_asks,
)
from podcast_mcp.services.document_sync.reply_facts import (
    build_applied_reply,
    build_dry_run_reply,
    build_retry_reply,
)
from podcast_mcp.services.document_sync.snapshot_cache import (
    FileCertificate,
    OwnershipGuard,
    SnapshotKey,
    file_certificate,
    resolve_cached_snapshot_wire,
    snapshot_cache,
    state_token,
)
from podcast_mcp.services.document_sync.word_views import take_words, word_views
from podcast_mcp.services.session_sync import (
    CommandAudit,
    JournalCommandRow,
    SyncStore,
    best_effort_meta,
    cached_sync_store,
    cached_sync_store_if_exists,
    cross_process_command,
    drop_cached_stores_under,
    get_hub,
    meta_workspace_dir,
    resolve_meta_path,
    session_dir_for_workspace,
    store_workspace,
    write_command_audit,
)
from podcast_mcp.util.coded_error import CodedError, CodedPermissionError
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.project_state import (
    FileRevision,
    project_file_revision,
    project_state_lock,
)
from podcast_mcp.util.workspace_admission import WorkspaceRef, operation, project_ref
from podcast_mcp.util.write_failure import project_write_failed

if TYPE_CHECKING:
    from podcast_mcp.services.document_sync.system_submit import SystemHistorySpec, SystemWriteMode

log = logging.getLogger(__name__)
_T = TypeVar("_T")

EXTERNAL_MUTATE = "ExternalMutate"
"""Journal ``type`` for an out-of-band mutate that ``publish_document_changed`` appends (#661)."""

EXTERNAL_MUTATE_CLIENT_ID = "server:external"
"""``client_id`` of an ``ExternalMutate`` row; never equals a tab's ``documentClientId()``."""

# Domain errors meaning "the client's view of the target is stale": each is a 409 conflict,
# raised before mutation, history, or the command log (#650). They subclass ValueError, so
# ``_apply`` must catch them before its generic ValueError branch.
STALE_TARGET_ERRORS: tuple[type[CodedError], ...] = (
    BleedRestoreChangedError,
    StaleHistoryError,
    RangeChangedError,
    PendingEditChangedError,
    ClipFadeChangedError,
    ClipGainChangedError,
    ClipAutoReductionChangedError,
    TranscriptTextChangedError,
    TranscriptTimingChangedError,
)


def document_db_path_for_workspace(workspace: Path) -> Path:
    return session_dir_for_workspace(workspace) / "document.db"


def document_db_path(project: EpisodeProject) -> Path:
    return document_db_path_for_workspace(project.workspace_path())


def document_hub_key(project: EpisodeProject) -> str:
    return f"document:{project.workspace_path()}"


def document_submit_lock(project: EpisodeProject) -> threading.RLock:
    """Return the in-process read lock for document snapshots.

    ``document_snapshot`` and ``dump_projection_locked`` acquire it so hello WS /
    comments GET cannot tear ``server_seq`` vs history against a concurrent
    ``submit``. Writers (``submit`` and ``publish_document_changed``) hold it
    through ``ProjectWorkspace.transaction()``, which also excludes other
    processes. The lock is reentrant.
    """
    return project_state_lock(project)


def _open_store(db_path: Path, workspace_ref: WorkspaceRef | Path | None = None) -> SyncStore:
    """Cached store for ``db_path`` (creates it). Write to it only through ``DocumentSyncService.submit`` (project lock first)."""
    return cached_sync_store(db_path, workspace_ref=workspace_ref)


def _existing_store_at(
    db_path: Path, workspace_ref: WorkspaceRef | Path | None = None
) -> SyncStore | None:
    """Cached store for ``db_path`` without creating document.db (meta reads)."""
    return cached_sync_store_if_exists(db_path, workspace_ref=workspace_ref)


def _store_for(project: EpisodeProject) -> SyncStore:
    """Cached document.db store. Write to it only through ``DocumentSyncService.submit`` (project lock first)."""
    return _open_store(document_db_path(project), project_ref(project))


def dump_projection_locked(
    ws: ProjectWorkspace,
    *,
    projection: str,
    audience: str = "host",
) -> tuple[dict[str, Any], StepOwners]:
    """Dump a ProjectView slice and its history ownership from one saved revision."""

    from podcast_mcp.gui.assembler import dump_project_projection

    guest_or_host: Literal["host", "guest"] = "guest" if audience == "guest" else "host"
    with operation(project_ref(ws.project)), document_submit_lock(ws.project):
        ws.reload()
        dumped = dump_project_projection(ws, projection=projection, audience=guest_or_host)
        owners = StepOwners(None, None)
        if "history" in dumped and dumped["history"]["head_id"] == ws.project.history.head_id():
            owners = ws.history().step_owners(ws.project)
        return dumped, owners


def dump_projection_in_place(
    ws: ProjectWorkspace,
    *,
    projection: str,
    audience: str = "host",
    history: Any = None,
) -> Mapping[str, Any]:
    """A ProjectView slice of the project as it is in memory: no lock taken, no reload.

    For a caller that already holds ``project_state_lock`` and staged other state from
    this same ``ws.project`` (review publication): ``ws.project`` stays the same object
    and nothing is written. Pass *history* to skip reading the history index.
    """
    from podcast_mcp.gui.assembler import dump_project_projection

    guest_or_host: Literal["host", "guest"] = "guest" if audience == "guest" else "host"
    return dump_project_projection(
        ws, projection=projection, audience=guest_or_host, history=history
    )


def _file_wire(revision: FileRevision | None) -> sr.DocumentFileWire | None:
    """{mtime_ns, size} of the project JSON; must equal ``gui.poll_meta.project_meta``'s
    fields (pinned by ``test_document_snapshot_file_matches_project_meta``, #657)."""
    if revision is None:
        return None
    _dev, _ino, size, mtime_ns = revision
    return {"mtime_ns": mtime_ns, "size": size}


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


def dry_run_result(ws: ProjectWorkspace, command: DocumentCommand) -> Mapping[str, Any] | None:
    """What ``command`` returns without changing anything, or None when it is a real edit.

    Dispatches declaratively through ``CommandSpec.preview``: a dry run, or a Restore that
    plans to a conflict, reads the project and writes nothing, so neither leaves a journal
    row or advances ``server_seq``.
    """
    spec = COMMANDS.get(command.type)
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
            log.warning(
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
    log.warning(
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
        log.error(
            "Document command %s was applied without its document_sync.last_command "
            "record; a crash before its journal row cannot be recovered (#575)",
            command_id,
        )


class DocumentSyncService:
    """Submit → handler registry → append document log → fanout Applied."""

    def __init__(self, ws: ProjectWorkspace) -> None:
        self.ws = ws
        self.project = ws.project
        self._store: SyncStore | None = None
        self._project_key = document_hub_key(ws.project)
        self._ownership = OwnershipGuard()
        self._pending_cache: tuple[SnapshotKey, dict[str, Any]] | None = None
        self._writing = False

    @classmethod
    def snapshot_wire(
        cls,
        project_path: str | Path,
        *,
        projection: str,
        encode_wire: Callable[[Mapping[str, Any]], bytes],
    ) -> bytes:
        return resolve_cached_snapshot_wire(
            snapshot_cache, project_path, projection=projection, encode_wire=encode_wire
        )

    @classmethod
    def open(cls, project_path: str | Path) -> DocumentSyncService:
        from podcast_mcp.project.io import adopt_retired_entry_file, resolve_project_path

        with operation(resolve_project_path(project_path).parent):
            path = adopt_retired_entry_file(project_path)
            before = file_certificate(path)
            service = cls(ProjectWorkspace.open(path))
            after = file_certificate(path)
            if (
                before == after
                and after is not None
                and service.ws.loaded_file_revision == after[:4]
            ):
                service._certificate = after
            return service

    @property
    def store(self) -> SyncStore:
        if self._store is None:
            self._store = _store_for(self.project)
        return self._store

    def _existing_store(self) -> SyncStore | None:
        return self._store or _existing_store_at(
            document_db_path(self.project), project_ref(self.project)
        )

    def has_precorrect_report(self, command_id: str) -> bool:
        """A committed edit can name a result even before journal recovery."""
        if any(
            entry.operation == "precorrect_transcript"
            and (entry.params or {}).get("command_id") == command_id
            for entry in self.ws.project.history.entries
        ):
            return True
        store = self._existing_store()
        row = None if store is None else store.find_by_command_id(command_id)
        return row is not None and row["type"] == "PrecorrectTranscript"

    def _current_server_seq(self) -> int:
        store = self._existing_store()
        return _journal_server_seq(store) if store is not None else 0

    @property
    def _certificate(self) -> FileCertificate | None:
        return self._ownership.certificate

    @_certificate.setter
    def _certificate(self, value: FileCertificate | None) -> None:
        self._ownership.certificate = value

    @contextmanager
    def _project_ownership(self) -> Iterator[None]:
        with self.ws.transaction(
            force_reload_if=lambda: self._ownership.needs_reload(self.ws.path)
        ):
            self.project = self.ws.project
            with self._ownership.scope(self.ws):
                yield

    def _snapshot_key(self, projection: str) -> SnapshotKey:
        from podcast_mcp.gui.assembler import projection_dependencies

        proj = parse_view_projection(str(projection), default=ViewProjection.SHELL).value
        return SnapshotKey(
            str(self.ws.path.resolve()),
            file_certificate(self.ws.path),
            self._current_server_seq(),
            proj,
            projection_dependencies(self.ws),
        )

    def _before_snapshot(self, projection: str) -> sr.DocumentSnapshot:
        from podcast_mcp.gui.assembler import host_words_transcript

        cached = snapshot_cache.get(self._snapshot_key(projection))
        if cached is None:
            return self.document_snapshot(projection=projection)
        if projection == ViewProjection.SHELL:
            word_views.ensure(cached.get("state_token"), lambda: host_words_transcript(self.ws))
        return cast(sr.DocumentSnapshot, cached)

    def document_snapshot(self, *, projection: str = "shell") -> sr.DocumentSnapshot:
        """Comments + history groups + projected ProjectView / patch for peer DAW merge."""
        from podcast_mcp.gui.assembler import comments_patch, dump_project_projection

        with self._project_ownership():
            if not self._writing and self.project.document_sync.last_command is not None:
                journal_saved_command(self.store, self.project)
            certificate = self._snapshot_key(projection)
            if not self._writing and (cached := snapshot_cache.get(certificate)) is not None:
                return cast(sr.DocumentSnapshot, cached)
            server_seq = self._current_server_seq()
            hist = HistoryService(self.ws).list_entries()
            edit_head_id = self.project.history.edit_head_id()
            history = _history_wire(hist, edit_head_id)
            proj = parse_view_projection(str(projection), default=ViewProjection.SHELL)
            api_snap: dict[str, Any] = {
                "server_seq": server_seq,
                "comments": comments_for_view(self.project),
                "active_version_id": self.project.review.active_version_id,
                "history": history,
            }
            file_wire = _file_wire(self.ws.loaded_file_revision)
            if file_wire is not None:
                api_snap["file"] = file_wire
            if proj is ViewProjection.COMMENTS:
                api_snap |= comments_patch(self.ws)
                self._stage_snapshot(certificate, api_snap)
                return cast(sr.DocumentSnapshot, api_snap)
            keep_words = self._writing and proj is ViewProjection.SHELL
            dumped = dump_project_projection(
                self.ws, projection=proj, history=hist, transcript_words=keep_words
            )
            words = dumped.get("transcript")
            if keep_words:
                dumped, words = take_words(dumped)
            if proj is ViewProjection.FULL:
                without_duplicate_entries = {k: v for k, v in history.items() if k != "entries"}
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
                    dumped = {**dumped, "history": history}
                api_snap["patch"] = dumped
            self._stage_snapshot(certificate, api_snap)
            word_views.remember(api_snap.get("state_token"), words)
            return cast(sr.DocumentSnapshot, api_snap)

    def _stage_snapshot(self, key: SnapshotKey, snapshot: dict[str, Any]) -> None:
        if key != self._snapshot_key(key.projection):
            head = snapshot["server_seq"]
            snapshot.clear()
            snapshot.update(server_seq=head, resync=True)
            return
        snapshot["state_token"] = state_token(key)
        if self._writing:
            self._pending_cache = key, snapshot
        else:
            snapshot_cache.put(key, snapshot)

    def comments_snapshot(self) -> sr.DocumentSnapshot:
        """Comments + history groups without a ProjectView dump."""
        return self.document_snapshot(projection="comments")

    def _snapshot_or_resync(self, projection: str, server_seq: int) -> sr.DocumentSnapshot:
        """``projection`` snapshot, else SHELL, else a ``resync`` marker at ``server_seq``."""
        candidates = (projection, "shell") if projection != "shell" else ("shell",)
        for candidate in candidates:
            try:
                return self.document_snapshot(projection=candidate)
            except Exception:
                note = "; sending resync" if candidate == "shell" else "; falling back to shell"
                log.warning(
                    "Document %s snapshot failed at server_seq %d%s",
                    candidate,
                    server_seq,
                    note,
                    exc_info=True,
                )
        return {"server_seq": server_seq, "resync": True}

    def _history_owners(self) -> StepOwners:
        return self.ws.history().step_owners(self.ws.project)

    def _publish_applied(
        self,
        row: JournalCommandRow,
        api_snap: sr.DocumentCommandSnapshot,
        *,
        server_seq: int | None = None,
        snapshots: AppliedSnapshots | None = None,
        history_owners: StepOwners | None = None,
    ) -> sr.DocumentAppliedEvent:
        """Fan out ``Applied`` for journal ``row``. Call under the project lock (and, for a
        write, the journal write lock) so in-process subscribers see events in
        ``server_seq`` order. publish only schedules (test_hub_publish_only_schedules_delivery).
        ``server_seq`` overrides the row's seq: a collapsed cross-process event reports the head."""
        event: sr.DocumentAppliedEvent = {
            "type": "Applied",
            "plane": "document",
            "command": row,
            "snapshot": api_snap,
            "server_seq": row["server_seq"] if server_seq is None else server_seq,
        }
        published = published_applied(
            event,
            project=self.project,
            history_owners=history_owners or self._history_owners(),
            snapshots=snapshots,
        )
        get_hub().publish(self._project_key, published)
        from podcast_mcp.services.media import schedule_guest_object_prune

        schedule_guest_object_prune(self.ws.path, self.project)
        return event

    def guest_document_state(self, *, projection: str) -> sr.GuestDocumentState:
        """A guest's document snapshot and, read under the same lock, who owns the next Undo
        and Redo (``_history_owners``, which ``sanitize_guest_document_event`` turns into the
        viewer's two flags)."""
        from podcast_mcp.services.collaboration import unlink_edits

        with self._project_ownership():
            return {
                "snapshot": unlink_edits(
                    self.project, self.document_snapshot(projection=projection)
                ),
                "_history_owners": self._history_owners(),
            }

    def _discard_empty_journal(
        self,
        db_path: Path,
        *,
        remove_session_dir: bool,
        remove_artifacts_dir: bool,
    ) -> None:
        """Remove a freshly created empty ``document.db`` when its first write rolls back."""
        store = self._store
        self._store = None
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

    @contextmanager
    def _journal_write_lock(self) -> Iterator[SyncStore]:
        """The one document.db write critical section (#213, #377, #575), shared by
        ``submit`` and ``publish_document_changed`` so their lock order cannot drift:
        the project lock (``ws.transaction()``, which adopts any outside write), then a
        command a crash saved without its journal row is journaled and committed on its
        own (``journal_saved_command``), then one ``document.db`` write transaction
        (BEGIN IMMEDIATE). Never take the sqlite write lock first. Yields the store;
        ``self.project`` is the adopted project."""
        with self._project_ownership():
            db_path = document_db_path(self.project)
            created_db = not db_path.exists() and self._existing_store() is None
            session_dir = db_path.parent
            created_session_dir = created_db and not session_dir.exists()
            artifacts_dir = session_dir.parent
            created_artifacts_dir = created_session_dir and not artifacts_dir.exists()
            previous_last_command = self.project.document_sync.last_command
            store = self.store
            nested = self._writing
            if not nested:
                if journal_saved_command(store, self.project) is not None:
                    created_db = False
                self._pending_cache = None
                self._writing = True
            try:
                with store.write_transaction():
                    yield store
                if not nested and self._pending_cache:
                    key, snapshot = self._pending_cache
                    if key == self._snapshot_key(key.projection):
                        snapshot_cache.put(key, snapshot)
            except BaseException:
                if (
                    created_db
                    and not nested
                    and self.project.document_sync.last_command == previous_last_command
                ):
                    self._discard_empty_journal(
                        db_path,
                        remove_session_dir=created_session_dir,
                        remove_artifacts_dir=created_artifacts_dir,
                    )
                raise
            finally:
                if not nested:
                    self._writing = False
                    self._pending_cache = None

    def submit(
        self,
        command: DocumentCommand,
        *,
        actor: SubmitActor,
        intent: Intent | None = None,
        audience: str = "host",
        trusted_context: TrustedCommandContext = PROGRAMMATIC_COMMAND,
        include_snapshot: bool = True,
    ) -> sr.DocumentSubmitResult:
        """Apply ``command``; a disk-full, read-only or I/O failure raises ``ProjectWriteFailedError``."""
        try:
            with operation(project_ref(self.project)), acting_as(actor):
                return self._submit(
                    command,
                    actor=actor,
                    intent=intent,
                    audience=audience,
                    trusted_context=trusted_context,
                    include_snapshot=include_snapshot,
                )
        except (OSError, sqlite3.OperationalError) as exc:
            if (failure := project_write_failed(exc, self.ws.path.parent)) is not None:
                raise failure from exc
            raise

    def submit_system(
        self,
        label: str,
        fn: Callable[[EpisodeProject], _T],
        *,
        mode: SystemWriteMode = "mutate",
        client_id: str = "system",
        author: str | None = None,
        projection: str = "shell",
        history: SystemHistorySpec | None = None,
        skip_if_unchanged: bool = False,
    ) -> _T:
        """Apply a system-job mutation with dispatcher grant, journal row, and audit."""
        from podcast_mcp.services.document_sync.system_submit import submit_system_for_service

        return submit_system_for_service(
            self,
            label,
            fn,
            mode=mode,
            client_id=client_id,
            author=author,
            projection=projection,
            history=history,
            skip_if_unchanged=skip_if_unchanged,
        )

    def _append_and_publish(
        self,
        store: SyncStore,
        command: DocumentCommand,
        result_payload: Mapping[str, Any],
        *,
        snap_proj: str,
        predecessor: Predecessor,
        file_before: sr.DocumentFileWire | None,
        need_snapshot: bool,
        audience: str,
        actor: SubmitActor,
        audit: CommandAudit | None = None,
    ) -> tuple[sr.DocumentAppliedEvent, Mapping[str, Any] | None, StepOwners]:
        row, _snap, claimed = store.append_and_apply(
            command_id=command.command_id,
            client_id=command.client_id,
            client_seq=command.client_seq,
            role=command.role,
            type=command.type,
            payload={**command.payload, "result": result_payload},
            causation_id=command.causation_id,
            apply_fn=_journal_snapshot,
            empty_snap_fn=_empty_journal_snapshot,
            side_effect_fn=(
                None
                if audit is None
                else lambda conn, appended: write_command_audit(
                    conn, store.table_prefix, int(appended["server_seq"]), audit
                )
            ),
        )
        if claimed:
            raise RuntimeError("document journal row was claimed outside the project transaction")
        if audit is not None:
            row["audit"] = audit.to_wire()
        if not need_snapshot:
            built = AppliedSnapshots({"server_seq": row["server_seq"], "resync": True})
        else:
            before, replacement = predecessor.to_diff(self.ws.project)
            snap = self._snapshot_or_resync(
                snap_proj if before is not None else replacement, int(row["server_seq"])
            )
            if file_before is not None and "resync" not in snap:
                snap["file_before"] = file_before
            if before is not None and before.get("resync"):
                resync = sr.DocumentResyncSnapshot(server_seq=row["server_seq"], resync=True)
                built = AppliedSnapshots(resync, guest_snapshot=resync, editor_snapshot=resync)
            elif before is not None and "resync" not in snap:
                built = build_applied_snapshots(
                    before,
                    snap,
                    snap_proj=snap_proj,
                    server_seq=row["server_seq"],
                    need_guest_snapshot=(
                        audience == "guest" or has_guest_listeners(get_hub(), self._project_key)
                    ),
                    delta_fn=_delta_snapshot,
                    project=self.project,
                )
            else:
                built = AppliedSnapshots(snap)
        history_owners = self._history_owners()
        event = self._publish_applied(
            row, built.api_snap, snapshots=built, history_owners=history_owners
        )
        return event, built.for_actor(actor), history_owners

    def _retry_snapshot(
        self, server_seq: int, need_snapshot: bool, file_before: sr.DocumentFileWire | None
    ) -> sr.DocumentSnapshot:
        if not need_snapshot:
            return {"server_seq": server_seq, "resync": True}
        snap = self.document_snapshot(projection="shell")
        if file_before is not None and "resync" not in snap:
            snap["file_before"] = file_before
        return snap

    @gate_recheck.reruns_on_review_change
    def _submit(
        self,
        command: DocumentCommand,
        *,
        actor: SubmitActor,
        intent: Intent | None,
        audience: str,
        trusted_context: TrustedCommandContext,
        include_snapshot: bool = True,
        wait_for_room_tone: bool = True,
        credit: str | None = None,
    ) -> sr.DocumentSubmitResult:
        gate = apply_scoped_sharing_gate(
            open_gate(
                actor,
                command.type,
                intent,
                share_checked_comment=trusted_context.share_checked_comment,
                project=self.ws.project,
            ),
            command.type,
            command.payload,
            actor,
            self.ws.path,
        )
        gate = replace(gate, edit_author=credit) if credit else gate
        held, held_gate = proposals.hold_rewrite(command, gate)
        if isinstance(actor, Guest):
            from podcast_mcp.services.document_sync.capabilities import (
                authorize_document_payload,
                stamp_guest_payload,
            )

            authorize_document_payload(actor.capabilities, command.type, command.payload)
            command.payload = dict(stamp_guest_payload(command.type, command.payload))
            command.payload = dict(
                proposals.leave_agent_items_to_the_host(command, self.ws.project)
            )
        if wait_for_room_tone and proposals.applies_cuts(held, self.ws.project):
            from podcast_mcp.engines.room_tone import APPROVE_POOL_WAIT_SEC, await_room_tone_pools

            await_room_tone_pools(self.ws.project, wait_sec=APPROVE_POOL_WAIT_SEC)

        from podcast_mcp.services.document_sync.projections import projection_for_command

        if command.type in {
            "SetEnvelope",
            "FillRoomTone",
            "StripSilence",
            "ApplyDucking",
            "ApplyWordList",
            "ProposeChapter",
            "ProposeDucking",
            "ProposeEnvelope",
            "ImportMediaBatch",
        }:
            from podcast_mcp.services.document_sync.payloads import validate_payload

            command.payload = dict(validate_payload(command.type, command.payload))
        existing_store = self._existing_store()
        is_retry = (
            (spec := COMMANDS.get(command.type)) is not None
            and spec.preview is not None
            and not command.payload.get("dry_run")
            and existing_store is not None
            and existing_document_command(existing_store, held) is not None
        )
        planned = None if is_retry else dry_run_result(self.ws, command)
        if planned is not None:
            seq = _journal_server_seq(existing_store) if existing_store is not None else 0
            return build_dry_run_reply(command, planned, server_seq=seq, audience=audience)
        command, gate = held, held_gate
        snap_proj = projection_for_command(command.type).value
        rerender_lock = request_render_lock(self.ws, command, actor, existing_store)
        need_snapshot = include_snapshot or get_hub().listener_count(self._project_key) > 0
        head_before = self.ws.project.history.head_id()
        approved = proposals.approve_held(
            self, command, actor=actor, intent=intent, trusted_context=trusted_context
        )
        with rerender_lock, self._journal_write_lock() as store:
            gate_recheck.recheck_agent_review(gate, self.project)
            command = history_handlers.resolve_unguarded_history_command(
                command, self.ws.project, trusted_context
            )
            file_before = _file_wire(self.ws.loaded_file_revision)
            existing = existing_document_command(store, command)
            if existing is not None:
                if command.type == "ImportMediaBatch":
                    _cleanup_committed_import_batch(self.ws.project, command.payload)
                retry_snap = self._retry_snapshot(
                    existing["server_seq"], need_snapshot, file_before
                )
                return build_retry_reply(
                    existing,
                    retry_snap,
                    self.project,
                    self._history_owners,
                    audience=audience,
                    actor=actor,
                )
            guest_repeat = guest_comment_repeat(self.ws.project, command, trusted_context)
            if guest_repeat is not None:
                return guest_repeat_reply(command, guest_repeat, _journal_server_seq(store))
            check_expected_file(command.expected_file, file_before, project_path=self.ws.path)
            predecessor = hold_predecessor(
                command.type, self.ws.project, need_snapshot, self._before_snapshot, snap_proj
            )
            result_payload = approved or self._apply_saving_command(
                command,
                base_server_seq=_journal_server_seq(store),
                gate=gate,
                trusted_context=trusted_context,
            )
            head_after = self.ws.project.history.head_id()
            file_after = _file_wire(self.ws.loaded_file_revision)
            audit = CommandAudit(
                actor_kind=audit_kind(actor),
                actor_author=gate.audit_author,
                outcome=proposals.audit_outcome(result_payload),
                file_before={"mtime_ns": file_before["mtime_ns"], "size": file_before["size"]}
                if file_before
                else None,
                file_after={"mtime_ns": file_after["mtime_ns"], "size": file_after["size"]}
                if file_after
                else None,
            )
            event, guest_snapshot, history_owners = self._append_and_publish(
                store,
                command,
                result_payload,
                snap_proj=snap_proj,
                predecessor=predecessor,
                file_before=file_before,
                need_snapshot=need_snapshot,
                audience=audience,
                actor=actor,
                audit=audit,
            )
        return build_applied_reply(
            command,
            event,
            result_payload,
            audience=audience,
            actor=actor,
            head_before=head_before,
            head_after=head_after,
            guest_snapshot=guest_snapshot,
            history_owners=history_owners,
        )

    def publish_document_changed(
        self,
        *,
        projection: str = "shell",
        role: ClientRole = "agent",
        file_revisions: tuple[FileRevision | None, FileRevision | None, int | None] | None = None,
    ) -> sr.DocumentAppliedEvent:
        """Journal an out-of-band project mutate as an ``ExternalMutate`` row, then fan it
        out (#661).

        Advances ``server_seq`` like any other journal row, so an in-process tab's socket
        event carries the new seq and its next meta poll agrees
        (``pollSnapshotAlreadyApplied``, #657 rule A). A mutation from another process
        reaches this process's hub with nothing to publish to, but the row still commits
        to the shared ``document.db``: the GUI process's cross-process watcher
        (``services/document/cross_process_sync.py``, #695) pushes it to open tabs within about
        ``CROSS_PROCESS_POLL_S`` while a socket is open, with the 30 s meta poll as the
        fallback.

        Runs in ``_journal_write_lock``, the same critical section as ``submit``: the
        project lock, then a crash-saved command is journaled first
        (``journal_saved_command``, #575) so a seq that moves past its
        ``base_server_seq`` does not orphan it, then one ``document.db`` write
        transaction holds the row append, the snapshot and the hub publish.
        """
        with self._journal_write_lock() as store:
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
            api_snap = self._snapshot_or_resync(projection, int(row["server_seq"]))
            if file_revisions is not None and "resync" not in api_snap:
                before, after, after_ctime_ns = file_revisions
                if (
                    before is not None
                    and after is not None
                    and self.ws.loaded_file_revision == after
                    and file_certificate(self.ws.path) == (*after, after_ctime_ns)
                    and (before_wire := _file_wire(before)) is not None
                ):
                    api_snap["file_before"] = before_wire
            return self._publish_applied(row, api_snap)

    def publish_cross_process_head(
        self, after: int | None = None
    ) -> sr.DocumentAppliedEvent | None:
        """Fan out rows another process journaled to document.db (#695).

        The cross-process watcher calls this with ``after``, the head seq it saw on its last
        tick (``None`` checks the head alone). It holds ``document_submit_lock``, the
        in-process project lock that every in-process writer holds through
        ``ws.transaction()`` until its publish. Every row this process wrote is therefore
        already published (``SessionHub.unpublished_seqs``), and events stay in
        ``server_seq`` order. Foreign rows in ``(after, head]`` collapse into one
        ``Applied`` at the head seq. Its ``command`` is the newest foreign agent row, else
        the newest foreign row (``cross_process_command``). It always carries a SHELL
        snapshot, because a narrower projection would drop earlier rows' changes. Returns
        the event or ``None``.
        """
        with self._project_ownership():
            store = _existing_store_at(document_db_path(self.project), project_ref(self.project))
            if store is None:
                return None
            hub = get_hub()
            seq = _journal_server_seq(store)
            if not hub.unpublished_seqs(self._project_key, after, seq):
                return None
            api_snap = self._snapshot_or_resync("shell", seq)
            head = int(api_snap.get("server_seq") or seq)
            seqs = hub.unpublished_seqs(self._project_key, after, head)
            row = cross_process_command(store, seqs)
            if row is None:
                return None
            hub.mark_published(self._project_key, seqs)
            return self._publish_applied(row, api_snap, server_seq=head)

    def _apply(
        self,
        command: DocumentCommand,
        *,
        gate: Gate,
        trusted_context: TrustedCommandContext = PROGRAMMATIC_COMMAND,
    ) -> Mapping[str, Any]:
        from podcast_mcp.services.document_sync.capabilities import STRUCTURAL_COMMANDS
        from podcast_mcp.services.document_sync.payloads import validate_payload
        from podcast_mcp.services.document_sync.policy import (
            AGENT_CREDITED_COMMANDS,
            AUTHORED_COMMANDS,
            may_decide_exact_range,
            must_skip_unsure,
            must_skip_unsure_suggested,
            range_mode,
            range_reason,
            structural_mode,
        )

        # History moves must name the head they saw; a payload without it is refused here
        # (ValueError), never applied as an unguarded "undo the latest".
        if command.type in {
            "RestoreClipBleed",
            "ApproveEdits",
            "RejectEdits",
            "ApplySuggestedActions",
            "ApplyEditPlan",
            "ShortenWordGaps",
            "ProposeTighten",
            *history_handlers.HISTORY_COMMANDS,
        }:
            validated = dict(validate_payload(command.type, command.payload))
            command = replace(command, payload=validated)
        authorize_own_targets(gate, command.type, command.payload, self.ws)
        payload = dict(command.payload)
        shape_agent_payload(gate, command.type, payload)
        if command.type in {"ApproveEdits", "RejectEdits"}:
            payload["_allow_exact"] = may_decide_exact_range(gate) or (
                gate.row == "host_agent" and gate.verdict is Verdict.ALLOW_OWN
            )
        if command.type == "ApproveEdits":
            payload["skip_unsure"] = must_skip_unsure(
                gate, payload.get("ids"), payload.get("skip_unsure") is True
            )
        if command.type == "ApplySuggestedActions":
            payload["skip_unsure"] = must_skip_unsure_suggested(
                gate, payload.get("skip_unsure") is True
            )
        if command.type == "EditSelectedRange":
            payload = dict(validate_payload(command.type, payload))
            mode = range_mode(gate)
            payload["_range_policy"] = mode.value
            payload["_range_reason"] = range_reason(gate, mode)
            payload["_action_id"] = command.command_id
        if command.type in {
            "EditSelectedRange",
            "UpdatePendingEdit",
            "ApproveEdits",
            "CutRange",
            "DeleteClip",
            "TrimClipEdge",
            "ApplySuggestedActions",
        }:
            payload["_boundary_intent"] = trusted_context.boundary_intent
        if command.type in STRUCTURAL_COMMANDS:
            payload["_structural_mode"] = structural_mode(gate).value
        if command.type in AUTHORED_COMMANDS:
            payload["_author"] = gate.edit_author
        credit = (
            None
            if gate.guest or command.type not in AUTHORED_COMMANDS | AGENT_CREDITED_COMMANDS
            else gate.edit_author
        )
        attach_guest_comment_context(command.type, payload, trusted_context)
        if payload.get(OVERRIDE_FLAG) is True and gate.guest and not gate.guest_editor:
            raise CodedPermissionError(
                "overriding the audio checks needs the Editor capability on this share",
                code="share_capability_required",
            )
        try:
            with (
                audio_check_override(
                    (gate.audit_author if gate.guest else None) or command.client_id,
                    command.role,
                    enabled=payload.get(OVERRIDE_FLAG) is True,
                ),
                authoring_edits(credit, gate.queued_under),
            ):
                return dict(apply_command(self.ws, command.type, payload))
        except STALE_TARGET_ERRORS as exc:
            from podcast_mcp.services.document_sync.errors import DocumentConflictError

            raise DocumentConflictError.wrapping(exc, code=exc.code) from exc
        except KeyError as exc:
            from podcast_mcp.services.document_sync.errors import DocumentConflictError

            if isinstance(exc, CodedError):
                raise DocumentConflictError.wrapping(exc, code=exc.code) from exc
            raise DocumentConflictError("target not found") from exc
        except ValueError as exc:
            if names_missing_target(exc):
                from podcast_mcp.services.document_sync.errors import DocumentConflictError

                raise DocumentConflictError.wrapping(exc, code=exc.code) from exc
            raise
        except HISTORY_RERENDER_ERRORS as exc:
            # A history move with rerender=true is saved before these are raised. A 409
            # carries the "re-render the preview, do not repeat the move" advice and keeps
            # the client from replaying the move.
            from podcast_mcp.services.document_sync.errors import DocumentConflictError

            raise DocumentConflictError.wrapping(exc) from exc

    def _apply_saving_command(
        self,
        command: DocumentCommand,
        *,
        base_server_seq: int,
        gate: Gate,
        trusted_context: TrustedCommandContext = PROGRAMMATIC_COMMAND,
    ) -> Mapping[str, Any]:
        """Apply ``command``, saving it as ``document_sync.last_command`` on the same commit.

        A crash between this commit and the journal INSERT/COMMIT leaves the saved
        command for ``journal_saved_command`` to reconcile on the next submit (#575).
        """
        project = self.ws.project
        previous = project.document_sync.last_command
        before_loaded = self.ws.loaded_file_revision
        revision = project_file_revision(project)
        project.document_sync.last_command = SavedDocumentCommand(
            command_id=command.command_id,
            client_id=command.client_id,
            client_seq=command.client_seq,
            role=command.role,
            type=command.type,
            payload=copy.deepcopy(command.payload),
            causation_id=command.causation_id,
            base_server_seq=base_server_seq,
        )
        try:
            with write_grant(WriteGrantKind.DISPATCHER):
                result = self._apply(command, gate=gate, trusted_context=trusted_context)
        except BaseException:
            # A failed history render calls discard_changes; re-read the (possibly
            # reverted) in-memory project before deciding whether the commit landed.
            self.project = self.ws.project
            landed = commit_landed(self.project, revision)
            if landed is not True:
                # Never keep a record whose apply may not have landed: the next submit
                # would journal an edit that never applied.
                self.project.document_sync.last_command = previous
            if landed is None:
                # Unknown: the saved file holds the record only if the commit landed.
                # discard_changes forgets the file signature first, so even if this
                # re-read fails the next transaction() adopts the saved file.
                try:
                    self.ws.discard_changes()
                except Exception:
                    log.warning(
                        "Could not re-read the project after a failed document command",
                        exc_info=True,
                    )
                self.project = self.ws.project
            raise
        if result.get("unchanged") is True:
            self.ws.project.document_sync.last_command = previous
            return result
        log_if_saved_command_dropped(self.ws.project, command.command_id)
        self._ownership.record_commit(self.ws.path, before_loaded, self.ws.loaded_file_revision)
        return result


def notify_document_changed(project_path: str | Path, *, role: ClientRole = "agent") -> None:
    """Best-effort document fanout after MCP tool and record-landing project mutations.

    The mutation is already saved, so any failure to journal it (a lock
    timeout — ``filelock.Timeout`` is an ``OSError`` — a busy/corrupt ``document.db``, a
    project that fails to reload, a journal invariant) only logs a warning instead of
    failing the caller.

    Blocking: after the caller's own commit this waits again on the project lock (up to
    ``PROJECT_COMMIT_LOCK_TIMEOUT_SEC``) and a ``document.db`` write. Every caller today
    is a sync FastAPI handler (threadpool), a worker thread (MCP tools; the record-upload
    ACK auto-land via ``asyncio.to_thread`` in ``gui/routes/record_upload_http.py``) or
    the ``podcast record land`` / ``discard-take`` CLI process; an ``async def`` caller
    must offload it (``run_in_threadpool`` / ``asyncio.to_thread``).

    The warning logs only ``project_path``: never add payloads, share tokens or guest
    data to it.
    """
    try:
        DocumentSyncService.open(project_path).publish_document_changed(
            projection="shell", role=role
        )
    except Exception:
        log.warning("Could not journal ExternalMutate for %s", project_path, exc_info=True)


def document_server_seq_at(
    db_path: Path, *, workspace_ref: WorkspaceRef | Path | None = None
) -> int | None:
    """Journal seq of the document.db at ``db_path``: 0 when missing, ``None`` when
    unreadable (meta polls + cross-process watcher)."""

    def _read() -> int | None:
        store = _existing_store_at(
            resolve_meta_path(db_path), store_workspace(db_path, workspace_ref)
        )
        return _journal_server_seq(store) if store is not None else 0

    return best_effort_meta(_read, None, what="document server_seq", path=db_path)


def document_server_seq(project_path: str | Path) -> int | None:
    """Materialized document log seq: 0 when document.db does not exist, None when unreadable.

    Stat + document.db read only: no project parse, never creates document.db.
    Path resolution and the store read (``document_server_seq_at``) each go through
    ``best_effort_meta``. ``None`` lets the meta routes omit ``server_seq`` so a
    transient read error does not look like a seq change to the client poll. The
    caller must pass a project path it has already authorized; this helper does no authz.
    """
    return best_effort_meta(
        lambda: document_server_seq_at(
            document_db_path_for_workspace(meta_workspace_dir(project_path))
        ),
        None,
        what="document server_seq",
        path=project_path,
    )


def document_poll_meta(project_path: Path) -> sr.DocumentPollMeta:
    """Poll meta shared by host ``GET /api/project/meta`` and guest ``.../daw/meta``.

    mtime/size of episode.sharecut plus document.db's ``server_seq``, which is
    omitted when document.db cannot be read, so the client poll skips that tick.
    """
    size, mtime_ns = file_stamp(project_path).content
    meta: sr.DocumentPollMeta = {"mtime_ns": mtime_ns, "size": size}
    seq = document_server_seq(project_path)
    if seq is not None:
        meta["server_seq"] = seq
    return meta


def after_agent_mutation(project_path: str | Path | ProjectWorkspace) -> None:
    """Notify open ShareCut Studio tabs after an MCP tool or record-landing mutation
    (not document submit).

    Journals a seq-advancing ``ExternalMutate`` row (#661): in the GUI process it reaches
    tabs over the socket at the new seq, and from another process (e.g. stdio MCP or
    ``podcast record land``) only the row reaches the shared ``document.db``, so the GUI
    process's cross-process watcher (#695) pushes it to its tabs within about
    ``CROSS_PROCESS_POLL_S`` while a socket is open, with the 30 s meta poll as the
    fallback.

    Always journals ``role="agent"``, record landing included: landing (GUI auto-land,
    host Retry land, CLI/MCP ``record land`` / ``discard-take``) is a server-side action
    no viewer submitted. The journal role is audit-only: clients never branch on it, and
    guests see only ``{type}``.
    """
    path = project_path.path if isinstance(project_path, ProjectWorkspace) else project_path
    notify_document_changed(path)
