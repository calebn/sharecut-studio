"""Keep the edits that ``history/index.json`` has and the project file lost.

A synced folder can put an older project file back while ``history/`` keeps today's steps. The
next commit makes the index match the file, and the sweep then deletes the steps that only the
index named. So the state that the index ends on is listed as a snapshot, which a person can go
back to and the sweep keeps. Nothing is written until the next commit.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from itertools import count
from pathlib import Path

from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.history import HistoryEntry, ProjectHistory, SavedSnapshot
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
    if own.is_empty():
        return
    try:
        index = read_index()
    except (OSError, ValueError):
        return  # the next commit repairs it
    if index is None or not 0 <= index.cursor < len(index.entries):
        return
    held = {entry.id for entry in own.entries}
    newest = index.entries[index.cursor]
    if newest.id in held or any(saved.id == newest.id for saved in own.snapshots):
        return
    lost = [entry for entry in index.entries[: index.cursor + 1] if entry.id not in held]
    if len(lost) <= _ONE_COMMIT or len(lost) == index.cursor + 1:
        return  # a commit that never landed, or the steps of another project
    if not (project.workspace_path() / newest.snapshot_file).is_file():
        return
    if other_project_files(project_file):
        return
    log.warning("The project file is older than its history; kept step %s", newest.id)
    found = found_version(newest)
    # A version listed before is a step of this one, unless the two went separate ways.
    passed = {entry.id for entry in lost}
    kept = [row for row in own.snapshots if row.id not in passed or not _has_found_name(row)]
    ids = {row.id for row in kept}
    theirs = [
        row
        for row in index.snapshots
        if row.id not in ids and row.deleted_at is None and not _is_found(row)
    ]
    taken = {row.name.casefold() for row in kept}
    for row in (*theirs, found):
        name = _free_name(row.name, taken)
        taken.add(name.casefold())
        kept.append(row.model_copy(update={"name": name}))
    own.snapshots = kept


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


def _is_found(saved: SavedSnapshot) -> bool:
    return saved.author == FOUND_IN_HISTORY


def _has_found_name(saved: SavedSnapshot) -> bool:
    """Whether nobody gave the version a name of their own."""
    return _is_found(saved) and _FOUND_NAMES.fullmatch(saved.name) is not None


def _free_name(name: str, taken: set[str]) -> str:
    names = (name if n == 1 else f"{name} {n}" for n in count(1))
    return next(free for free in names if free.casefold() not in taken)
