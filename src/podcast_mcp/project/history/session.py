from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, TypeVar

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.audio_check_override import OVERRIDE_PARAM, active_override, stamp_params
from podcast_mcp.edits.decisions import retire_unplayed_pending
from podcast_mcp.edits.overlay_sound import OverlaySounds, follow_overlay_sounds
from podcast_mcp.edits.program_direct import redirect_after_moves
from podcast_mcp.edits.timeline_follow import seal_waiting_ranges, waiting_range_media
from podcast_mcp.edits.timeline_moves import take_for_history, take_moves, watching_moves
from podcast_mcp.edits.transcript_reconcile import maybe_auto_reconcile
from podcast_mcp.engines.play_audit import (
    changed_render_hashes,
    dialogue_render_hashes,
    stem_is_fresh,
)
from podcast_mcp.engines.reconciliation_state import (
    audio_state_fingerprint,
    mark_reconciliation_stale,
)
from podcast_mcp.engines.render_invalidations import record_after_audio_mutation
from podcast_mcp.engines.transcript_sync import (
    combined_inputs_key,
    rebuild_combined_if_inputs_moved,
)
from podcast_mcp.models import EpisodeProject, ProjectStateSnapshot, RenderSection
from podcast_mcp.models.project_format import reuse_commit_artifacts
from podcast_mcp.project.history.author import SYSTEM_AUTHOR, history_author
from podcast_mcp.project.history.manager import (
    RESTORE_OPERATION,
    HistoryManager,
    apply_snapshot_to_project,
    snapshot_from_project,
)
from podcast_mcp.project.history.rollback import (
    RollbackOutcome,
    rolled_back_on_failure,
    take_history_checkpoint,
)
from podcast_mcp.project.history.unstepped_facts import WITHOUT_STEP
from podcast_mcp.project.store import ProjectStore, clone_history_shallow
from podcast_mcp.util.project_state import (
    project_commit_lock,
    project_state_lock,
)
from podcast_mcp.util.workspace_admission import operation as workspace_operation
from podcast_mcp.util.workspace_admission import project_ref

T = TypeVar("T")
log = logging.getLogger(__name__)

_epilogue: ContextVar[list[Callable[[EpisodeProject], object]] | None] = ContextVar(
    "mutation_epilogue", default=None
)


def run_pending_epilogue(project: EpisodeProject) -> None:
    """Run the replay's settle hook once, if one is pending (``mutation_epilogue``)."""
    if pending := _epilogue.get():
        pending.pop()(project)


def is_settling() -> bool:
    """Whether a suggestion that is being approved still waits to be settled."""
    return bool(_epilogue.get())


def settle_without_step(project: EpisodeProject) -> None:
    """Settle the suggestion being approved, for a write that records no History step."""
    logged = len(project.editorial.edit_log)
    run_pending_epilogue(project)
    for record in project.editorial.edit_log[logged:]:
        record.params[WITHOUT_STEP] = True


@contextmanager
def mutation_epilogue(fn: Callable[[EpisodeProject], object]) -> Iterator[None]:
    token = _epilogue.set([fn])
    try:
        yield
    finally:
        _epilogue.reset(token)


@dataclass(frozen=True)
class _PreMutateState:
    """In-memory state run_mutation puts back when its call did not land on disk (#489).

    Editable snapshot plus ``render`` (written by the audio bookkeeping); history is
    restored separately by roll_back_history. ``history/manager.py`` restores only
    ``EDITABLE_FIELDS``; if a second caller needs editable + ``render``, move this next to
    ``snapshot_from_project`` so one place defines the in-memory restore set.
    """

    editable: ProjectStateSnapshot
    render: RenderSection

    @classmethod
    def capture(cls, project: EpisodeProject) -> _PreMutateState:
        return cls(snapshot_from_project(project), project.render.model_copy(deep=True))

    def restore(self, project: EpisodeProject) -> None:
        project.render = self.render  # first: apply_snapshot_to_project re-validates and can raise
        apply_snapshot_to_project(project, self.editable)


@dataclass(frozen=True)
class AudioBefore:
    track_hashes: dict[str, str]
    fingerprint: str
    log_len: int

    @classmethod
    def capture(cls, project: EpisodeProject, *, defaults: EffectiveConfig) -> AudioBefore:
        hashes = dialogue_render_hashes(project, defaults=defaults)
        return cls(
            hashes,
            audio_state_fingerprint(project, hashes, defaults=defaults),
            len(project.editorial.edit_log),
        )


