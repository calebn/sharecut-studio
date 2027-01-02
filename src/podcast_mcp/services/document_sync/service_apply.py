"""Command preparation, execution, and crash-safe apply helpers for DocumentSyncService."""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from podcast_mcp.edits.audio_check_override import OVERRIDE_FLAG, audio_check_override
from podcast_mcp.edits.bleed_restore_targets import BleedRestoreChangedError
from podcast_mcp.edits.clip_auto_reduction import ClipAutoReductionChangedError
from podcast_mcp.edits.clip_fades import ClipFadeChangedError
from podcast_mcp.edits.clip_gain import ClipGainChangedError
from podcast_mcp.edits.decisions import PendingEditChangedError
from podcast_mcp.edits.edit_author import authoring_edits
from podcast_mcp.edits.range_target import RangeChangedError
from podcast_mcp.edits.transcript_correct import TranscriptTextChangedError
from podcast_mcp.edits.transcript_timing import TranscriptTimingChangedError
from podcast_mcp.models import EpisodeProject, SavedDocumentCommand
from podcast_mcp.models.actor import Guest, SubmitActor
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.models.history import StepOwners
from podcast_mcp.project.history import StaleHistoryError
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document import (
    HISTORY_RERENDER_ERRORS,
    FeedFieldChangedError,
    TrackNamesChangedError,
    digest_feed_baseline,
)
from podcast_mcp.services.document_sync import gate_recheck, proposals
from podcast_mcp.services.document_sync import service_results as sr
from podcast_mcp.services.document_sync.actor import audit_kind
from podcast_mcp.services.document_sync.agent_forms import shape_agent_payload
from podcast_mcp.services.document_sync.applied_snapshots import (
    AppliedSnapshots,
    Predecessor,
    build_applied_snapshots,
)
from podcast_mcp.services.document_sync.commands import (
    PROGRAMMATIC_COMMAND,
    DocumentCommand,
    TrustedCommandContext,
)
from podcast_mcp.services.document_sync.errors import names_missing_target
from podcast_mcp.services.document_sync.expected_file import check_expected_file
from podcast_mcp.services.document_sync.guest_deltas import GuestDeltas
from podcast_mcp.services.document_sync.handlers import history as history_handlers
from podcast_mcp.services.document_sync.handlers.comments import (
    attach_guest_comment_context,
    guest_comment_repeat,
    guest_repeat_reply,
)
from podcast_mcp.services.document_sync.own_items import authorize_own_targets
from podcast_mcp.services.document_sync.policy import Gate
from podcast_mcp.services.document_sync.reply_facts import (
    build_applied_reply,
    build_dry_run_reply,
    build_retry_reply,
)
from podcast_mcp.services.document_sync.service_journal import (
    _cleanup_committed_import_batch,
    _empty_journal_snapshot,
    _journal_server_seq,
    _journal_snapshot,
    existing_document_command,
)
from podcast_mcp.services.session_sync import (
    CommandAudit,
    JournalCommandRow,
    SyncStore,
    write_command_audit,
)
from podcast_mcp.util.coded_error import CodedError, CodedPermissionError
from podcast_mcp.util.project_state import FileRevision, project_file_revision

if TYPE_CHECKING:
    from podcast_mcp.services.app import ProjectWorkspace

# Domain errors meaning "the client's view of the target is stale": each is a 409 conflict,
# raised before mutation, history, or the command log (#650). They subclass ValueError, so
# ``execute_apply_command`` must catch them before its generic ValueError branch.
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
    FeedFieldChangedError,
    TrackNamesChangedError,
)

_VALIDATED_SUBMIT_COMMANDS = frozenset(
    {
        "SetEnvelope",
        "FillRoomTone",
        "StripSilence",
        "ApplyDucking",
        "ApplyWordList",
        "ProposeChapter",
        "ProposeDucking",
        "ProposeEnvelope",
        "ImportMediaBatch",
    }
)

