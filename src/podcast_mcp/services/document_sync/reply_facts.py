"""Reply-level facts attached to Applied document commands for host and guest callers."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from typing import Any, Literal, NotRequired, cast

from typing_extensions import TypedDict

from podcast_mcp.edits.edit_log import (
    GUEST_LOCAL_RESTORE_MESSAGE,
    GUEST_UNRESTORABLE_MUTE_MESSAGE,
    LOCAL_RESTORE_REQUIRES_HISTORY,
    OVERLAPPED_BY_UNRESTORABLE_MUTE,
)
from podcast_mcp.edits.source_removals import guest_hold_reason, plain_label
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.actor import Guest, SubmitActor
from podcast_mcp.models.history import StepOwners
from podcast_mcp.services.document_sync import service_results as sr
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.guest_deltas import GuestDeltas
from podcast_mcp.services.document_sync.held import held_reply_facts
from podcast_mcp.services.session_sync import JournalCommandRow


class RestoreConflictsAsk(TypedDict, total=False):
    restore_conflicts: list[dict[str, Any]]


def _restore_conflicts(
    command: DocumentCommand, result: Mapping[str, Any], audience: str
) -> RestoreConflictsAsk:
    """The conflicts of a refused Restore at the top of the reply, which a guest's
    sanitized ``command`` no longer carries. A guest has no History to send them to, so a
    cut that only History can undo reads in the guest's own words."""
    if command.type != "RestoreAppliedEdit" or result.get("status") != "conflict":
        return {}
    conflicts = result["conflicts"]
    if audience == "guest":
        guest_words = {
            LOCAL_RESTORE_REQUIRES_HISTORY: GUEST_LOCAL_RESTORE_MESSAGE,
            OVERLAPPED_BY_UNRESTORABLE_MUTE: GUEST_UNRESTORABLE_MUTE_MESSAGE,
        }
        conflicts = [
            {**row, "message": guest_words[row["code"]]} if row.get("code") in guest_words else row
            for row in conflicts
        ]
    return {"restore_conflicts": conflicts}


class _ReviewHeld(TypedDict):
    id: str
    label: str
    reason: str
    code: NotRequired[str]


class _ReviewResult(TypedDict):
    count: int
    held: list[_ReviewHeld]
    approved_ids: NotRequired[list[str]]
    dropped_chapter_titles: NotRequired[list[str]]


class ReviewReplyAsk(TypedDict, total=False):
    review_result: _ReviewResult


def _review_reply_facts(command_type: str, result: object, audience: str) -> ReviewReplyAsk:
    """How many edits an Approve or Reject decided, and which cuts Approve left pending.

    A guest's sanitized ``command`` carries no result, so the page reads this top-level fact
    for both audiences. A guest's rows read in the plain words of a refusal and never carry
    the hold code.
    """
    if command_type not in {"ApproveEdits", "RejectEdits"} or not isinstance(result, Mapping):
        return {}
    count = result.get("count")
    if isinstance(count, bool) or not isinstance(count, int):
        return {}
    guest = audience == "guest"
    held: list[_ReviewHeld] = []
    for row in result.get("held") or []:
        reason = str(row["reason"])
        label = str(row["label"])
        if guest:
            reason = guest_hold_reason(str(row.get("code") or ""), reason)
            label = plain_label(label)
        kept: _ReviewHeld = {"id": str(row["id"]), "label": label, "reason": reason}
        if not guest and row.get("code"):
            kept["code"] = str(row["code"])
        held.append(kept)
    review: _ReviewResult = {"count": count, "held": held}
    if "approved_ids" in result:
        review["approved_ids"] = [str(i) for i in result["approved_ids"]]
    dropped = result.get("dropped_chapter_titles")
    if isinstance(dropped, list) and dropped:
        review["dropped_chapter_titles"] = [str(title) for title in dropped]
    return {"review_result": review}


class _SplitPiece(TypedDict):
    track_id: str
    clip_id: str


class _SplitOutcome(TypedDict):
    kind: Literal["split", "suggested"]
    times: list[float]
    pieces: NotRequired[list[_SplitPiece]]


class _SplitReplyFacts(TypedDict, total=False):
    split_outcome: _SplitOutcome


def _split_reply_facts(
    command_type: str, result: object, target_track_ids: object = None
) -> _SplitReplyFacts:
    if command_type != "SplitAtTime" or not isinstance(result, Mapping):
        return {}
    operation = result.get("operation")
    if operation == "propose_split":
        edits = result.get("edits")
        if not isinstance(edits, list) or any(not isinstance(edit, Mapping) for edit in edits):
            return {}
        raw_times = [edit.get("start") for edit in edits]
        kind: Literal["split", "suggested"] = "suggested"
    elif operation == "split_clips_at":
        raw_times = result["split_times"] if "split_times" in result else [result.get("at_time")]
        kind = "split"
    else:
        return {}
    if not isinstance(raw_times, list) or not raw_times:
        return {}
    times: list[float] = []
    for value in raw_times:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return {}
        try:
            time = float(value)
        except OverflowError:
            return {}
        if not math.isfinite(time) or time < 0:
            return {}
        times.append(time)
    outcome: _SplitOutcome = {"kind": kind, "times": times}
    raw_pieces = result.get("first_right_pieces")
    if kind == "split" and isinstance(raw_pieces, list) and raw_pieces:
        pieces: list[_SplitPiece] = []
        clips: set[str] = set()
        for piece in raw_pieces:
            if not isinstance(piece, Mapping) or set(piece) != {"track_id", "clip_id"}:
                break
            tid, cid = piece["track_id"], piece["clip_id"]
            if (
                not isinstance(tid, str)
                or not tid
                or not isinstance(cid, str)
                or not cid
                or cid in clips
                or (
                    isinstance(target_track_ids, list)
                    and target_track_ids
                    and tid not in target_track_ids
                )
            ):
                break
            pieces.append({"track_id": tid, "clip_id": cid})
            clips.add(cid)
        else:
            outcome["pieces"] = pieces
    return {"split_outcome": outcome}


