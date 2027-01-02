from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import nullcontext
from typing import Any, TypeVar

from podcast_mcp.edits.audio_check_override import OVERRIDE_FLAG, mcp_host_override, stamp_params
from podcast_mcp.edits.cut_labels import cut_label
from podcast_mcp.edits.decisions import AskedEdits, HeldEdit
from podcast_mcp.edits.timeline_moves import take_for_history
from podcast_mcp.models import EditDecision, EpisodeProject, ProjectStateSnapshot
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.models.history import HistoryEntry, ProjectHistory
from podcast_mcp.project.history import HistoryManager
from podcast_mcp.project.history.author import SYSTEM_AUTHOR, history_author
from podcast_mcp.project.history.episode_at import Past
from podcast_mcp.project.history.held_times import with_times_now
from podcast_mcp.project.history.rollback import RollbackOutcome
from podcast_mcp.project.history.session import AudioBefore, apply_step
from podcast_mcp.project.store import ProjectStore, snapshots_equal
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.actor_policy import verdict
from podcast_mcp.services.document_sync.held_shown import held_as_shown
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.services.document_sync.proposals import approval_runs, read_at_proposal, replaying
from podcast_mcp.services.document_sync.registry import COMMANDS, apply_command

T = TypeVar("T")

log = logging.getLogger(__name__)

NOT_CHECKED = "not_checked"
DROPPED = "dropped"
STOPPED_REASON = "approval stops at an earlier refused cut before it reaches this"

REPLAYABLE = frozenset(
    {
        "AddChapter",
        "AddTrack",
        "CutRange",
        "DeleteChapter",
        "DuplicateSegment",
        "InsertGap",
        "MoveByText",
        "MoveClips",
        "MoveSegment",
        "RemoveTrack",
        "RenameProject",
        "ReorderTrack",
        "RippleDeleteText",
        "SetClipFade",
        "SetClipGain",
        "SetEnvelope",
        "SetTrackFader",
        "SetTrackMeta",
        "SetTrackMute",
        "ShortenWordGaps",
        "TrimClipEdge",
        "UpdateChapter",
        "UpdatePendingEdit",
    }
)


class _MemoryHistory(HistoryManager):
    def __init__(self, store: ProjectStore, saved: dict[str, ProjectStateSnapshot]) -> None:
        super().__init__(store)
        self._saved = saved

    def record(self, project: EpisodeProject, label: str, **kw: Any) -> HistoryEntry:
        return self._record_locked(project, label, **kw)

    def _load_index(self, project: EpisodeProject) -> ProjectHistory:
        return project.history

    def _save_index(self, project: EpisodeProject) -> None:
        return None

    def _write_snapshot(
        self, project: EpisodeProject, snapshot: ProjectStateSnapshot, entry_id: str
    ) -> str:
        self._saved[f"preview/{entry_id}"] = snapshot
        return f"preview/{entry_id}"

    def _read_snapshot(self, project: EpisodeProject, entry: HistoryEntry) -> ProjectStateSnapshot:
        return self._saved.get(entry.snapshot_file) or super()._read_snapshot(project, entry)

    def _head_matches(
        self, project: EpisodeProject, history: ProjectHistory, snap: ProjectStateSnapshot
    ) -> bool:
        entries = history.entries
        head = entries[history.cursor].snapshot_file if history.cursor >= 0 and entries else ""
        if held := self._saved.get(head):
            return snapshots_equal(held, snap)
        return super()._head_matches(project, history, snap)


class _MemoryWorkspace(ProjectWorkspace):
    def __init__(self, source: ProjectWorkspace) -> None:
        super().__init__(source.path, source.project.model_copy(deep=True))
        self._saved: dict[str, ProjectStateSnapshot] = {}

    def history(self) -> HistoryManager:
        return _MemoryHistory(self._store, self._saved)

    def transaction(self, **_: Any) -> Any:
        return nullcontext(self.project)

    def reload(self) -> EpisodeProject:
        return self.project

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
        defaults = self.effective_config()
        unchanged = self.project.model_copy(deep=True)
        history = self.history()
        take_for_history(self.project)
        try:
            audio = AudioBefore.capture(self.project, defaults=defaults)
            with history_author(SYSTEM_AUTHOR):
                history.record(self.project, label_before)
            result = apply_step(self.project, fn, audio, operation=operation, defaults=defaults)
            history.record(
                self.project, label_after, operation=operation, params=stamp_params(params)
            )
        except BaseException:
            self.project = unchanged
            if on_failure is not None:
                on_failure(RollbackOutcome.RESTORED)
            raise
        return result


