"""Reply-level facts attached to Applied document commands for host and guest callers."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, Literal, NotRequired

from typing_extensions import TypedDict

from podcast_mcp.edits.edit_log import (
    GUEST_LOCAL_RESTORE_MESSAGE,
    GUEST_UNRESTORABLE_MUTE_MESSAGE,
    LOCAL_RESTORE_REQUIRES_HISTORY,
    OVERLAPPED_BY_UNRESTORABLE_MUTE,
)
from podcast_mcp.edits.source_removals import guest_hold_reason, plain_label
from podcast_mcp.services.document_sync.commands import DocumentCommand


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


class _ReviewResult(TypedDict):
    count: int
    held: list[_ReviewHeld]
    approved_ids: NotRequired[list[str]]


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
        held.append({"id": str(row["id"]), "label": label, "reason": reason})
    review: _ReviewResult = {"count": count, "held": held}
    if "approved_ids" in result:
        review["approved_ids"] = [str(i) for i in result["approved_ids"]]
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
