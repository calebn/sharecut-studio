"""Approve selected edits as one batch on a private copy."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import NamedTuple

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import approve_window_log, cut_effects, cut_safety, verdict_cache
from podcast_mcp.edits import pending_ops as _pending_ops
from podcast_mcp.edits.approval_batch import LeftWaiting, apply_splits, as_moved, report_waiting
from podcast_mcp.edits.chapter_rules import dropped_chapter_titles
from podcast_mcp.edits.cut_inspect import source_cut_placement
from podcast_mcp.edits.cut_mutes import _apply_mute_edit
from podcast_mcp.edits.cut_placement import CutScopeHold
from podcast_mcp.edits.cut_proof import BatchBase, CarriedTimelineRms
from podcast_mcp.edits.cut_ranges import _range_candidate
from podcast_mcp.edits.cut_source_remove import (
    _apply_source_remove,
    archive_removal,
    precompute_verdicts,
)
from podcast_mcp.edits.cut_speech import CutSpeechConfirmation, SourceExtent
from podcast_mcp.edits.decisions import (
    AskedEdits,
    HeldEdit,
    _near,
    _near_on_timeline,
    _source_extents,
    edit_timeline_range,
    unplayed_pending_ids,
)
from podcast_mcp.edits.edit_log import archive_decision
from podcast_mcp.edits.project_copy import adopt_cut_copy
from podcast_mcp.edits.project_copy import cut_copy as _cut_copy
from podcast_mcp.edits.source_removals import (
    STALE_REASON,
    ScopeChangedAtApproval,
    cut_label,
    long_fades,
)
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import CutIntent, EditDecision, EditDecisionType, EpisodeProject
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.coded_error import CodedValueError


class _ResumeMark(NamedTuple):
    """Where an Approve all pass stood before it applied a cut: its place in the pass, the
    project then, the applied ids then and how many removes were applied before it."""

    position: int
    project: EpisodeProject
    applied_ids: frozenset[str]
    removes: int


# Recent applied cuts an Approve all pass keeps a project copy for, to resume at one when a
# hold changes what its check read; a copy holds every clip shell and the word lists.
_RESUME_MARKS = 24


def _playable_selection(
    project: EpisodeProject, ids: list[str], held_out: list[HeldEdit] | None
) -> list[EditDecision]:
    id_set = set(ids) - {e.id for e in project.edit_decisions if e.command_proposal is not None}
    to_apply = [e for e in project.edit_decisions if e.id in id_set]
    unplayed = sorted(unplayed_pending_ids(project, id_set))
    if not unplayed:
        return to_apply
    if held_out is not None:
        # A partial batch leaves a proposal whose audio was already cut away pending.
        by_id = {e.id: e for e in project.edit_decisions}
        held_out.extend(
            HeldEdit(i, cut_label(project, by_id[i]), STALE_REASON, "stale") for i in unplayed
        )
        unplayed_set = set(unplayed)
        return [e for e in to_apply if e.id not in unplayed_set]
    raise CodedValueError(
        f"{len(unplayed)} proposal(s) point at audio that was cut away and no longer plays "
        f"({', '.join(unplayed)}); reject them or run propose_edits again",
        code="edit_span_not_played",
    )


@dataclass(frozen=True)
class _ApprovalRules:
    defaults: EffectiveConfig
    application_intent: CutIntent
    override_peer_holds: set[str] | None


def _log_ids(project: EpisodeProject) -> tuple[set[str], set[str]]:
    row_ids: set[str] = set()
    decision_ids: set[str] = set()
    for row in project.editorial.edit_log:
        row_ids.add(row.id)
        decision_ids.update(row.decision_ids)
    return row_ids, decision_ids


def _record_tail_ids(
    previous: EpisodeProject,
    candidate: EpisodeProject,
    row_ids: set[str],
    decision_ids: set[str],
) -> None:
    for row in candidate.editorial.edit_log[len(previous.editorial.edit_log) :]:
        row_ids.add(row.id)
        decision_ids.update(row.decision_ids)


def _apply_mutes(
    project: EpisodeProject,
    mutes: Sequence[EditDecision],
    waiting: LeftWaiting,
    rules: _ApprovalRules,
) -> tuple[EpisodeProject, set[str]]:
    applied_ids: set[str] = set()
    known_row_ids, known_decision_ids = _log_ids(project)
    for edit in sorted(mutes, key=lambda e: e.start, reverse=True):
        previous = project
        muted = _apply_mute_edit(
            project,
            edit,
            application_intent=rules.application_intent,
            defaults=rules.defaults,
        )
        if isinstance(muted, CutScopeHold):
            waiting.held.append(muted)
            continue
        project, mute_report = muted
        tl_start, tl_end, track_ids, params, inverse = mute_report
        if not track_ids:
            continue
        archive_decision(
            project,
            edit,
            operation="approve_edits",
            timeline_start=tl_start,
            timeline_end=tl_end,
            track_ids=track_ids,
            params=params,
            inverse=inverse,
        )
        receipts = cut_effects.complete_effect_receipts(
            previous,
            project,
            [edit],
            tail_state=cut_effects.TailReceiptState(known_row_ids, known_decision_ids),
        )
        if receipts:
            waiting.held.extend(receipts)
            project = previous
            continue
        _record_tail_ids(previous, project, known_row_ids, known_decision_ids)
        applied_ids.add(edit.id)
    return project, applied_ids


@dataclass(frozen=True)
class _CutNeighbours:
    extents: Mapping[str, SourceExtent]
    # Where each cut sits on the timeline before anything ripples: another track's clip can
    # shift its source time, so two cuts that overlap there need not be near in source time.
    on_timeline: Mapping[str, tuple[float, float] | None]

    def beside(self, a: str, x: str) -> bool:
        return x in self.extents and (
            _near(self.extents[a], self.extents[x])
            or _near_on_timeline(self.on_timeline[a], self.on_timeline[x])
        )

    def beside_any(self, a: str, others: Iterable[str]) -> bool:
        return any(self.beside(a, x) for x in others)


@dataclass
class _RemoveRun:
    project: EpisodeProject
    applied_ids: set[str]
    applied_removes: list[str] = field(default_factory=list)
    # The batch cuts each applied check of this pass read as removed (``None``: all of them).
    read_by: dict[str, frozenset[str] | None] = field(default_factory=dict)
    # The project before each recently applied cut, so a pass resumes there (#1958).
    marks: dict[str, _ResumeMark] = field(default_factory=dict)
    # Incremental lookup so per-edit checks do not rebuild O(E) / O(L) indices every edit.
    decision_indices: dict[str, int] = field(default_factory=dict)
    known_log_ids: set[str] = field(default_factory=set)
    known_decision_ids: set[str] = field(default_factory=set)

    def current_decision(self, previous: EpisodeProject, edit: EditDecision) -> EditDecision:
        idx = self.decision_indices.get(edit.id)
        decisions = previous.edit_decisions
        if idx is not None and idx < len(decisions) and decisions[idx].id == edit.id:
            return decisions[idx]
        return as_moved(previous, [edit])[edit.id]

    def rewind(
        self, resume: _ResumeMark | None, mute_base: EpisodeProject, mute_ids: set[str]
    ) -> int:
        if resume is None:
            first, self.project, self.applied_ids = 0, _cut_copy(mute_base), mute_ids.copy()
            self.applied_removes = []
            self.marks.clear()
        else:
            first, self.project = resume.position, resume.project
            self.applied_ids = set(resume.applied_ids)
            self.applied_removes = self.applied_removes[: resume.removes]
            self.marks = {a: m for a, m in self.marks.items() if m.position < first}
        for gone in set(self.read_by) - set(self.applied_removes):
            del self.read_by[gone]
        self.known_log_ids, self.known_decision_ids = _log_ids(self.project)
        return first

    def depends_on(self, a: str, others: Iterable[str], neighbours: _CutNeighbours) -> bool:
        cuts = self.read_by[a]
        return any(neighbours.beside(a, x) or cuts is None or x in cuts for x in others)


@dataclass
class _PassChecks:
    batch: dict[str, SourceExtent]
    # Cleared after each apply: the applied candidate is then written in place.
    measured: cut_safety.MeasuredSources
    timeline: CarriedTimelineRms


def _apply_batch_remove(
    run: _RemoveRun,
    position: int,
    edit: EditDecision,
    checks: _PassChecks,
    waiting: LeftWaiting,
    rules: _ApprovalRules,
) -> bool:
    previous = run.project
    edit = run.current_decision(previous, edit)
    read = verdict_cache.batch_cuts_read(
        previous,
        edit,
        source_cut_placement(previous, edit)[1],
        rules.defaults,
        checks.batch,
    )
    checks.timeline.checking(edit.id, edit.track_id)
    applied = _apply_source_remove(
        previous,
        edit,
        defaults=rules.defaults,
        application_intent=rules.application_intent,
        batch=tuple(checks.batch.values()),
        record_log=False,
        override_peer_holds=rules.override_peer_holds,
        measured=checks.measured,
        timeline=checks.timeline,
    )
    if isinstance(applied, CutSpeechConfirmation):
        waiting.asked.append(applied)
        waiting.asked_ids.append(edit.id)
        return True
    if isinstance(applied, CutScopeHold):
        waiting.held.append(applied)
        return True
    run.project, report = applied
    checks.measured.clear()
    tl_start, track_ids = report.timeline_start, report.track_ids
    params, cuts = report.params, report.cuts
    if not track_ids:
        return False
    archive_removal(
        run.project,
        edit,
        operation="approve_edits",
        track_ids=track_ids,
        params=params,
        cuts=cuts,
    )
    receipts = cut_effects.complete_effect_receipts(
        previous,
        run.project,
        [edit],
        tail_state=cut_effects.TailReceiptState(run.known_log_ids, run.known_decision_ids),
    )
    if receipts:
        waiting.held.extend(receipts)
        run.project = previous
        return True
    _record_tail_ids(previous, run.project, run.known_log_ids, run.known_decision_ids)
    run.marks[edit.id] = _ResumeMark(
        position, previous, frozenset(run.applied_ids), len(run.applied_removes)
    )
    if len(run.marks) > _RESUME_MARKS:
        del run.marks[next(iter(run.marks))]
    run.applied_ids.add(edit.id)
    run.applied_removes.append(edit.id)
    run.read_by[edit.id] = read
    checks.timeline.applied(tl_start)
    return False


def _apply_removes(
    project: EpisodeProject,
    removes: list[EditDecision],
    applied_ids: set[str],
    waiting: LeftWaiting,
    rules: _ApprovalRules,
    *,
    hold_neighbours: bool,
) -> tuple[_RemoveRun, _CutNeighbours]:
    if verdict_cache.verifying():
        # Lab and tests: every check below then finds a cached one and compares against it.
        precompute_verdicts(
            project,
            [e.id for e in removes],
            defaults=rules.defaults,
            application_intent=rules.application_intent,
        )
    _timeline = SessionTimeline(project, frozen=True)
    neighbours = _CutNeighbours(
        _source_extents(removes),
        {e.id: edit_timeline_range(project, e, _timeline) for e in removes},
    )
    mute_base = _cut_copy(project)
    mute_ids = applied_ids.copy()
    excluded: set[str] = set()
    order = sorted(removes, key=lambda e: e.start, reverse=True)
    remove_by_id = {e.id: e for e in removes}
    run = _RemoveRun(
        project,
        applied_ids,
        decision_indices={e.id: idx for idx, e in enumerate(project.edit_decisions)},
    )
    resume: _ResumeMark | None = None
    base: BatchBase | None = None
    while True:
        first = run.rewind(resume, mute_base, mute_ids)
        batch = _source_extents([edit for edit in removes if edit.id not in excluded])
        newly_held: set[str] = set()
        checks = _PassChecks(
            batch,
            {},
            CarriedTimelineRms(
                run.project,
                base=base,
                trace=approve_window_log.active(),
                one_cut=len(removes) == 1,
            ),
        )
        base = checks.timeline.base
        for position in range(first, len(order)):
            edit = order[position]
            if edit.id in excluded:
                continue
            if _apply_batch_remove(run, position, edit, checks, waiting, rules):
                newly_held.add(edit.id)
                batch.pop(edit.id)
        # Only a cut applied before the hold was found counted that edit as removed, and only
        # if its check read it (the verdict cache's own rule, so the cache and this agree);
        # every other check is unchanged by running the pass again.
        excluded.update(newly_held)
        undone = newly_held
        needs_rerun = any(run.depends_on(a, newly_held, neighbours) for a in run.applied_removes)
        if not needs_rerun:
            source_holds = cut_effects.unremoved_source_holds(
                mute_base,
                run.project,
                [remove_by_id[eid] for eid in run.applied_removes],
            )
            if source_holds:
                waiting.held.extend(source_holds)
                held_ids = {h.edit_id for h in source_holds}
                excluded.update(held_ids)
                undone = newly_held | held_ids
                needs_rerun = True
        if not needs_rerun:
            leaning = (
                [a for a in run.applied_removes if neighbours.beside_any(a, waiting.pending_ids())]
                if hold_neighbours
                else []
            )
            if not leaning:
                return run, neighbours
            # A partial batch holds back the cuts that sit beside a held one too, so the rest
            # still apply and nothing is applied on a guess.
            waiting.demoted.extend(leaning)
            excluded.update(leaning)
            undone = newly_held | set(leaning)
        # The pass resumes before the first applied cut that is undone or whose check read an
        # undone one: every cut applied before it checked what it would check again. A cut
        # further back than the kept marks, or the pass's first, replays it from the start.
        redo = next(
            a for a in run.applied_removes if a in undone or run.depends_on(a, undone, neighbours)
        )
        resume = run.marks.get(redo) if redo != run.applied_removes[0] else None


def _publish_approval(
    published: EpisodeProject,
    project: EpisodeProject,
    applied_ids: set[str],
    splits: Sequence[EditDecision],
    pending: Sequence[EditDecision],
    *,
    defaults: EffectiveConfig,
    held_out: list[HeldEdit] | None,
    dropped_chapters_out: list[str] | None,
) -> int:
    # Measure cut chapter drops before pending ops can add new chapters with the same title.
    dropped = dropped_chapter_titles(published.editorial.chapters, project.editorial.chapters)
    moved = as_moved(project, [*splits, *pending])
    applied_ids |= apply_splits(project, [moved[e.id] for e in splits], defaults=defaults)
    waiting = [moved[e.id] for e in pending]
    applied_ids |= _pending_ops.apply_pending_ops(project, waiting, defaults, held_out)
    before = len(project.edit_decisions)
    project.edit_decisions = [e for e in project.edit_decisions if e.id not in applied_ids]
    applied = [moved.get(e.id, e) for e in published.edit_decisions if e.id in applied_ids]
    if receipts := cut_effects.complete_effect_receipts(published, project, applied):
        raise ScopeChangedAtApproval.for_project(published, receipts, applied)
    if dropped_chapters_out is not None:
        dropped_chapters_out.extend(dropped)
    adopt_cut_copy(published, project)
    return before - len(project.edit_decisions)


@batch_scope()
@approve_window_log.logged
def approve_edits(
    project: EpisodeProject,
    ids: list[str],
    *,
    defaults: EffectiveConfig,
    application_intent: CutIntent = CutIntent.PROGRAMMATIC,
    held_out: list[HeldEdit] | None = None,
    asked_out: list[AskedEdits] | None = None,
    override_peer_holds: set[str] | None = None,
    accept_leaned_on: bool = False,
    dropped_chapters_out: list[str] | None = None,
) -> int:
    """Apply selected edits on a private copy, then adopt the completed result.

    Trusted human application intent bypasses acoustic holds. Programmatic confirmation
    does not grant that intent. ``override_peer_holds`` records which trusted-human cuts
    overrode peer evidence, for the suggested-action summary.

    Without ``held_out``, a scope hold discards the whole candidate, including earlier
    mutes and provisional archives. With explicit partial reporting, held edits stay
    pending. ``asked_out`` additionally reports removals that cut unselected speech.
    A partial batch that relied on a held removal is refused unless its caller explicitly
    supplies ``accept_leaned_on``. Services retain persistence and history ownership.

    Precondition: the transcript words of ``project`` are shared with the working copy for
    the whole call, which is safe because the service path holds the project state and
    commit locks and no in-place word writer (ASR silence, word alignment, transcription,
    word spans, clipped onsets) runs in the approve path.
    """
    published, project = project, _cut_copy(project)
    to_apply = _playable_selection(project, ids, held_out)
    exact = [e for e in to_apply if e.exact_range is not None]
    applied_ids = {e.id for e in exact}
    if exact:
        project = _range_candidate(
            project, exact, application_intent=application_intent, defaults=defaults
        )
        to_apply = [*as_moved(project, to_apply).values()]
    pending = [e for e in to_apply if _pending_ops.is_pending_op(e)]
    to_apply = [e for e in to_apply if e.exact_range is None and not _pending_ops.is_pending_op(e)]
    # Mutes first (timeline-stable). Later removes first so earlier positions
    # stay valid after ripple+pad. Splits run after removes.
    mutes = [e for e in to_apply if e.type == EditDecisionType.MUTE]
    removes = [e for e in to_apply if e.type == EditDecisionType.REMOVE]
    splits = [e for e in to_apply if e.type == EditDecisionType.SPLIT]
    # Named before any ripple moves anything, so a held cut reads as the list shows it.
    labels = {e.id: cut_label(project, e) for e in (*mutes, *removes)}
    fades = long_fades(project, removes)
    rules = _ApprovalRules(defaults, application_intent, override_peer_holds)
    waiting = LeftWaiting()
    project, muted_ids = _apply_mutes(project, mutes, waiting, rules)
    run, neighbours = _apply_removes(
        project,
        removes,
        applied_ids | muted_ids,
        waiting,
        rules,
        hold_neighbours=held_out is not None and not accept_leaned_on,
    )
    project, applied_ids = run.project, run.applied_ids
    # An applied cut beside a left-pending one may have cleared speech on the assumption
    # that the other removes it: then nothing applies on a guess, as before.
    left_pending = waiting.pending_ids()
    leaned_on = not accept_leaned_on and any(
        neighbours.beside_any(a, left_pending) for a in run.applied_removes
    )
    report_waiting(
        project,
        waiting,
        leaned_on=leaned_on,
        labels=labels,
        fades=fades,
        held_out=held_out,
        asked_out=asked_out,
    )
    return _publish_approval(
        published,
        project,
        applied_ids,
        splits,
        pending,
        defaults=defaults,
        held_out=held_out,
        dropped_chapters_out=dropped_chapters_out,
    )
