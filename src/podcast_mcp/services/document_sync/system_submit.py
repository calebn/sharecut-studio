"""System-initiated document mutations routed through the document dispatcher (#3115)."""

from __future__ import annotations

import copy
import logging
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from typing import Any, Literal, TypeVar, cast
from uuid import uuid4

from podcast_mcp.models import EpisodeProject, SavedDocumentCommand
from podcast_mcp.models.actor import System
from podcast_mcp.pipeline.run_dependencies import DependencyFacet
from podcast_mcp.project.history.author import share_history_author
from podcast_mcp.project.history.rollback import RollbackOutcome
from podcast_mcp.project.merge import project_merge_data
from podcast_mcp.project.store import WriteGrantKind, commit_landed, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.actor import audit_author, audit_kind, journal_role
from podcast_mcp.services.document_sync.applied_snapshots import (
    AppliedSnapshots,
    Predecessor,
    _delta_snapshot,
    build_applied_snapshots,
    hold_system_predecessor,
)
from podcast_mcp.services.document_sync.expected_file import note_render_metadata_save
from podcast_mcp.services.document_sync.service import (
    DocumentSyncService,
    _empty_journal_snapshot,
    _file_wire,
    _journal_server_seq,
    _journal_snapshot,
    document_db_path,
    journal_saved_command,
    log_if_saved_command_dropped,
)
from podcast_mcp.services.document_sync.service_results import DocumentFileWire
from podcast_mcp.services.document_sync.snapshot_cache import file_certificate
from podcast_mcp.services.session_sync import (
    CommandAudit,
    SyncStore,
    get_hub,
    write_command_audit,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import (
    FileRevision,
    project_commit_lock,
    project_file_revision,
)
from podcast_mcp.util.workspace_admission import operation, project_ref
from podcast_mcp.util.write_failure import project_write_failed

log = logging.getLogger(__name__)

T = TypeVar("T")

SYSTEM_MUTATION = "SystemMutation"
"""Journal ``type`` for system-job project mutations submitted via ``submit_system``."""

SystemWriteMode = Literal["mutate", "save", "save_merged"]

# Passive playback-cache metadata saves never alter editorial state.
_CACHE_METADATA_CLIENTS = frozenset({"system:proxy", "system:review_media"})


class SkipSystemMutation(Exception):
    """Signal from a ``submit_system`` callback that nothing needs to be saved or journaled."""

    def __init__(self, result: Any = None) -> None:
        super().__init__("system mutation skipped")
        self.result = result


class _NoOpSystemMutation(Exception):
    """Internal rollback sentinel so ``_system_write_lock`` cleans up an empty ``document.db``."""

    def __init__(self, result: Any) -> None:
        super().__init__("system mutation no-op")
        self.result = result


@dataclass(frozen=True)
class SystemHistorySpec:
    """Optional history metadata for ``submit_system`` mutations."""

    before: str | None = None
    after: str | None = None
    operation: str | None = None
    params: dict[str, Any] | None = None
    on_failure: Callable[[RollbackOutcome], None] | None = None
    required_facets: frozenset[DependencyFacet] | None = None


def _project_data_without_last_command(project: EpisodeProject) -> Mapping[str, Any]:
    data = project_merge_data(project)
    sync = data.get("document_sync")
    if isinstance(sync, dict):
        data["document_sync"] = {key: value for key, value in sync.items() if key != "last_command"}
    return data


@contextmanager
def _project_lock_scope(svc: DocumentSyncService, *, adopt: bool) -> Iterator[EpisodeProject]:
    """Acquire project ownership in the global lock order (project lock before SQLite write)."""
    ws = svc.ws
    if not adopt:
        with project_commit_lock(ws.project), share_history_author(ws.share_author):
            saved = ws._store.load()
            try:
                yield saved
            finally:
                svc.project = ws.project
                svc._certificate = None
        return

    with ws.transaction(
        force_reload_if=lambda: (
            svc._certificate is not None and file_certificate(ws.path) != svc._certificate
        )
    ):
        svc.project = ws.project
        adopted = file_certificate(ws.path)
        try:
            yield ws.project
        finally:
            svc.project = ws.project
            svc._certificate = adopted if file_certificate(ws.path) == adopted else None


@contextmanager
def _system_write_lock(
    svc: DocumentSyncService, *, adopt: bool
) -> Iterator[tuple[SyncStore, EpisodeProject]]:
    """Document write critical section for system jobs, matching ``_journal_write_lock`` order."""
    with _project_lock_scope(svc, adopt=adopt) as reconcile_project:
        db_path = document_db_path(svc.project)
        created_db = not db_path.exists() and svc._existing_store() is None
        session_dir = db_path.parent
        created_session_dir = created_db and not session_dir.exists()
        artifacts_dir = session_dir.parent
        created_artifacts_dir = created_session_dir and not artifacts_dir.exists()
        previous_last_command = svc.ws.project.document_sync.last_command
        store = svc.store
        nested = svc._writing
        if not nested:
            if journal_saved_command(store, reconcile_project) is not None:
                created_db = False
            svc._pending_cache = {}
            svc._writing = True
        try:
            with store.write_transaction():
                yield store, reconcile_project
            if not nested:
                svc._cache_pending()
        except BaseException:
            if (
                created_db
                and not nested
                and svc.ws.project.document_sync.last_command == previous_last_command
            ):
                svc._discard_empty_journal(
                    db_path,
                    remove_session_dir=created_session_dir,
                    remove_artifacts_dir=created_artifacts_dir,
                )
            raise
        finally:
            if not nested:
                svc._writing = False
                svc._pending_cache = {}


def _run_write_mode(
    svc: DocumentSyncService,
    label: str,
    fn: Callable[[EpisodeProject], T],
    *,
    mode: SystemWriteMode,
    saved_command: SavedDocumentCommand,
    history: SystemHistorySpec | None,
    skip_if_unchanged: bool,
) -> tuple[T, FileRevision | None]:
    ws = svc.ws
    previous = ws.project.document_sync.last_command
    revision = project_file_revision(ws.project)
    before_data = (
        _project_data_without_last_command(ws.project)
        if mode == "save" and skip_if_unchanged
        else None
    )
    if mode != "save_merged":
        ws.project.document_sync.last_command = saved_command
    try:
        with write_grant(WriteGrantKind.DISPATCHER):
            if mode == "mutate":
                spec = history or SystemHistorySpec()
                result = ws.mutate(
                    spec.before or f"before {label}",
                    spec.after or f"after {label}",
                    fn,
                    operation=spec.operation,
                    params=spec.params,
                    on_failure=spec.on_failure,
                )
                return result, ws.loaded_file_revision
            if mode == "save":
                result = fn(ws.project)
                if (
                    before_data is not None
                    and _project_data_without_last_command(ws.project) == before_data
                ):
                    ws.project.document_sync.last_command = previous
                    raise _NoOpSystemMutation(result)
                ws.save()
                return result, ws.loaded_file_revision
            if mode == "save_merged":
                result = fn(ws.project)
                after_label = history.after if history is not None else None
                required_facets = history.required_facets if history is not None else None
                merged_rev = ws.save_merged(
                    history_label=after_label,
                    last_command=saved_command,
                    required_facets=required_facets,
                )
                return result, merged_rev
            raise CodedValueError(
                f"Unsupported system write mode: {mode!r}",
                code="invalid_system_write_mode",
            )
    except _NoOpSystemMutation:
        raise
    except SkipSystemMutation as skipped:
        svc.project = ws.project
        if commit_landed(svc.project, revision) is not True:
            svc.project.document_sync.last_command = previous
        raise _NoOpSystemMutation(skipped.result) from None
    except BaseException:
        svc.project = ws.project
        landed = commit_landed(svc.project, revision)
        if landed is not True:
            svc.project.document_sync.last_command = previous
        if landed is None:
            try:
                ws.discard_changes()
            except Exception:
                log.warning(
                    "Could not re-read the project after a failed system mutation",
                    exc_info=True,
                )
            svc.project = ws.project
        raise


def _journal_and_publish(
    svc: DocumentSyncService,
    store: SyncStore,
    *,
    command_id: str,
    actor: System,
    payload: Mapping[str, Any],
    projection: str,
    predecessor: Predecessor | None,
    file_before: DocumentFileWire | None,
    file_after: DocumentFileWire | None,
) -> None:
    audit = CommandAudit(
        actor_kind=audit_kind(actor),
        actor_author=audit_author(actor),
        outcome="applied",
        file_before={"mtime_ns": file_before["mtime_ns"], "size": file_before["size"]}
        if file_before is not None
        else None,
        file_after={"mtime_ns": file_after["mtime_ns"], "size": file_after["size"]}
        if file_after is not None
        else None,
    )
    row, _snap, claimed = store.append_and_apply(
        command_id=command_id,
        client_id=actor.client_id,
        client_seq=None,
        role=journal_role(actor),
        type=SYSTEM_MUTATION,
        payload=dict(payload),
        causation_id=None,
        apply_fn=_journal_snapshot,
        empty_snap_fn=_empty_journal_snapshot,
        side_effect_fn=lambda conn, appended: write_command_audit(
            conn, store.table_prefix, int(appended["server_seq"]), audit
        ),
    )
    if claimed:
        raise RuntimeError("document journal row was claimed outside the project transaction")
    row["audit"] = audit.to_wire()
    svc.project = svc.ws.project
    seq = int(row["server_seq"])
    if predecessor is None:
        built = AppliedSnapshots({"server_seq": row["server_seq"], "resync": True})
    else:
        after = partial(svc._snapshot_or_resync, server_seq=seq, file_before=file_before)
        if (replacement := predecessor.replaced_by(svc.ws.project)) is not None:
            built = AppliedSnapshots(after(replacement))
        else:
            built = build_applied_snapshots(
                predecessor,
                after,
                snap_proj=projection,
                server_seq=seq,
                need_guest_snapshot=svc._guests_read("host"),
                delta_fn=_delta_snapshot,
                project=svc.ws.project,
                path=str(svc.ws.path.resolve()),
            )
    svc._publish_applied(row, built.api_snap, snapshots=built)


def submit_system_for_service(
    svc: DocumentSyncService,
    label: str,
    fn: Callable[[EpisodeProject], T],
    *,
    mode: SystemWriteMode = "mutate",
    client_id: str = "system",
    author: str | None = None,
    projection: str = "shell",
    history: SystemHistorySpec | None = None,
    skip_if_unchanged: bool = False,
    on_committed: Callable[[FileRevision | None], None] | None = None,
) -> T:
    """Apply a system-job project write on ``svc`` with dispatcher grant, journal row, and audit."""
    actor = System(client_id=client_id, author=author)
    payload: dict[str, Any] = {"label": label, "projection": projection}
    adopt = mode != "save_merged"
    try:
        with operation(project_ref(svc.project)):
            try:
                with _system_write_lock(svc, adopt=adopt) as (store, before_project):
                    before_rev = (
                        svc.ws.loaded_file_revision
                        if adopt
                        else project_file_revision(svc.ws.project)
                    )
                    file_before = _file_wire(before_rev)
                    base_seq = _journal_server_seq(store)
                    need_snapshot = get_hub().listener_count(svc._project_key) > 0
                    predecessor = (
                        hold_system_predecessor(
                            svc,
                            need_snapshot=True,
                            projection=projection,
                            before_project=before_project,
                            adopt=adopt,
                        )
                        if need_snapshot
                        else None
                    )
                    command_id = uuid4().hex
                    saved_command = SavedDocumentCommand(
                        command_id=command_id,
                        client_id=actor.client_id,
                        client_seq=None,
                        role=journal_role(actor),
                        type=SYSTEM_MUTATION,
                        payload=copy.deepcopy(payload),
                        causation_id=None,
                        base_server_seq=base_seq,
                    )
                    result, after_rev = _run_write_mode(
                        svc,
                        label,
                        fn,
                        mode=mode,
                        saved_command=saved_command,
                        history=history,
                        skip_if_unchanged=skip_if_unchanged,
                    )
                    if client_id in _CACHE_METADATA_CLIENTS and adopt:
                        note_render_metadata_save(svc.ws.path, before_rev, after_rev)
                    if on_committed is not None:
                        on_committed(after_rev)
                    log_if_saved_command_dropped(svc.ws.project, command_id)
                    _journal_and_publish(
                        svc,
                        store,
                        command_id=command_id,
                        actor=actor,
                        payload=payload,
                        projection=projection,
                        predecessor=predecessor,
                        file_before=file_before,
                        file_after=_file_wire(after_rev),
                    )
                    return result
            except _NoOpSystemMutation as noop:
                return cast(T, noop.result)
    except (OSError, sqlite3.OperationalError) as exc:
        if (failure := project_write_failed(exc, svc.ws.path.parent)) is not None:
            raise failure from exc
        raise


def submit_system_mutation(
    ws: ProjectWorkspace,
    label: str,
    fn: Callable[[EpisodeProject], T],
    *,
    mode: SystemWriteMode = "mutate",
    client_id: str = "system",
    author: str | None = None,
    projection: str = "shell",
    history: SystemHistorySpec | None = None,
    skip_if_unchanged: bool = False,
    on_committed: Callable[[FileRevision | None], None] | None = None,
) -> T:
    """Apply a system-job project write on ``ws`` through ``DocumentSyncService.submit_system``."""
    return submit_system_for_service(
        DocumentSyncService(ws),
        label,
        fn,
        mode=mode,
        client_id=client_id,
        author=author,
        projection=projection,
        history=history,
        skip_if_unchanged=skip_if_unchanged,
        on_committed=on_committed,
    )
