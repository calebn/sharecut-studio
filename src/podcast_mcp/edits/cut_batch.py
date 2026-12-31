"""Shared batch-removal state and rewind bookkeeping for apply passes."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import NamedTuple

from podcast_mcp.edits.approval_batch import as_moved
from podcast_mcp.edits.cut_speech import SourceExtent
from podcast_mcp.edits.decisions import (
    _near,
    _near_on_timeline,
    _source_extents,
    edit_timeline_range,
)
from podcast_mcp.edits.project_copy import cut_copy as _cut_copy
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EditDecision, EpisodeProject

# Recent applied cuts a remove pass keeps a project copy for, to resume at one when a
# hold changes what its check read; a copy holds every clip shell and the word lists.
RESUME_MARKS = 24


class ResumeMark(NamedTuple):
    """Where a remove pass stood before it applied a cut: its place in the pass, the
    project then, the applied ids then and how many removes were applied before it."""

    position: int
    project: EpisodeProject
    applied_ids: frozenset[str]
    removes: int


def log_ids(project: EpisodeProject) -> tuple[set[str], set[str]]:
    row_ids: set[str] = set()
    decision_ids: set[str] = set()
    for row in project.editorial.edit_log:
        row_ids.add(row.id)
        decision_ids.update(row.decision_ids)
    return row_ids, decision_ids


def record_tail_ids(
    previous: EpisodeProject,
    candidate: EpisodeProject,
    row_ids: set[str],
    decision_ids: set[str],
) -> None:
    for row in candidate.editorial.edit_log[len(previous.editorial.edit_log) :]:
        row_ids.add(row.id)
        decision_ids.update(row.decision_ids)


@dataclass(frozen=True)
class CutNeighbours:
    extents: Mapping[str, SourceExtent]
    # Where each cut sits on the timeline before anything ripples: another track's clip can
    # shift its source time, so two cuts that overlap there need not be near in source time.
    on_timeline: Mapping[str, tuple[float, float] | None]
    near_fn: Callable[[SourceExtent, SourceExtent], bool] = _near
    near_on_timeline_fn: Callable[
        [tuple[float, float] | None, tuple[float, float] | None], bool
    ] = _near_on_timeline

    def beside(self, a: str, x: str) -> bool:
        return x in self.extents and (
            self.near_fn(self.extents[a], self.extents[x])
            or self.near_on_timeline_fn(self.on_timeline[a], self.on_timeline[x])
        )

    def beside_any(self, a: str, others: Iterable[str]) -> bool:
        return any(self.beside(a, x) for x in others)


def build_cut_neighbours(
    project: EpisodeProject,
    removes: list[EditDecision],
    *,
    edit_range_fn: Callable[
        [EpisodeProject, EditDecision, SessionTimeline], tuple[float, float] | None
    ] = edit_timeline_range,
    near_fn: Callable[[SourceExtent, SourceExtent], bool] = _near,
    near_on_timeline_fn: Callable[
        [tuple[float, float] | None, tuple[float, float] | None], bool
    ] = _near_on_timeline,
) -> CutNeighbours:
    timeline = SessionTimeline(project, frozen=True)
    return CutNeighbours(
        _source_extents(removes),
        {e.id: edit_range_fn(project, e, timeline) for e in removes},
        near_fn=near_fn,
        near_on_timeline_fn=near_on_timeline_fn,
    )


@dataclass
class RemoveRun:
    project: EpisodeProject
    applied_ids: set[str]
    applied_removes: list[str] = field(default_factory=list)
    # The batch cuts each applied check of this pass read as removed (``None``: all of them).
    read_by: dict[str, frozenset[str] | None] = field(default_factory=dict)
    # The project before each recently applied cut, so a pass resumes there (#1958).
    marks: dict[str, ResumeMark] = field(default_factory=dict)
    # Incremental lookup so per-edit checks do not rebuild O(E) / O(L) indices every edit.
    decision_indices: dict[str, int] = field(default_factory=dict)
    known_log_ids: set[str] = field(default_factory=set)
    known_decision_ids: set[str] = field(default_factory=set)

    def current_decision(
        self,
        previous: EpisodeProject,
        edit: EditDecision,
        *,
        as_moved_fn: Callable[
            [EpisodeProject, Sequence[EditDecision]], Mapping[str, EditDecision]
        ] = as_moved,
    ) -> EditDecision:
        idx = self.decision_indices.get(edit.id)
        decisions = previous.edit_decisions
        if idx is not None and idx < len(decisions) and decisions[idx].id == edit.id:
            return decisions[idx]
        return as_moved_fn(previous, [edit])[edit.id]

    def rewind(
        self,
        resume: ResumeMark | None,
        mute_base: EpisodeProject,
        mute_ids: set[str],
        *,
        copy_project: Callable[[EpisodeProject], EpisodeProject] = _cut_copy,
    ) -> int:
        if resume is None:
            first, self.project, self.applied_ids = 0, copy_project(mute_base), mute_ids.copy()
            self.applied_removes = []
            self.marks.clear()
        else:
            first, self.project = resume.position, resume.project
            self.applied_ids = set(resume.applied_ids)
            self.applied_removes = self.applied_removes[: resume.removes]
            self.marks = {a: m for a, m in self.marks.items() if m.position < first}
        for gone in set(self.read_by) - set(self.applied_removes):
            del self.read_by[gone]
        self.known_log_ids, self.known_decision_ids = log_ids(self.project)
        return first

    def record_mark(
        self,
        edit_id: str,
        position: int,
        previous: EpisodeProject,
        *,
        max_marks: int | None = None,
    ) -> None:
        limit = RESUME_MARKS if max_marks is None else max_marks
        self.marks[edit_id] = ResumeMark(
            position, previous, frozenset(self.applied_ids), len(self.applied_removes)
        )
        while len(self.marks) > limit:
            del self.marks[next(iter(self.marks))]

    def depends_on(self, a: str, others: Iterable[str], neighbours: CutNeighbours) -> bool:
        cuts = self.read_by[a]
        return any(neighbours.beside(a, x) or cuts is None or x in cuts for x in others)

    def redo_mark(
        self, undone: Iterable[str], neighbours: CutNeighbours
    ) -> tuple[bool, ResumeMark | None]:
        """Return ``(needs_rewind, mark)`` before the first applied cut affected by ``undone``."""
        undone_set = set(undone)
        redo = next(
            (
                a
                for a in self.applied_removes
                if a in undone_set or self.depends_on(a, undone_set, neighbours)
            ),
            None,
        )
        if redo is None:
            return False, None
        return True, self.marks.get(redo) if redo != self.applied_removes[0] else None