def apply_step(
    project: EpisodeProject,
    mutate: Callable[[EpisodeProject], T],
    before: AudioBefore,
    *,
    operation: str | None,
    defaults: EffectiveConfig,
) -> T:
    """Run ``mutate`` and everything that follows it in memory, before the step is recorded."""
    inputs_before = combined_inputs_key(project)
    ranges_before = waiting_range_media(project)
    sounds_before = OverlaySounds.of(project)
    with watching_moves(project):
        result = mutate(project)
        moves = take_moves(project)
    if operation != RESTORE_OPERATION:  # that put back what followed then
        follow_overlay_sounds(project, sounds_before)
    redirect_after_moves(project, moves)
    run_pending_epilogue(project)
    override = active_override()
    if override is not None:
        for record in project.editorial.edit_log[before.log_len :]:
            record.params[OVERRIDE_PARAM] = override.record()
    if operation != RESTORE_OPERATION:
        seal_waiting_ranges(project, ranges_before)
        _record_audio_changes(project, before, operation=operation, defaults=defaults)
    rebuild_combined_if_inputs_moved(project, inputs_before, defaults=defaults)
    return result


def run_mutation(
    store: ProjectStore,
    project: EpisodeProject,
    label_before: str,
    label_after: str,
    mutate: Callable[[EpisodeProject], T],
    *,
    commit: Callable[[EpisodeProject], object],
    defaults: EffectiveConfig,
    operation: str | None = None,
    params: dict[str, Any] | None = None,
    on_failure: Callable[[RollbackOutcome], None] | None = None,
) -> T:
    """Record ``mutate`` as one history step and commit it; a failure restores what did not land.

    The restore covers the in-memory model and history only: a file that ``mutate`` or the
    audio bookkeeping writes outside ``episode.sharecut`` and ``history/`` is not restored
    here; ``on_failure`` is where a caller removes it.
    """
    with workspace_operation(project_ref(project)), project_state_lock(project):
        return _run_mutation_locked(
            store,
            project,
            label_before,
            label_after,
            mutate,
            commit=commit,
            defaults=defaults,
            operation=operation,
            params=params,
            on_failure=on_failure,
        )


def _run_mutation_locked(
    store: ProjectStore,
    project: EpisodeProject,
    label_before: str,
    label_after: str,
    mutate: Callable[[EpisodeProject], T],
    *,
    commit: Callable[[EpisodeProject], object],
    defaults: EffectiveConfig,
    operation: str | None,
    params: dict[str, Any] | None,
    on_failure: Callable[[RollbackOutcome], None] | None,
) -> T:
    mgr = HistoryManager(store)
    audio_before = AudioBefore.capture(project, defaults=defaults)
    pre_mutate = _PreMutateState.capture(project)
    take_for_history(project)  # what an edit that failed left
    with project_commit_lock(project):
        checkpoint = take_history_checkpoint(store, project)
        before_history_sig = (
            len(project.history.entries),
            project.history.cursor,
            project.history.head_id(),
        )
        with (
            rolled_back_on_failure(project, checkpoint, on_failure=on_failure),
            history_author(SYSTEM_AUTHOR),
        ):
            mgr.record(project, label_before, snapshot=pre_mutate.editable)
    if (
        len(project.history.entries),
        project.history.cursor,
        project.history.head_id(),
    ) != before_history_sig:
        checkpoint.own_histories.append(clone_history_shallow(project.history))
    # Memory follows the file: the mutated state is kept only if the commit replaced it.
    with rolled_back_on_failure(
        project,
        checkpoint,
        on_not_landed=lambda: pre_mutate.restore(project),
        on_failure=on_failure,
    ):
        result = apply_step(project, mutate, audio_before, operation=operation, defaults=defaults)
        # record() and commit() each take the re-entrant lock; this outer hold makes
        # record(after) + commit one cross-process step so no other commit lands between them.
        with project_commit_lock(project):
            native = store.is_native_commit(commit)
            with (
                store.defer_history_index_writes() if native else nullcontext(),
                reuse_commit_artifacts(project) if native else nullcontext(),
            ):
                mgr.record(project, label_after, operation=operation, params=stamp_params(params))
                checkpoint.start_commit(project)
                commit(project)
    return result


def _record_audio_changes(
    project: EpisodeProject,
    before: AudioBefore,
    *,
    operation: str | None,
    defaults: EffectiveConfig,
) -> None:
    hashes_after = dialogue_render_hashes(project, defaults=defaults)
    if audio_state_fingerprint(project, hashes_after, defaults=defaults) == before.fingerprint:
        return
    retire_unplayed_pending(project)
    mark_reconciliation_stale(project)
    changed_tracks = changed_render_hashes(before.track_hashes, hashes_after)
    record_after_audio_mutation(
        project,
        changed_track_ids=changed_tracks,
        operation=operation,
        new_edit_log=project.editorial.edit_log[before.log_len :],
    )
    fresh_changed = [
        tid for tid in changed_tracks if stem_is_fresh(project, tid, defaults=defaults)
    ]
    if fresh_changed:
        maybe_auto_reconcile(project, track_ids=fresh_changed, defaults=defaults)
