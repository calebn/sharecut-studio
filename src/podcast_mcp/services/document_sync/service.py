"""Document sync authority - typed commands → services → log → fanout."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypeVar, cast

from podcast_mcp.edits.comments import comments_for_view
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.actor import Intent, SubmitActor, acting_as
from podcast_mcp.models.history import StepOwners
from podcast_mcp.project.store import commit_landed
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import gate_recheck, proposals
from podcast_mcp.services.document_sync import service_results as sr
from podcast_mcp.services.document_sync.applied_snapshots import (
    AppliedSnapshots,
    Predecessor,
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
from podcast_mcp.services.document_sync.guest_deltas import GuestDeltas
from podcast_mcp.services.document_sync.journal_file import (
    open_existing_journal,
    write_failure_of,
)
from podcast_mcp.services.document_sync.policy import Gate, open_submit_gate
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
from podcast_mcp.services.document_sync.reply_facts import build_dry_run_reply
from podcast_mcp.services.document_sync.service_apply import (
    STALE_TARGET_ERRORS as STALE_TARGET_ERRORS,
)
from podcast_mcp.services.document_sync.service_apply import (
    SnapshotBuildTarget,
    SubmitHooks,
    SubmitPlan,
    append_journal_and_build_snapshots,
    await_room_tone_pool_if_needed,
    execute_apply_command,
    execute_submit_under_lock,
    prepare_guest_submit,
    run_saving_command,
    validate_submit_payload,
)
from podcast_mcp.services.document_sync.service_journal import (
    EXTERNAL_MUTATE,
    EXTERNAL_MUTATE_CLIENT_ID,
    _journal_server_seq,
    _store_for,
    assemble_document_snapshot,
    attach_open_certificate,
    discard_empty_journal_files,
    document_db_path,
    document_db_path_for_workspace,
    document_hub_key,
    document_submit_lock,
    existing_document_command,
    flush_pending_snapshots,
    has_precorrect_report_entry,
    journal_creation_flags,
    journal_saved_command,
    log_if_saved_command_dropped,
    notify_document_changed_best_effort,
    preview_command_result,
    publish_applied_event,
    publish_external_mutate,
    publish_foreign_head,
    resolve_snapshot_or_resync,
    rollback_empty_journal_if_needed,
    stage_snapshot_entry,
)
from podcast_mcp.services.document_sync.service_journal import (
    _empty_journal_snapshot as _empty_journal_snapshot,
)
from podcast_mcp.services.document_sync.service_journal import _history_wire as _history_wire
from podcast_mcp.services.document_sync.service_journal import (
    _journal_snapshot as _journal_snapshot,
)
from podcast_mcp.services.document_sync.service_journal import _open_store as _open_store
from podcast_mcp.services.document_sync.snapshot_cache import (
    FileCertificate,
    OwnershipGuard,
    SnapshotKey,
    file_certificate,
    resolve_cached_snapshot_wire,
    snapshot_cache,
)
from podcast_mcp.services.document_sync.word_views import view_with_words
from podcast_mcp.services.session_sync import (
    CommandAudit,
    JournalCommandRow,
    SyncStore,
    best_effort_meta,
    cached_sync_store_if_exists,
    get_hub,
    meta_workspace_dir,
    resolve_meta_path,
    store_workspace,
)
from podcast_mcp.util.batch_scope import frozen_state
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.project_state import FileRevision
from podcast_mcp.util.workspace_admission import WorkspaceRef, operation, project_ref

if TYPE_CHECKING:
    from podcast_mcp.services.document_sync.system_submit import SystemHistorySpec, SystemWriteMode

__all__ = [
    "EXTERNAL_MUTATE",
    "EXTERNAL_MUTATE_CLIENT_ID",
    "STALE_TARGET_ERRORS",
    "DocumentSyncService",
    "after_agent_mutation",
    "document_db_path",
    "document_db_path_for_workspace",
    "document_hub_key",
    "document_poll_meta",
    "document_server_seq",
    "document_server_seq_at",
    "document_submit_lock",
    "dry_run_result",
    "dump_projection_in_place",
    "dump_projection_locked",
    "existing_document_command",
    "journal_saved_command",
    "log_if_saved_command_dropped",
    "notify_document_changed",
]

log = logging.getLogger(__name__)
_T = TypeVar("_T")
_file_wire = sr.file_wire


def _existing_store_at(
    db_path: Path, workspace_ref: WorkspaceRef | Path | None = None
) -> SyncStore | None:
    """Cached store for ``db_path`` without creating document.db."""
    return open_existing_journal(db_path, workspace_ref)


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


class DocumentSyncService:
    """Submit → handler registry → append document log → fanout Applied."""

    def __init__(self, ws: ProjectWorkspace) -> None:
        self.ws = ws
        self.project = ws.project
        self._store: SyncStore | None = None
        self._project_key = document_hub_key(ws.project)
        self._ownership = OwnershipGuard(ws)
        self._pending_cache: dict[SnapshotKey, dict[str, Any]] = {}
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
            service._certificate = attach_open_certificate(
                path, service.ws.loaded_file_revision, before
            )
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
        return has_precorrect_report_entry(self.ws.project, self._existing_store(), command_id)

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
            force_reload_if=lambda: self._ownership.needs_reload(self.ws.path, ws=self.ws)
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
        cached = snapshot_cache.get(self._snapshot_key(projection))
        return (
            cast(sr.DocumentSnapshot, cached)
            if cached is not None
            else self.document_snapshot(projection=projection)
        )

    def document_snapshot(self, *, projection: str = "shell") -> sr.DocumentSnapshot:
        """Comments + history groups + projected ProjectView / patch for peer DAW merge."""
        from podcast_mcp.gui.assembler import comments_patch, dump_project_projection

        with self._project_ownership():
            if not self._writing and self.project.document_sync.last_command is not None:
                journal_saved_command(self.store, self.project)
            with frozen_state():
                certificate = self._snapshot_key(projection)
                if not self._writing and (cached := snapshot_cache.get(certificate)) is not None:
                    return cast(sr.DocumentSnapshot, cached)
                server_seq = self._current_server_seq()
                proj = parse_view_projection(str(projection), default=ViewProjection.SHELL)
                return assemble_document_snapshot(
                    self.ws,
                    projection=proj.value,
                    server_seq=server_seq,
                    writing=self._writing,
                    certificate=certificate,
                    stage_fn=self._stage_snapshot,
                    comments_patch_fn=comments_patch,
                    dump_projection_fn=dump_project_projection,
                    view_with_words_fn=view_with_words,
                    comments_for_view_fn=comments_for_view,
                )

    def _stage_snapshot(self, key: SnapshotKey, snapshot: dict[str, Any]) -> None:
        stage_snapshot_entry(
            key,
            snapshot,
            current_key_fn=self._snapshot_key,
            writing=self._writing,
            pending_cache=self._pending_cache,
            server_seq_fn=self._current_server_seq,
        )

    def _cache_pending(self) -> None:
        flush_pending_snapshots(self._pending_cache, self._snapshot_key)

    def comments_snapshot(self) -> sr.DocumentSnapshot:
        """Comments + history groups without a ProjectView dump."""
        return self.document_snapshot(projection="comments")

    def _snapshot_or_resync(
        self, projection: str, server_seq: int, file_before: sr.DocumentFileWire | None = None
    ) -> sr.DocumentSnapshot:
        """``projection`` snapshot, else SHELL, else a ``resync`` marker at ``server_seq``."""
        return resolve_snapshot_or_resync(
            projection,
            server_seq,
            file_before,
            document_snapshot_fn=lambda candidate: self.document_snapshot(projection=candidate),
        )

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
        """Fan out ``Applied`` for journal ``row`` under the project/journal locks."""
        return publish_applied_event(
            row,
            api_snap,
            project_key=self._project_key,
            project=self.project,
            workspace_path=self.ws.path,
            hub=get_hub(),
            history_owners=history_owners or self._history_owners(),
            server_seq=server_seq,
            snapshots=snapshots,
            published_applied_fn=published_applied,
        )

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
        discard_empty_journal_files(
            store,
            db_path,
            remove_session_dir=remove_session_dir,
            remove_artifacts_dir=remove_artifacts_dir,
        )

    @contextmanager
    def _journal_write_lock(self) -> Iterator[SyncStore]:
        """Serialize ``document.db`` writes under the project lock (#213, #377, #575)."""
        with self._project_ownership():
            db_path = document_db_path(self.project)
            created_db, created_session_dir, created_artifacts_dir = journal_creation_flags(
                db_path, self._existing_store()
            )
            previous_last_command = self.project.document_sync.last_command
            store = self.store
            nested = self._writing
            if not nested:
                if journal_saved_command(store, self.project) is not None:
                    created_db = False
                self._pending_cache = {}
                self._writing = True
            try:
                with store.write_transaction():
                    yield store
                if not nested:
                    self._cache_pending()
            except BaseException:
                rollback_empty_journal_if_needed(
                    self.project,
                    db_path,
                    previous_last_command,
                    created_db=created_db,
                    nested=nested,
                    created_session_dir=created_session_dir,
                    created_artifacts_dir=created_artifacts_dir,
                    discard_fn=self._discard_empty_journal,
                )
                raise
            finally:
                if not nested:
                    self._writing = False
                    self._pending_cache = {}

    def submit(
        self,
        command: DocumentCommand,
        *,
        actor: SubmitActor,
        intent: Intent | None = None,
        audience: str = "host",
        trusted_context: TrustedCommandContext = PROGRAMMATIC_COMMAND,
        include_snapshot: bool = True,
        client_retries: bool = False,
    ) -> sr.DocumentSubmitResult:
        """Apply ``command``; a disk-full, read-only or I/O failure raises ``ProjectWriteFailedError``.

        ``client_retries``: the caller sends the command again itself on
        ``room_tone_measuring``, so it is refused without the long wait.
        """
        try:
            with operation(project_ref(self.project)), acting_as(actor):
                return self._submit(
                    command,
                    actor=actor,
                    intent=intent,
                    audience=audience,
                    trusted_context=trusted_context,
                    include_snapshot=include_snapshot,
                    client_retries=client_retries,
                )
        except (OSError, sqlite3.OperationalError) as exc:
            if (failure := write_failure_of(exc, self.ws.path, command.command_id)) is not None:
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

    def _guests_read(self, audience: str) -> bool:
        return audience == "guest" or has_guest_listeners(get_hub(), self._project_key)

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
        audit: CommandAudit | None = None,
    ) -> tuple[sr.DocumentAppliedEvent, GuestDeltas | None, StepOwners]:
        row, built = append_journal_and_build_snapshots(
            store,
            command,
            result_payload,
            target=SnapshotBuildTarget(
                project=self.project,
                snap_proj=snap_proj,
                predecessor=predecessor,
                file_before=file_before,
                need_snapshot=need_snapshot,
                guests_read=self._guests_read(audience),
                path=str(self.ws.path.resolve()),
            ),
            snapshot_or_resync_fn=self._snapshot_or_resync,
            delta_fn=_delta_snapshot,
            audit=audit,
        )
        history_owners = self._history_owners()
        event = self._publish_applied(
            row, built.api_snap, snapshots=built, history_owners=history_owners
        )
        return event, built.guest_deltas, history_owners

    def _retry_snapshot(
        self, server_seq: int, need_snapshot: bool, file_before: sr.DocumentFileWire | None
    ) -> sr.DocumentSnapshot:
        if not need_snapshot:
            return {"server_seq": server_seq, "resync": True}
        return self._snapshot_or_resync("shell", server_seq, file_before)

    def _plan_dry_run(
        self,
        command: DocumentCommand,
        held: DocumentCommand,
        existing_store: SyncStore | None,
        *,
        audience: str,
    ) -> sr.DocumentDryRunReply | sr.GuestDocumentSubmitReply | None:
        is_retry = (
            (spec := COMMANDS.get(command.type)) is not None
            and spec.preview is not None
            and not command.payload.get("dry_run")
            and existing_store is not None
            and existing_document_command(existing_store, held) is not None
        )
        planned = None if is_retry else dry_run_result(self.ws, command)
        if planned is None:
            return None
        seq = _journal_server_seq(existing_store) if existing_store is not None else 0
        return build_dry_run_reply(command, planned, server_seq=seq, audience=audience)

    def _submit_under_lock(
        self,
        command: DocumentCommand,
        *,
        actor: SubmitActor,
        gate: Gate,
        audience: str,
        trusted_context: TrustedCommandContext,
        plan: SubmitPlan,
    ) -> Callable[[], sr.DocumentSubmitResult]:
        hooks = SubmitHooks(
            existing_command=existing_document_command,
            retry_snapshot=self._retry_snapshot,
            history_owners=self._history_owners,
            hold_predecessor=partial(hold_predecessor, self),
            apply_saving=self._apply_saving_command,
            append_and_publish=self._append_and_publish,
        )
        return execute_submit_under_lock(
            self.ws,
            self.store,
            command,
            actor=actor,
            gate=gate,
            audience=audience,
            trusted_context=trusted_context,
            plan=plan,
            hooks=hooks,
        )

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
        client_retries: bool = False,
        credit: str | None = None,
    ) -> sr.DocumentSubmitResult:
        from podcast_mcp.services.document_sync.projections import projection_for_command

        gate, trusted_context = open_submit_gate(
            actor, command, intent, trusted_context, self.ws, credit
        )
        held, held_gate = proposals.hold_rewrite(command, gate)
        prepare_guest_submit(actor, command, self.ws.project)
        await_room_tone_pool_if_needed(
            held,
            self.ws.project,
            wait_for_room_tone=wait_for_room_tone,
            client_retries=client_retries,
        )
        validate_submit_payload(command)
        existing_store = self._existing_store()
        if (
            dry_run := self._plan_dry_run(command, held, existing_store, audience=audience)
        ) is not None:
            return dry_run
        command, gate = held, held_gate
        snap_proj = projection_for_command(command.type).value
        rerender_lock = request_render_lock(self.ws, command, actor, existing_store)
        need_snapshot = include_snapshot or get_hub().listener_count(self._project_key) > 0
        plan = SubmitPlan(
            snap_proj=snap_proj,
            need_snapshot=need_snapshot,
            head_before=self.ws.project.history.head_id(),
            approved=proposals.approve_held(
                self, command, actor=actor, intent=intent, trusted_context=trusted_context
            ),
        )
        with rerender_lock, self._journal_write_lock():
            build_reply = self._submit_under_lock(
                command,
                actor=actor,
                gate=gate,
                audience=audience,
                trusted_context=trusted_context,
                plan=plan,
            )
        return build_reply()

    def publish_document_changed(
        self,
        *,
        projection: str = "shell",
        role: ClientRole = "agent",
        file_revisions: tuple[FileRevision | None, FileRevision | None, int | None] | None = None,
    ) -> sr.DocumentAppliedEvent:
        """Journal an out-of-band mutate as ``ExternalMutate`` and fan it out (#661, #695)."""
        with self._journal_write_lock() as store:
            return publish_external_mutate(
                store,
                self.ws,
                projection=projection,
                role=role,
                file_revisions=file_revisions,
                snapshot_or_resync_fn=self._snapshot_or_resync,
                publish_applied_fn=self._publish_applied,
                guests_read=self._guests_read("host"),
            )

    def publish_cross_process_head(
        self, after: int | None = None
    ) -> sr.DocumentAppliedEvent | None:
        """Fan out rows another process journaled to document.db (#695)."""
        with self._project_ownership():
            store = _existing_store_at(document_db_path(self.project), project_ref(self.project))
            if store is None:
                return None
            return publish_foreign_head(
                store,
                self._project_key,
                after,
                hub=get_hub(),
                snapshot_or_resync_fn=self._snapshot_or_resync,
                publish_applied_fn=self._publish_applied,
            )

    def _apply(
        self,
        command: DocumentCommand,
        *,
        gate: Gate,
        trusted_context: TrustedCommandContext = PROGRAMMATIC_COMMAND,
    ) -> Mapping[str, Any]:
        return execute_apply_command(
            self.ws,
            command,
            gate=gate,
            trusted_context=trusted_context,
            apply_fn=apply_command,
        )

    def _apply_saving_command(
        self,
        command: DocumentCommand,
        *,
        base_server_seq: int,
        gate: Gate,
        trusted_context: TrustedCommandContext = PROGRAMMATIC_COMMAND,
    ) -> Mapping[str, Any]:
        """Apply ``command``, saving it as ``document_sync.last_command`` on the same commit."""
        try:
            return run_saving_command(
                self.ws,
                command,
                base_server_seq=base_server_seq,
                gate=gate,
                trusted_context=trusted_context,
                apply_caller=self._apply,
                commit_landed_fn=commit_landed,
                record_commit_fn=self._ownership.record_commit,
                log_dropped_fn=log_if_saved_command_dropped,
                log_target=log,
            )
        except BaseException:
            self.project = self.ws.project
            raise