_PREVALIDATED_APPLY_COMMANDS = frozenset(
    {
        "RestoreClipBleed",
        "ApproveEdits",
        "RejectEdits",
        "ApplySuggestedActions",
        "ApplyEditPlan",
        "ShortenWordGaps",
        "ProposeTighten",
        *history_handlers.HISTORY_COMMANDS,
    }
)

_BOUNDARY_INTENT_COMMANDS = frozenset(
    {
        "EditSelectedRange",
        "UpdatePendingEdit",
        "ApproveEdits",
        "CutRange",
        "DeleteClip",
        "TrimClipEdge",
        "ApplySuggestedActions",
    }
)


def prepare_guest_submit(
    actor: SubmitActor, command: DocumentCommand, project: EpisodeProject
) -> None:
    """Authorize and sanitize a guest submission payload on ``command``."""
    if not isinstance(actor, Guest):
        return
    from podcast_mcp.services.document_sync.capabilities import (
        authorize_document_payload,
        stamp_guest_payload,
    )

    authorize_document_payload(actor.capabilities, command.type, command.payload)
    command.payload = dict(stamp_guest_payload(command.type, command.payload))
    command.payload = dict(proposals.leave_agent_items_to_the_host(command, project))


def await_room_tone_pool_if_needed(
    held: DocumentCommand,
    project: EpisodeProject,
    *,
    wait_for_room_tone: bool,
    client_retries: bool,
) -> None:
    """Wait briefly for extracted room-tone pools before cut-applying commands."""
    if not (wait_for_room_tone and proposals.applies_cuts(held, project)):
        return
    from podcast_mcp.engines import room_tone_pool as pool

    wait_sec = pool.APPROVE_POOL_RETRYING_WAIT_SEC if client_retries else pool.APPROVE_POOL_WAIT_SEC
    pool.await_room_tone_pools(project, wait_sec=wait_sec)


def validate_submit_payload(command: DocumentCommand) -> None:
    """Normalize and validate schema payloads for typed structural submit commands."""
    if command.type in {"SetFeedField", "ClearFeedField"}:
        command.payload = dict(digest_feed_baseline(command.payload))
    if command.type not in _VALIDATED_SUBMIT_COMMANDS:
        return
    from podcast_mcp.services.document_sync.payloads import validate_payload

    command.payload = dict(validate_payload(command.type, command.payload))


def plan_dry_run(
    command: DocumentCommand,
    held: DocumentCommand,
    existing_store: SyncStore | None,
    *,
    audience: str,
    dry_run_fn: Callable[[DocumentCommand], Mapping[str, Any] | None],
) -> sr.DocumentDryRunReply | sr.GuestDocumentSubmitReply | None:
    """The reply to a submit that only previews, or None when it goes on to apply."""
    from podcast_mcp.services.document_sync.registry import COMMANDS

    is_retry = (
        (spec := COMMANDS.get(command.type)) is not None
        and spec.preview is not None
        and not command.payload.get("dry_run")
        and existing_store is not None
        and existing_document_command(existing_store, held) is not None
    )
    planned = None if is_retry else dry_run_fn(command)
    if planned is None:
        return None
    seq = _journal_server_seq(existing_store) if existing_store is not None else 0
    return build_dry_run_reply(command, planned, server_seq=seq, audience=audience)


def build_command_audit(
    actor: SubmitActor,
    gate: Gate,
    result_payload: Mapping[str, Any],
    *,
    file_before: sr.DocumentFileWire | None,
    file_after: sr.DocumentFileWire | None,
) -> CommandAudit:
    return CommandAudit(
        actor_kind=audit_kind(actor),
        actor_author=gate.audit_author,
        outcome=proposals.audit_outcome(result_payload),
        file_before=(
            {"mtime_ns": file_before["mtime_ns"], "size": file_before["size"]}
            if file_before
            else None
        ),
        file_after=(
            {"mtime_ns": file_after["mtime_ns"], "size": file_after["size"]} if file_after else None
        ),
    )


