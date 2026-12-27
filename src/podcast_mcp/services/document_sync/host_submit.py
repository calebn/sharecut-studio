"""Submit typed document commands from host MCP and CLI (shared journal with the GUI)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from podcast_mcp.models import EditMode
from podcast_mcp.models.actor import HostAgent, Intent, current_host_actor
from podcast_mcp.models.history import HISTORY_ROOT_ID
from podcast_mcp.project.history import StaleHistoryError
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HISTORY_RERENDER_ERRORS
from podcast_mcp.services.document_sync.actor import guest_actor, journal_role
from podcast_mcp.services.document_sync.commands import (
    PROGRAMMATIC_COMMAND,
    UNGUARDED_HISTORY_COMMAND,
    DocumentCommand,
    DocumentCommandType,
    TrustedCommandContext,
)
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.services.document_sync.handlers.history import UNGUARDED_HISTORY_MOVES
from podcast_mcp.services.document_sync.held import raise_if_held
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.services.document_sync.service import DocumentSyncService
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError

if TYPE_CHECKING:
    from podcast_mcp.services.document import (
        SegmentInsertApplied,
        SegmentInsertPreview,
        SegmentUpdateApplied,
        SegmentUpdatePreview,
    )


def submit_host_document_command(
    project_path: str | Path,
    command_type: DocumentCommandType,
    payload: Mapping[str, Any] | None = None,
    *,
    client_id: str | None = None,
    command_id: str | None = None,
    intent: Intent | None = None,
    include_snapshot: bool = True,
    trusted_context: TrustedCommandContext = PROGRAMMATIC_COMMAND,
) -> Mapping[str, Any]:
    """Apply via DocumentSyncService so the GUI sees the same command log."""
    if (
        trusted_context.allow_unguarded_history_move
        and command_type in UNGUARDED_HISTORY_MOVES
        and (payload is None or payload.get("expected_head_id") is None)
    ):
        validated_map = validate_payload(
            command_type, {**(payload or {}), "expected_head_id": HISTORY_ROOT_ID}
        )
        validated = {k: v for k, v in validated_map.items() if k != "expected_head_id"}
    else:
        validated = dict(validate_payload(command_type, payload))
    ws = ProjectWorkspace.open(project_path)
    svc = DocumentSyncService(ws)
    actor = current_host_actor()
    if client_id is not None:
        actor = replace(actor, client_id=client_id)
    cmd = DocumentCommand(
        type=command_type,
        payload=validated,
        client_id=actor.client_id,
        role=journal_role(actor),
        client_seq=None,  # server-assigned: separate CLI/MCP processes never collide
    )
    if command_id is not None:
        if not command_id:
            raise CodedValueError("command_id must be nonempty", code="command_id_empty")
        cmd.command_id = command_id
    reply = cast(
        dict[str, Any],
        svc.submit(
            cmd,
            actor=actor,
            intent=intent,
            trusted_context=trusted_context,
            include_snapshot=include_snapshot,
        ),
    )
    result = host_command_result(reply)
    if (
        isinstance(actor, HostAgent)
        and result.get("status") == "held"
        and result["decision_id"]
        not in {e.id for e in ProjectWorkspace.open(project_path).project.edit_decisions}
    ):
        raise CodedValueError(
            "The host already decided this request (approved, rejected or undone). "
            "Check list_edit_decisions_tool or history before sending it again.",
            code="proposal_already_decided",
        )
    raise_if_held(actor, result)
    return reply


def host_command_result(reply: Mapping[str, Any]) -> Mapping[str, Any]:
    """The handler result inside a submit reply (``command.payload.result``)."""
    return ((reply.get("command") or {}).get("payload") or {}).get("result") or {}


def submit_host_command_result(
    project_path: str | Path,
    command_type: DocumentCommandType,
    payload: Mapping[str, Any] | None = None,
    *,
    client_id: str | None = None,
    intent: Intent | None = None,
    trusted_context: TrustedCommandContext = PROGRAMMATIC_COMMAND,
) -> Mapping[str, Any]:
    """Submit one host command and return the handler's own result."""
    return host_command_result(
        submit_host_document_command(
            project_path,
            command_type,
            payload,
            client_id=client_id,
            intent=intent,
            include_snapshot=False,
            trusted_context=trusted_context,
        )
    )


def submit_host_history_command(
    project_path: str | Path,
    command_type: DocumentCommandType,
    payload: dict[str, Any],
    *,
    unguarded: bool = False,
    client_id: str | None = None,
) -> Mapping[str, Any]:
    """Submit a host history command and restore its domain exception on conflict."""
    trusted_context = UNGUARDED_HISTORY_COMMAND if unguarded else PROGRAMMATIC_COMMAND
    try:
        return submit_host_command_result(
            project_path,
            command_type,
            payload,
            client_id=client_id,
            trusted_context=trusted_context,
        )
    except DocumentConflictError as exc:
        cause = exc.__cause__
        if isinstance(cause, BaseException) and isinstance(
            cause, (StaleHistoryError, *HISTORY_RERENDER_ERRORS)
        ):
            raise cause from None
        raise


