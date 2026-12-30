"""Keep the edits that ``history/index.json`` has and the project file lost.

A synced folder can put an older project file back while ``history/`` keeps today's steps. The
next commit makes the index match the file, and the sweep then deletes the steps that only the
index named. A copy that was downloaded, or edited on another computer, does the same with no
history or one of its own.

One rule for all of them: the state that the index ends on, and its snapshots, are listed where
the file has not passed or listed them, they are not older than the episode, and their file is
there. A person can go back to those, and the sweep keeps them. Nothing is written until the
next commit.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from itertools import count
from pathlib import Path

from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.history import (
    HISTORY_ROOT_ID,
    HistoryEntry,
    ProjectHistory,
    SavedSnapshot,
)
from podcast_mcp.project.object_sweep import other_project_files

log = logging.getLogger(__name__)

#: The author of a snapshot that stands for such a state. Its file is the step's own.
FOUND_IN_HISTORY = "system:found-in-history"
FOUND_NAME = "Another version of this episode"
_FOUND_NAMES = re.compile(rf"{FOUND_NAME}( \d+)?")
#: The steps of one commit, which an app that stopped before it saved the project leaves (#576).
_ONE_COMMIT = 2


def list_lost_version(
    project: EpisodeProject, project_file: Path, read_index: Callable[[], ProjectHistory | None]
) -> None:
    """Add the state that the index ends on, and its snapshots, where *project* lacks them.

    While a second project file is in the folder, two files take turns with one index, and each
    has its own steps. Nothing is swept then, so nothing is listed.
    """
    own = project.history
    try:
        index = read_index()
    except (OSError, ValueError):
        return  # the next commit repairs it
    if index is None:
        return
    # Not the undone steps: the next edit cuts them.
    held = {entry.id for entry in own.entries[: own.cursor + 1]}
    steps = index.entries[: index.cursor + 1]
    lost = [entry for entry in steps if entry.id not in held]
    shared = len(lost) < len(steps)
    # The index does not say whose it is. A new episode in an old one's folder came after it.
    since = "" if shared else project.meta.created_at
    listed = {row.id for row in own.snapshots}

    def is_lost(row: SavedSnapshot) -> bool:
        return (
            row.id not in listed
            and row.created_at >= since
            and (project.workspace_path() / row.snapshot_file).is_file()
        )

    newest = steps[-1] if lost and steps[-1] is lost[-1] else None
    if newest and (_never_saved(lost, own, index) or not is_lost(found_version(newest))):
        newest = None
    # A version found before is a step of what stays, unless the two went separate ways.
    passed = held.union(entry.id for entry in lost[:-1]) if newest else held
    theirs = [
        row
        for row in index.snapshots
        if row.deleted_at is None and is_lost(row) and not _is_step(row, passed)
    ]
    if (newest is None and not theirs) or other_project_files(project_file):
        return
    if newest is not None:
        log.warning("The project file is older than its history; kept step %s", newest.id)
        if all(row.id != newest.id for row in theirs):
            theirs.append(found_version(newest))
    kept = [row for row in own.snapshots if not _is_step(row, passed)]
    taken = {row.name.casefold() for row in kept}
    for row in theirs:
        name = _free_name(row.name, taken)
        taken.add(name.casefold())
        kept.append(row.model_copy(update={"name": name}))
    own.snapshots = kept


def _never_saved(lost: list[HistoryEntry], own: ProjectHistory, index: ProjectHistory) -> bool:
    """Whether the state that the *lost* steps end on was in no project file, or has no edit.

    An app that stops between the index and the project leaves the steps of one commit: they
    follow the step the file is at, and nothing follows them but steps that the file undid. A
    new episode's "initial" step is what the file had before its first edit.
    """
    if lost[0].label == "initial":
        return len(lost) == 1
    first = index.entries.index(lost[0])
    before = index.entries[first - 1].id if first else HISTORY_ROOT_ID
    undone = {entry.id for entry in own.entries[own.cursor + 1 :]}
    is_last = all(entry.id in undone for entry in index.entries[index.cursor + 1 :])
    return before == own.head_id() and is_last and len(lost) <= _ONE_COMMIT


def found_version(step: HistoryEntry, taken: Iterable[str] = ()) -> SavedSnapshot:
    """The snapshot that stands for *step* and keeps its file."""
    return SavedSnapshot(
        id=step.id,
        name=_free_name(FOUND_NAME, {name.casefold() for name in taken}),
        created_at=step.created_at,
        author=FOUND_IN_HISTORY,
        entry_id=step.id,
        snapshot_file=step.snapshot_file,
    )


def _is_step(saved: SavedSnapshot, steps: set[str]) -> bool:
    """Whether *saved* only stands for one of *steps*: nobody gave it a name of their own."""
    return (
        saved.id in steps
        and saved.author == FOUND_IN_HISTORY
        and _FOUND_NAMES.fullmatch(saved.name) is not None
    )


def _free_name(name: str, taken: set[str]) -> str:
    names = (name if n == 1 else f"{name} {n}" for n in count(1))
    return next(free for free in names if free.casefold() not in taken)
