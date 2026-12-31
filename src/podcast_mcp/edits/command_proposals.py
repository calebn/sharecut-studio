from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from podcast_mcp.edits.edit_log_archive import archive_decision
from podcast_mcp.models import (
    CommandProposal,
    EditDecision,
    EditDecisionType,
    EditTimebase,
    EpisodeProject,
)
from podcast_mcp.models.history import HISTORY_ROOT_ID, LISTING_OPERATION, HistoryEntry
from podcast_mcp.util.coded_error import CodedValueError

PROPOSE_OPERATION = "propose_command"
APPROVE_OPERATION = "approve_command"


def _new_id(project: EpisodeProject) -> str:
    used = {decision.id for decision in project.edit_decisions}
    while (candidate := f"cmd_{uuid.uuid4().hex[:8]}") in used:
        continue
    return candidate


def propose_command(
    project: EpisodeProject,
    *,
    command_type: str,
    payload: Mapping[str, Any],
    proposed_command_id: str,
    summary: str,
    overrides_audio_checks: bool,
    span: Sequence[float] | None,
    track_ids: Sequence[str],
    author: str,
) -> EditDecision:
    start, end = (float(span[0]), float(span[1])) if span else (0.0, 0.0)
    decision = EditDecision(
        id=_new_id(project),
        track_id=track_ids[0] if track_ids else None,
        track_ids=list(track_ids) or None,
        type=EditDecisionType.COMMAND,
        start=start,
        end=end,
        timebase=EditTimebase.TIMELINE,
        reason=summary,
        author=author,
        review_required=True,
        applied=False,
        command_proposal=CommandProposal(
            command_type=command_type,
            payload=dict(payload),
            proposed_command_id=proposed_command_id,
            base_head_id=project.history.head_id(),
            summary=summary,
            overrides_audio_checks=overrides_audio_checks,
        ),
    )
    project.edit_decisions.append(decision)
    return decision


def settle_command(project: EpisodeProject, decision: EditDecision) -> bool:
    """Take an approved command off the list; it may have taken itself off already."""
    decision = next((e for e in project.edit_decisions if e.id == decision.id), decision)
    proposal = decision.command_proposal
    if proposal is None:
        return False
    archive_decision(
        project,
        decision,
        operation=APPROVE_OPERATION,
        timeline_start=decision.start,
        timeline_end=decision.end,
        track_ids=list(decision.track_ids or []),
        params={
            "command_type": proposal.command_type,
            "proposed_command_id": proposal.proposed_command_id,
            "author": decision.author,
        },
    )
    project.edit_decisions = [e for e in project.edit_decisions if e.id != decision.id]
    return True


_OUTSIDE_THE_AUDIO = frozenset({LISTING_OPERATION, "reorder_track"})
"""Edits no export holds, but that a waiting suggestion for the same thing would undo."""


def changes_since(project: EpisodeProject, proposal: CommandProposal) -> int | None:
    history = project.history
    seen = history.entries[: history.cursor + 1]
    ids = [entry.id for entry in seen]
    if proposal.base_head_id == HISTORY_ROOT_ID:
        after = seen
    elif proposal.base_head_id in ids:
        after = seen[ids.index(proposal.base_head_id) + 1 :]
    else:
        return None
    return sum(1 for entry in after if _changes_the_episode(entry))


def _changes_the_episode(entry: HistoryEntry) -> bool:
    """Whether a step is an edit, and not a note, a preview or a state that was saved as found."""
    if entry.operation is None and not entry.label.startswith("after "):
        return False
    if entry.operation in _OUTSIDE_THE_AUDIO:
        return True
    return entry.operation != PROPOSE_OPERATION and entry.edits_the_episode


def require_editable(decision: EditDecision) -> None:
    if decision.type == EditDecisionType.COMMAND:
        raise CodedValueError(
            f"Held command {decision.id!r} cannot be edited; withdraw it and propose again",
            code="held_command_not_editable",
        )