def notify_document_changed(
    project_path: str | Path, *, projection: str = "shell", role: ClientRole = "agent"
) -> None:
    """Best-effort ``ExternalMutate`` fanout after MCP/record mutations (#661, #695)."""
    notify_document_changed_best_effort(
        project_path, open_service_fn=DocumentSyncService.open, projection=projection, role=role
    )


def dry_run_result(ws: ProjectWorkspace, command: DocumentCommand) -> Mapping[str, Any] | None:
    """What ``command`` returns without changing anything, or None when it is a real edit."""
    return preview_command_result(ws, command, commands=COMMANDS)


def document_server_seq_at(
    db_path: Path, *, workspace_ref: WorkspaceRef | Path | None = None
) -> int | None:
    """Journal seq of ``db_path``: 0 when missing, ``None`` when unreadable."""

    def _read() -> int | None:
        # A poll writes nothing, so it leaves a damaged journal to the next reader of the episode.
        store = cached_sync_store_if_exists(
            resolve_meta_path(db_path),
            workspace_ref=store_workspace(db_path, workspace_ref),
            verify=True,
        )
        return _journal_server_seq(store) if store is not None else 0

    return best_effort_meta(_read, None, what="document server_seq", path=db_path)


def document_server_seq(project_path: str | Path) -> int | None:
    """Stat + document.db read only (no project parse); returns 0 if absent, ``None`` on read error."""
    return best_effort_meta(
        lambda: document_server_seq_at(
            document_db_path_for_workspace(meta_workspace_dir(project_path))
        ),
        None,
        what="document server_seq",
        path=project_path,
    )


def document_poll_meta(project_path: Path) -> sr.DocumentPollMeta:
    """Poll meta shared by host ``GET /api/project/meta`` and guest ``.../daw/meta``."""
    size, mtime_ns = file_stamp(project_path).content
    meta: sr.DocumentPollMeta = {"mtime_ns": mtime_ns, "size": size}
    seq = document_server_seq(project_path)
    if seq is not None:
        meta["server_seq"] = seq
    return meta


def after_agent_mutation(project_path: str | Path | ProjectWorkspace) -> None:
    """Notify open ShareCut Studio tabs after an MCP tool or record-landing mutation (#661, #695)."""
    path = project_path.path if isinstance(project_path, ProjectWorkspace) else project_path
    notify_document_changed(path)