def submit_guest_comment_command(
    ws: ProjectWorkspace,
    share: Mapping[str, Any],
    command_type: DocumentCommandType,
    payload: dict[str, Any],
    *,
    trusted_context: TrustedCommandContext = PROGRAMMATIC_COMMAND,
    author: str | None = None,
) -> Mapping[str, Any]:
    """Submit a capability-checked guest comment command through the document dispatcher."""
    validated = dict(validate_payload(command_type, payload))
    share_id = str(share["id"])
    cmd = DocumentCommand(
        type=command_type,
        payload=validated,
        client_id=f"guest:{share_id}",
        role="guest",
        client_seq=None,
    )
    try:
        reply = DocumentSyncService(ws).submit(
            cmd,
            actor=guest_actor(share, cmd.client_id, author),
            trusted_context=replace(trusted_context, share_checked_comment=True),
            include_snapshot=False,
        )
    except DocumentConflictError as exc:
        if exc.code in ("comment_not_found", "action_item_not_found"):
            raise CodedKeyError(str(exc), code=exc.code) from exc
        if exc.code in ("track_not_found", "edit_not_found"):
            raise CodedValueError(str(exc), code=exc.code) from exc
        raise
    return host_command_result(reply)


def submit_paste_segment(
    project_path: str | Path,
    insert_at: float,
    clipboard: Mapping[str, Any],
    *,
    mode: EditMode,
    client_id: str | None = None,
) -> Mapping[str, Any]:
    """Paste a ``copy_segment`` clipboard at ``insert_at`` in ``mode``, as Studio Paste does.

    The only place host agents build ``PasteSegment``, so a payload change lands here once.
    """
    payload = {
        "insert_at": insert_at,
        "duration": clipboard.get("duration"),
        "extracts": clipboard.get("extracts"),
        "mode": mode.value,
        **({"levels": clipboard["levels"]} if clipboard.get("levels") else {}),
    }
    return submit_host_command_result(project_path, "PasteSegment", payload, client_id=client_id)


def submit_segment_insert(
    project_path: str | Path,
    segment_id: str,
    at: object,
    *,
    version: int | None = None,
    dry_run: bool = False,
    client_id: str | None = None,
    placement: str = "ripple",
    expected_revision: str | None = None,
) -> SegmentInsertPreview | SegmentInsertApplied:
    """Insert a library segment (or report what an insert would move), for the CLI and MCP.

    ``at`` is ``start``, ``end`` or seconds, parsed by one function for every caller; ``end``
    is read under the document lock when the insert runs, and in the same way for a dry run.
    The version is pinned here, so the journaled command names the audio that went in even if
    a newer version is saved later. A dry run reads the project in place and writes nothing,
    not even a legacy file rename. ``placement`` is ``ripple`` (default) or ``own_lane``, which
    moves nothing and puts the segment on new tracks; only ``own_lane`` is sent in the command.
    A dry run reports ``timeline_revision``; pass it back as ``expected_revision`` and the insert
    is refused with ``segment_timeline_changed`` if the timeline changed in between (a dry run
    ignores ``expected_revision``).
    Errors: see ``insert_saved_segment``, plus ``segment_version_invalid`` and
    ``segment_placement_invalid``.
    """
    from podcast_mcp.segments.position import parse_placement, parse_position
    from podcast_mcp.segments.store import SegmentStore
    from podcast_mcp.services.document import SegmentInsertApplied, preview_segment_insert

    store = SegmentStore()
    position = parse_position(at)
    pinned = store.resolve_version(segment_id, version)
    placement = parse_placement(placement)
    if dry_run:
        return preview_segment_insert(
            ProjectWorkspace.open(project_path, adopt=False),
            segment_id,
            position,
            version=pinned,
            store=store,
            placement=placement,
        )
    reply = submit_host_document_command(
        project_path,
        "InsertSegment",
        {
            "segment_id": segment_id,
            "at": position,
            "version": pinned,
            **({} if placement == "ripple" else {"placement": placement}),
            **({} if expected_revision is None else {"expected_revision": expected_revision}),
        },
        client_id=client_id,
    )
    return SegmentInsertApplied.model_validate(
        {**host_command_result(reply), "history_head_id": reply.get("history_head_id")}
    )


def submit_segment_update(
    project_path: str | Path,
    clip_id: str,
    version: int,
    *,
    dry_run: bool = True,
    expected_revision: str | None = None,
    client_id: str | None = None,
) -> SegmentUpdatePreview | SegmentUpdateApplied:
    """Preview a replacement, or apply the exact reviewed version to one clip."""
    from podcast_mcp.services.document import SegmentUpdateApplied, preview_segment_update

    if dry_run:
        return preview_segment_update(
            ProjectWorkspace.open(project_path, adopt=False), clip_id, version
        )
    if expected_revision is None:
        raise CodedValueError(
            "Preview the segment update first and pass its revision.",
            code="segment_update_preview_required",
        )
    reply = submit_host_document_command(
        project_path,
        "UpdateSegment",
        {"clip_id": clip_id, "version": version, "expected_revision": expected_revision},
        client_id=client_id,
    )
    return SegmentUpdateApplied.model_validate(host_command_result(reply))
