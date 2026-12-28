from __future__ import annotations

import re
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
from podcast_mcp.models.history import HISTORY_ROOT_ID, HistoryEntry
from podcast_mcp.util.coded_error import CodedValueError

PROPOSE_OPERATION = "propose_command"
APPROVE_OPERATION = "approve_command"
_NOTE = re.compile(r"\bcomment\b")
_UNCOUNTED_OPERATIONS = frozenset({PROPOSE_OPERATION, "render_preview"})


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


def settle_command(project: EpisodeProject, edit_id: str) -> bool:
    decision = next((e for e in project.edit_decisions if e.id == edit_id), None)
    proposal = decision.command_proposal if decision is not None else None
    if decision is None or proposal is None:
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
    project.edit_decisions = [e for e in project.edit_decisions if e.id != edit_id]
    return True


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
    if entry.operation is not None:
        return entry.operation not in _UNCOUNTED_OPERATIONS
    return entry.label.startswith("after ") and not _NOTE.search(entry.label)


def require_editable(decision: EditDecision) -> None:
    if decision.type == EditDecisionType.COMMAND:
        raise CodedValueError(
            f"Held command {decision.id!r} cannot be edited; withdraw it and propose again",
            code="held_command_not_editable",
        )