def _stored_asks(row: Mapping[str, Any]) -> sr.StoredConfirmationAsk:
    """The confirmation a journaled command asked for, so a retry shows it again.

    A command that asked to confirm changed nothing; its first reply carried the ask
    beside the event, and a retry that lost that reply (a timeout) must get it too.
    """
    result = (row.get("payload") or {}).get("result")
    ask = result.get("needs_confirmation") if isinstance(result, dict) else None
    return {"needs_confirmation": ask} if ask is not None else {}


def build_dry_run_reply(
    command: DocumentCommand,
    planned: Mapping[str, Any],
    *,
    server_seq: int,
    audience: str,
) -> sr.DocumentDryRunReply | sr.GuestDocumentSubmitReply:
    """Build a non-mutating dry-run or planned-conflict reply for ``submit``."""
    reply: dict[str, Any] = {
        "ok": True,
        "type": "Applied",
        "command": {
            "command_id": command.command_id,
            "client_id": command.client_id,
            "client_seq": command.client_seq,
            "role": command.role,
            "type": command.type,
            "payload": {**command.payload, "result": planned},
            "server_seq": server_seq,
        },
        "server_seq": server_seq,
        **_restore_conflicts(command, planned, audience),
    }
    if command.payload.get("dry_run"):
        reply["dry_run"] = True
    if audience == "guest":
        from podcast_mcp.services.collaboration import sanitize_guest_document_event

        return cast(sr.GuestDocumentSubmitReply, sanitize_guest_document_event(reply))
    return cast(sr.DocumentDryRunReply, reply)


def _caps(actor: SubmitActor | None) -> list[str] | None:
    return sorted(actor.capabilities) if isinstance(actor, Guest) else None


def build_retry_reply(
    existing: JournalCommandRow,
    retry_snap: sr.DocumentSnapshot,
    project: EpisodeProject,
    history_owners_fn: Callable[[], StepOwners],
    *,
    audience: str,
    actor: SubmitActor | None = None,
) -> sr.DocumentRetryReply | sr.GuestDocumentSubmitReply:
    """Build an idempotent retry reply from an already-journaled command row."""
    payload = existing.get("payload") or {}
    retry_reply: dict[str, Any] = {
        "ok": True,
        "type": "Applied",
        "command": existing,
        "snapshot": retry_snap,
        "server_seq": existing["server_seq"],
        "idempotent": True,
        **_stored_asks(existing),
        **_review_reply_facts(str(existing["type"]), payload.get("result"), audience),
        **_split_reply_facts(
            str(existing["type"]), payload.get("result"), payload.get("track_ids")
        ),
    }
    if audience == "guest":
        from podcast_mcp.services.collaboration import (
            host_only_comment_ids,
            sanitize_guest_document_event,
            unlink_edits,
        )

        retry_reply["snapshot"] = unlink_edits(project, retry_snap)
        sanitized = sanitize_guest_document_event(
            retry_reply,
            capabilities=_caps(actor),
            private_comments=host_only_comment_ids(project),
        )
        return cast(
            sr.GuestDocumentSubmitReply,
            {**sanitized, "_history_owners": history_owners_fn()},
        )
    return cast(sr.DocumentRetryReply, retry_reply)


def build_applied_reply(
    command: DocumentCommand,
    event: sr.DocumentAppliedEvent,
    result_payload: Mapping[str, Any],
    *,
    audience: str,
    actor: SubmitActor | None = None,
    head_before: str | None,
    head_after: str | None,
    guest_deltas: GuestDeltas | None,
    history_owners: StepOwners,
    project: EpisodeProject,
) -> sr.DocumentSubmitAppliedReply | sr.GuestDocumentSubmitReply:
    """Build the host or guest reply for a newly applied and journaled command."""
    confirmation = result_payload.get("needs_confirmation")
    asks: dict[str, Any] = {"needs_confirmation": confirmation} if confirmation is not None else {}
    asks.update(held_reply_facts(result_payload))
    asks.update(_restore_conflicts(command, result_payload, audience))
    asks.update(_review_reply_facts(command.type, result_payload, audience))
    asks.update(_split_reply_facts(command.type, result_payload, command.payload.get("track_ids")))
    moved = {"history_head_id": head_after if head_after != head_before else None}
    if result_payload.get("guest_step") is True:
        asks["guest_step"] = True
    if audience == "guest":
        from podcast_mcp.services.collaboration import (
            host_only_comment_ids,
            sanitize_guest_document_event,
        )

        guest = {"_guest_deltas": guest_deltas} if guest_deltas is not None else {}
        sanitized = sanitize_guest_document_event(
            {**event, **guest},
            capabilities=_caps(actor),
            private_comments=host_only_comment_ids(project),
        )
        return cast(
            sr.GuestDocumentSubmitReply,
            {"ok": True, **sanitized, "_history_owners": history_owners, **asks, **moved},
        )
    return cast(sr.DocumentSubmitAppliedReply, {"ok": True, **event, **asks, **moved})
