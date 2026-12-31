"""Write a damaged project file again from the newest step in ``history/`` that can be read.

A step holds everything an edit can change. What was last rendered starts again as in a new
episode. Whether an assistant's edits wait for approval comes back from the damaged file or the
edit journal, and they wait when those can't be read.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from podcast_mcp.models import EpisodeProject, load_project, save_project
from podcast_mcp.models.agent_review_choice import journal_unplugged, review_to_restore
from podcast_mcp.models.history import HistoryEntry, ProjectHistory
from podcast_mcp.models.project_errors import ProjectUnreadableError
from podcast_mcp.models.storage import ProjectStorage
from podcast_mcp.project.history.manager import apply_snapshot_to_project
from podcast_mcp.project.newer_history import found_version
from podcast_mcp.project.object_store import ObjectUnavailableError
from podcast_mcp.project.store import (
    history_index_path,
    history_snapshots_dir,
    read_history_index,
    read_history_snapshot,
)
from podcast_mcp.util.atomic_json import copy_file_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import project_commit_lock
from podcast_mcp.util.write_failure import project_write_failed

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class RestoredFile:
    #: When the step was made that the file has now.
    made_at: str
    #: The damaged file's name now, in the same folder.
    kept_as: str
    #: Some originals are only in the bucket, and a sync puts them back into the project.
    needs_sync: bool


def restorable_step(project_file: Path) -> HistoryEntry | None:
    """The step that ``restore_damaged_file`` would go to (``None``: the file is not damaged)."""
    if not _is_damaged(project_file):
        return None
    found = _newest_readable(project_file)
    return None if found is None else found[1]


def restore_damaged_file(
    project_file: Path,
    storage_of: Callable[[EpisodeProject], ProjectStorage | None] = lambda _project: None,
) -> RestoredFile:
    """Keep the damaged file under another name and save the newest readable step in its place.

    *storage_of* says where the originals are kept, which no step does.
    """
    unplugged = journal_unplugged(project_file.parent)  # the lock makes the missing folder
    with project_commit_lock(_blank(project_file)):
        if not _is_damaged(project_file):
            raise CodedValueError(
                "The project file can be read, so there is nothing to restore.",
                code="project_not_damaged",
            )
        found = _newest_readable(project_file)
        if found is None:
            raise CodedValueError(
                "No step in this episode's history can be read, so there is nothing to restore "
                "the project file from.",
                code="history_step_missing",
            )
        project, step = found
        project.storage = storage_of(project)
        kept = _free_path(project_file)
        try:
            damaged = project_file.read_bytes()
            project.meta.agent_review = (
                "required" if unplugged else review_to_restore(damaged, project_file.parent)
            )
            copy_file_atomic(project_file, kept)
            save_project(project, project_file)
        except OSError as exc:
            with suppress(OSError):
                kept.unlink(missing_ok=True)
            raise project_write_failed(exc, project_file.parent) or exc from exc
    log.warning("The project file was damaged; restored step %s, kept it as %s", step.id, kept.name)
    return RestoredFile(step.created_at, kept.name, needs_sync=project.storage is not None)


def _is_damaged(project_file: Path) -> bool:
    """Whether the file itself can't be read. Words that are missing from ``objects/`` are not it."""
    try:
        load_project(project_file)
    except ObjectUnavailableError:
        return False
    except ProjectUnreadableError:
        return True
    return False


def _newest_readable(project_file: Path) -> tuple[EpisodeProject, HistoryEntry] | None:
    for history in _histories(project_file):
        for at in range(min(history.cursor, len(history.entries) - 1), -1, -1):
            project = _blank(project_file)
            step = history.entries[at]
            try:
                apply_snapshot_to_project(project, read_history_snapshot(project, step))
            except (OSError, ValueError):
                continue
            project.meta.created_at = history.entries[0].created_at
            project.history = _standing_at(history, at, project)
            return project, step
    return None


def _histories(project_file: Path) -> Iterator[ProjectHistory]:
    """The history that the index has, then one of every step file, by the time it was written.

    A sweep deletes a step that no history names, so all of them are in it. A folder that was
    copied without its times can have them in the wrong order.
    """
    index_path = history_index_path(_blank(project_file))
    with suppress(OSError, ValueError):
        history = read_history_index(index_path)
        if history is not None:
            yield history
    files: list[tuple[float, Path]] = []
    for path in history_snapshots_dir(index_path).glob("*.json"):
        with suppress(OSError):
            files.append((path.stat().st_mtime, path))
    steps = [
        HistoryEntry(
            id=path.stem,
            label="Earlier step",
            created_at=datetime.fromtimestamp(saved_at, UTC).isoformat(),
            snapshot_file=path.relative_to(project_file.parent).as_posix(),
        )
        for saved_at, path in sorted(files)
    ]
    yield ProjectHistory(cursor=len(steps) - 1, entries=steps)


def _standing_at(history: ProjectHistory, at: int, project: EpisodeProject) -> ProjectHistory:
    """*history* at step *at*. The step that it was at stays as a snapshot where its file is there.

    A folder that is still syncing can bring the rest of that file later.
    """
    if at == history.cursor:
        return history
    passed = history.entries[history.cursor]
    kept = list(history.snapshots)
    if (project.workspace_path() / passed.snapshot_file).is_file():
        kept.append(found_version(passed, (saved.name for saved in kept)))
    return history.model_copy(update={"cursor": at, "snapshots": kept})


def _blank(project_file: Path) -> EpisodeProject:
    project = EpisodeProject.create(project_file.parent.name, str(project_file.parent))
    project.meta.analysis_reads_first_audio_stream = False
    return project


def _free_path(project_file: Path) -> Path:
    stem = f"{project_file.name}.damaged-{datetime.now():%Y%m%d-%H%M%S}"
    kept, n = project_file.with_name(stem), 1
    while kept.exists():
        n += 1
        kept = project_file.with_name(f"{stem}-{n}")
    return kept