def _prepare_apply_payload(
    ws: ProjectWorkspace,
    command: DocumentCommand,
    *,
    gate: Gate,
    trusted_context: TrustedCommandContext,
) -> tuple[Mapping[str, Any], str | None]:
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
    if command.type in _PREVALIDATED_APPLY_COMMANDS:
        validated = dict(validate_payload(command.type, command.payload))
        command = replace(command, payload=validated)
    authorize_own_targets(gate, command.type, command.payload, ws)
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
    if command.type in _BOUNDARY_INTENT_COMMANDS:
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
    return payload, credit


def execute_apply_command(
    ws: ProjectWorkspace,
    command: DocumentCommand,
    *,
    gate: Gate,
    trusted_context: TrustedCommandContext = PROGRAMMATIC_COMMAND,
    apply_fn: Callable[[ProjectWorkspace, str, dict[str, Any]], Mapping[str, Any]],
) -> Mapping[str, Any]:
    """Validate/shape payload, apply through ``apply_fn``, and map domain conflict errors."""
    payload, credit = _prepare_apply_payload(
        ws, command, gate=gate, trusted_context=trusted_context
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
            return dict(apply_fn(ws, command.type, dict(payload)))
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


def run_saving_command(
    ws: ProjectWorkspace,
    command: DocumentCommand,
    *,
    base_server_seq: int,
    gate: Gate,
    trusted_context: TrustedCommandContext = PROGRAMMATIC_COMMAND,
    apply_caller: Callable[..., Mapping[str, Any]],
    commit_landed_fn: Callable[[EpisodeProject, FileRevision | None], bool | None],
    record_commit_fn: Callable[[Path, FileRevision | None, FileRevision | None], None],
    log_dropped_fn: Callable[[EpisodeProject, str], None],
    log_target: logging.Logger,
) -> Mapping[str, Any]:
    """Apply ``command``, saving ``document_sync.last_command`` atomically on the commit."""
    project = ws.project
    previous = project.document_sync.last_command
    before_loaded = ws.loaded_file_revision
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
            result = apply_caller(command, gate=gate, trusted_context=trusted_context)
    except BaseException:
        # A failed history render calls discard_changes; re-read the (possibly
        # reverted) in-memory project before deciding whether the commit landed.
        current_project = ws.project
        landed = commit_landed_fn(current_project, revision)
        if landed is not True:
            # Never keep a record whose apply may not have landed: the next submit
            # would journal an edit that never applied.
            current_project.document_sync.last_command = previous
        if landed is None:
            # Unknown: the saved file holds the record only if the commit landed.
            # discard_changes forgets the file signature first, so even if this
            # re-read fails the next transaction() adopts the saved file.
            try:
                ws.discard_changes()
            except Exception:
                log_target.warning(
                    "Could not re-read the project after a failed document command",
                    exc_info=True,
                )
        raise
    if result.get("unchanged") is True:
        ws.project.document_sync.last_command = previous
        return result
    log_dropped_fn(ws.project, command.command_id)
    record_commit_fn(ws.path, before_loaded, ws.loaded_file_revision)
    return result


@dataclass(frozen=True)
class SubmitPlan:
    snap_proj: str
    need_snapshot: bool
    head_before: str
    approved: Mapping[str, Any] | None


@dataclass(frozen=True)
class SnapshotBuildTarget:
    project: EpisodeProject
    snap_proj: str
    predecessor: Predecessor
    file_before: sr.DocumentFileWire | None
    need_snapshot: bool
    guests_read: bool
    path: str


@dataclass(frozen=True)
class SubmitHooks:
    """Service callbacks kept in ``service`` namespace for monkeypatches and locks."""

    existing_command: Callable[[SyncStore, DocumentCommand], JournalCommandRow | None]
    retry_snapshot: Callable[[int, bool, sr.DocumentFileWire | None], sr.DocumentSnapshot]
    history_owners: Callable[[], StepOwners]
    hold_predecessor: Callable[[str, bool, str], Predecessor]
    apply_saving: Callable[..., Mapping[str, Any]]
    append_and_publish: Callable[
        ..., tuple[sr.DocumentAppliedEvent, GuestDeltas | None, StepOwners]
    ]


def append_journal_and_build_snapshots(
    store: SyncStore,
    command: DocumentCommand,
    result_payload: Mapping[str, Any],
    *,
    target: SnapshotBuildTarget,
    snapshot_or_resync_fn: Callable[..., sr.DocumentSnapshot],
    delta_fn: Callable[..., sr.DocumentDeltaSnapshot | sr.DocumentResyncSnapshot],
    audit: CommandAudit | None = None,
) -> tuple[JournalCommandRow, AppliedSnapshots]:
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
    after = partial(
        snapshot_or_resync_fn, server_seq=int(row["server_seq"]), file_before=target.file_before
    )
    if not target.need_snapshot:
        built = AppliedSnapshots({"server_seq": row["server_seq"], "resync": True})
    elif (replacement := target.predecessor.replaced_by(target.project)) is not None:
        built = AppliedSnapshots(after(replacement))
    else:
        built = build_applied_snapshots(
            target.predecessor,
            after,
            snap_proj=target.snap_proj,
            server_seq=row["server_seq"],
            need_guest_snapshot=target.guests_read,
            delta_fn=delta_fn,
            project=target.project,
            path=target.path,
        )
    return row, built


def execute_submit_under_lock(
    ws: ProjectWorkspace,
    store: SyncStore,
    command: DocumentCommand,
    *,
    actor: SubmitActor,
    gate: Gate,
    audience: str,
    trusted_context: TrustedCommandContext,
    plan: SubmitPlan,
    hooks: SubmitHooks,
) -> Callable[[], sr.DocumentSubmitResult]:
    """Apply and publish under the caller's lock; the returned call builds the reply.

    Call it after the lock is released: an Editor's reply builds its guest delta.
    """
    project = ws.project
    gate_recheck.recheck_agent_review(gate, project)
    command = history_handlers.resolve_unguarded_history_command(command, project, trusted_context)
    file_before = sr.file_wire(ws.loaded_file_revision)
    existing = hooks.existing_command(store, command)
    if existing is not None:
        if command.type == "ImportMediaBatch":
            _cleanup_committed_import_batch(project, command.payload)
        retry_snap = hooks.retry_snapshot(existing["server_seq"], plan.need_snapshot, file_before)
        retry = build_retry_reply(
            existing, retry_snap, project, hooks.history_owners, audience=audience, actor=actor
        )
        return lambda: retry
    guest_repeat = guest_comment_repeat(project, command, trusted_context)
    if guest_repeat is not None:
        repeat = guest_repeat_reply(command, guest_repeat, _journal_server_seq(store))
        return lambda: repeat
    check_expected_file(command.expected_file, file_before, project_path=ws.path)
    predecessor = hooks.hold_predecessor(command.type, plan.need_snapshot, plan.snap_proj)
    result_payload = plan.approved or hooks.apply_saving(
        command,
        base_server_seq=_journal_server_seq(store),
        gate=gate,
        trusted_context=trusted_context,
    )
    head_after = ws.project.history.head_id()
    file_after = sr.file_wire(ws.loaded_file_revision)
    audit = build_command_audit(
        actor, gate, result_payload, file_before=file_before, file_after=file_after
    )
    event, guest_deltas, history_owners = hooks.append_and_publish(
        store,
        command,
        result_payload,
        snap_proj=plan.snap_proj,
        predecessor=predecessor,
        file_before=file_before,
        need_snapshot=plan.need_snapshot,
        audience=audience,
        audit=audit,
    )
    return partial(
        build_applied_reply,
        command,
        event,
        result_payload,
        audience=audience,
        actor=actor,
        head_before=plan.head_before,
        head_after=head_after,
        host_can_undo=(
            ws.history().status(ws.project).can_undo
            if audience == "host" and head_after != plan.head_before
            else None
        ),
        guest_deltas=guest_deltas,
        history_owners=history_owners,
    )
