"""What approving a selection with held commands would leave pending, found in memory."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from contextlib import nullcontext
from typing import Any, TypeVar

from podcast_mcp.edits.audio_check_override import OVERRIDE_FLAG, mcp_host_override
from podcast_mcp.edits.command_proposals import settle_command
from podcast_mcp.edits.decisions import AskedEdits, HeldEdit
from podcast_mcp.edits.program_direct import redirect_after_moves
from podcast_mcp.edits.timeline_follow import seal_waiting_ranges, waiting_range_media
from podcast_mcp.edits.timeline_moves import take_moves, watching_moves
from podcast_mcp.models import EditDecision, EpisodeProject
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.models.history import HistoryEntry
from podcast_mcp.project.history import HistoryManager
from podcast_mcp.project.history.episode_at import Past
from podcast_mcp.project.history.held_times import with_times_now
from podcast_mcp.project.history.moves import with_moves
from podcast_mcp.project.history.rollback import RollbackOutcome
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.actor_policy import verdict
from podcast_mcp.services.document_sync.held_shown import held_as_shown
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.services.document_sync.registry import COMMANDS

T = TypeVar("T")

log = logging.getLogger(__name__)


class _MemoryHistory(HistoryManager):
    def _load_index(self, project: EpisodeProject) -> Any:
        return project.history


class _MemoryWorkspace(ProjectWorkspace):
    """A copy of a workspace whose mutations stay in memory."""

    def __init__(self, source: ProjectWorkspace) -> None:
        super().__init__(source.path, source.project.model_copy(deep=True))
        self.steps = 0

    def history(self) -> HistoryManager:
        return _MemoryHistory(self._store)

    def transaction(self, **_: Any) -> Any:
        return nullcontext(self.project)

    def save(self) -> None:
        raise RuntimeError("an approval preview saves nothing")

    def mutate(
        self,
        label_before: str,
        label_after: str,
        fn: Callable[[EpisodeProject], T],
        *,
        operation: str | None = None,
        params: dict[str, Any] | None = None,
        on_failure: Callable[[RollbackOutcome], None] | None = None,
    ) -> T:
        candidate = self.project.model_copy(deep=True)
        ranges = waiting_range_media(candidate)
        try:
            with watching_moves(candidate):
                result = fn(candidate)
                moves = take_moves(candidate)
        except BaseException:
            if on_failure is not None:
                on_failure(RollbackOutcome.RESTORED)
            raise
        redirect_after_moves(candidate, moves)
        seal_waiting_ranges(candidate, ranges)
        history = candidate.history
        history.entries = history.entries[: history.cursor + 1]
        history.entries.append(
            HistoryEntry(
                id=uuid.uuid4().hex[:12],
                label=label_after,
                snapshot_file="",
                operation=operation,
                params=with_moves(params, moves, []),
            )
        )
        history.cursor = len(history.entries) - 1
        self.project = candidate
        self.steps += 1
        return result


def is_unchecked_command(item: EditDecision) -> bool:
    """Whether the item is a held command that the audio checks do not cover."""
    proposal = item.command_proposal
    if proposal is None:
        return False
    spec = COMMANDS.get(proposal.command_type)
    return spec is None or OVERRIDE_FLAG not in spec.payload.model_fields


def _replay(scratch: _MemoryWorkspace, item: EditDecision) -> tuple[str, str] | None:
    """Why approving *item* would leave it pending, or None; applies it to *scratch* if not."""
    proposal = item.command_proposal
    assert proposal is not None
    if verdict("host_agent", proposal.command_type) is not Verdict.HOLD:
        return (
            f"{proposal.command_type} is not a command the host holds for agents",
            "command_not_held",
        )
    before, steps = scratch.project, scratch.steps
    try:
        payload = dict(validate_payload(proposal.command_type, proposal.payload))
        payload = with_times_now(Past(scratch.history(), scratch.project), proposal, payload)
        if is_unchecked_command(item):
            return None
        with mcp_host_override(enabled=payload.get(OVERRIDE_FLAG) is True):
            result = COMMANDS[proposal.command_type].handler(scratch, payload)
    except Exception as exc:
        log.debug("held command %s would not replay", item.id, exc_info=True)
        scratch.project = before
        return str(exc), getattr(exc, "code", None) or "replay_failed"
    if asked := result.get("needs_confirmation"):
        return str(asked["message"]), "needs_confirmation"
    if scratch.steps == steps or result.get("unchanged"):
        return (
            "the command changed nothing, so the item stays to be rejected",
            "replay_not_applied",
        )
    settle_command(scratch.project, item.id)
    return None


def preview_held_approval(
    ws: ProjectWorkspace,
    ids: list[str],
    check_edits: Callable[
        [ProjectWorkspace, EpisodeProject, list[str], list[HeldEdit], list[AskedEdits]], None
    ],
    unchecked_out: list[HeldEdit] | None = None,
) -> tuple[list[HeldEdit], list[AskedEdits]]:
    """Walk ``ids`` in the order approval does, on an in-memory copy of the project."""
    scratch = _MemoryWorkspace(ws)
    held: list[HeldEdit] = []
    asked: list[AskedEdits] = []
    wanted = set(ids)
    runs: list[list[EditDecision]] = []
    for item in scratch.project.edit_decisions:
        if item.id not in wanted:
            continue
        if item.command_proposal is None and runs and runs[-1][0].command_proposal is None:
            runs[-1].append(item)
        else:
            runs.append([item])
    for run in runs:
        item = run[0]
        if item.command_proposal is None:
            run_ids = tuple(e.id for e in run)

            def check(p: EpisodeProject, ids: tuple[str, ...] = run_ids) -> None:
                check_edits(scratch, p, list(ids), held, asked)

            scratch.mutate(
                "before approve edits", "after approve edits", check, operation="approve_edits"
            )
            continue
        label = held_as_shown(scratch.project, item).reason or item.id
        unchecked = is_unchecked_command(item)
        if left := _replay(scratch, item):
            held.append(HeldEdit(item.id, label, *left))
        elif unchecked and unchecked_out is not None:
            unchecked_out.append(HeldEdit(item.id, label, "not checked by this preview"))
    return held, asked