def is_unchecked_command(item: EditDecision) -> bool:
    proposal = item.command_proposal
    if proposal is None:
        return False
    spec = COMMANDS.get(proposal.command_type)
    return (
        spec is None
        or OVERRIDE_FLAG not in spec.payload.model_fields
        or proposal.payload.get(OVERRIDE_FLAG) is True
    )


def _replay(scratch: _MemoryWorkspace, item: EditDecision) -> tuple[str, str] | None:
    proposal = item.command_proposal
    assert proposal is not None
    kind = proposal.command_type
    if verdict("host_agent", kind) is not Verdict.HOLD:
        return f"{kind} is not a command the host holds for agents", "command_not_held"
    unchanged = scratch.project.model_copy(deep=True)
    settled: list[bool] = []
    try:
        payload = dict(validate_payload(kind, proposal.payload))
        read_at_proposal(proposal, payload)
        payload = with_times_now(Past(scratch.history(), scratch.project), proposal, payload)
        if kind not in REPLAYABLE:
            return f"this preview cannot run {kind}", NOT_CHECKED
        with (
            replaying(item, "preview", "preview", settled),
            mcp_host_override(enabled=payload.get(OVERRIDE_FLAG) is True),
        ):
            result = apply_command(scratch, kind, payload)
    except Exception as exc:
        log.debug("held command %s would not replay", item.id, exc_info=True)
        scratch.project = unchanged
        return str(exc), getattr(exc, "code", None) or "replay_failed"
    if True in settled:
        return None
    scratch.project = unchanged
    if asked := result.get("needs_confirmation"):
        return str(asked["message"]), "needs_confirmation"
    return "the command changed nothing, so the item stays to be rejected", "replay_not_applied"


def _label(project: EpisodeProject, item: EditDecision) -> str:
    if item.command_proposal is None:
        return cut_label(project, item)
    return held_as_shown(project, item).reason or item.command_proposal.summary


def preview_held_approval(
    ws: ProjectWorkspace,
    ids: list[str],
    check_edits: Callable[
        [ProjectWorkspace, EpisodeProject, list[str], list[HeldEdit], list[AskedEdits]], bool
    ],
    unchecked_out: list[HeldEdit] | None = None,
) -> tuple[list[HeldEdit], list[AskedEdits]]:
    """Approve ``ids`` on an in-memory copy, in the order approval takes them.

    ``unchecked_out`` gets what is neither held nor applied: ``DROPPED`` items that an earlier
    one takes off the list, and ``NOT_CHECKED`` ones from the first command not replayed here
    or after a run of pending cuts that approval refuses, where it stops.
    """
    scratch = _MemoryWorkspace(ws)
    held: list[HeldEdit] = []
    asked: list[AskedEdits] = []
    skipped: list[HeldEdit] = []
    barrier: str | None = None
    stopped = False
    wanted = set(ids)
    for requested in approval_runs([e for e in scratch.project.edit_decisions if e.id in wanted]):
        present = {e.id for e in scratch.project.edit_decisions}
        applied = {i for r in scratch.project.editorial.edit_log for i in r.decision_ids}
        skipped.extend(
            HeldEdit(
                e.id,
                _label(ws.project, e),
                "an earlier change cuts its audio, so approving removes it without applying it",
                DROPPED,
            )
            for e in requested
            if e.id not in present | applied
        )
        run = [e for e in requested if e.id in present]
        if not run:
            continue
        item = run[0]
        if stopped:
            skipped.extend(
                HeldEdit(e.id, _label(scratch.project, e), STOPPED_REASON, NOT_CHECKED) for e in run
            )
        elif barrier is not None:
            skipped.extend(
                HeldEdit(
                    e.id,
                    _label(scratch.project, e),
                    f"it comes after {barrier}, which this preview cannot run",
                    NOT_CHECKED,
                )
                for e in run
            )
        elif item.command_proposal is None:
            run_ids = [e.id for e in run]

            def check(p: EpisodeProject, ids: list[str] = run_ids) -> bool:
                return check_edits(scratch, p, ids, held, asked)

            stopped = scratch.mutate(
                "before approve edits", "after approve edits", check, operation="approve_edits"
            )
        else:
            label = _label(scratch.project, item)
            left = _replay(scratch, item)
            if left is None:
                continue
            if left[1] == NOT_CHECKED:
                skipped.append(HeldEdit(item.id, label, *left))
                barrier = f"{item.id} ({item.command_proposal.summary})"
            else:
                held.append(HeldEdit(item.id, label, *left))
    if unchecked_out is not None:
        unchecked_out.extend(skipped)
    return held, asked
