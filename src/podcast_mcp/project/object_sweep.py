"""Mark and sweep for ``objects/`` (#6495): delete blobs nothing names any more.

A commit that drops the last reference to a blob (an old history entry pruned, a saved
snapshot purged, a tail cut or rollback that left a snapshot file behind) leaves it on disk.
``sweep_objects`` runs at the end of ``ProjectStore.commit``, under the commit lock, and:

1. removes snapshot files that no history entry or saved snapshot names (a tail cut or rollback
   left them), so the blobs they alone named can be freed, unless there is a second project file;
2. marks every 64-hex sha256 quoted in the roots: the project files in the folder, the
   snapshots the history index names (plus any snapshot file it cannot prove orphaned) and
   every ``history/saved`` file. The scan is over the JSON bytes (a compressed snapshot is
   inflated first), so it does not depend on the JSON shape; it also matches media hashes,
   which only keeps too much;
3. deletes every unmarked blob whose modified time is older than ``GRACE_SEC``. The grace
   protects a writer that does not hold the lock (a blob is published before the file that
   names it), and ``ObjectStore.put`` refreshes the time of a blob it finds again.

A compressed snapshot must be one whole zlib stream, and a plain one (2.30 and older) must
parse as whole JSON. Any root that cannot be read, inflated or parsed aborts the sweep before
it deletes any blob, and a history folder that is a link skips it: a link whose
target is away (an unplugged drive) would read as no snapshots, and their blobs would go.
A second project file in the folder (a backup, or the conflicted copy a synced folder makes
when two computers saved) is a root too, and while there is one no snapshot file goes: the
words only that file has can be the only copy of someone's edits.
The sweep runs at most once an hour, tracked by the modified time of
``artifacts/objects.swept`` (beside the commit lock; ``objects/`` holds only blobs).
"""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.models.episode import workspace_artifacts_dir
from podcast_mcp.models.history import ProjectHistory
from podcast_mcp.project.object_store import (
    OBJECTS_DIRNAME,
    SHA256_NAME,
    ObjectUnavailableError,
    unavailable_error,
)
from podcast_mcp.project.snapshot_objects import decode_whole_snapshot
from podcast_mcp.project.workspace_folders import HISTORY_FOLDERS, SNAPSHOTS_DIR, owned_folder
from podcast_mcp.util.project_file_extension import PROJECT_FILE_EXTENSION

log = logging.getLogger(__name__)

SWEEP_INTERVAL_SEC = 3600.0
GRACE_SEC = 3600.0
SWEEP_STATE_NAME = "objects.swept"
_REF = re.compile(rb'"([0-9a-f]{64})"')
_GENERATED_SNAPSHOT_FILE = re.compile(r"[0-9a-f]{12}\.json\Z")


@dataclass(frozen=True, slots=True)
class SweepResult:
    removed_objects: int
    removed_bytes: int
    removed_snapshots: int
    marked: int


def referenced_hashes(data: bytes) -> set[str]:
    """Every quoted 64-hex string in ``data``."""
    return {match.decode("ascii") for match in _REF.findall(data)}


def _read_root(path: Path, *, snapshot: bool) -> bytes:
    try:
        data = path.read_bytes()
        return decode_whole_snapshot(data) if snapshot else data
    except (OSError, ValueError) as exc:
        raise unavailable_error(f"a root file could not be read: {path.name}") from exc


def _json_files(directory: Path) -> list[Path]:
    try:
        return sorted(
            p
            for p in directory.iterdir()
            # ``._<id>.json`` is macOS metadata beside a copied file, never a snapshot.
            if p.suffix == ".json"
            and not p.name.startswith(".")
            and (p.is_file() or p.is_symlink())
        )
    except FileNotFoundError:
        return []


def snapshots_dir_in_workspace(workspace: Path) -> Path | None:
    """``history/snapshots`` of ``workspace``, or ``None`` (logged) when it resolves elsewhere.

    Nothing may be deleted through a link that leads out of the project folder.
    """
    owned = owned_folder(workspace, SNAPSHOTS_DIR)
    if owned is None:
        log.warning(
            "Skipping pruned history snapshots outside project workspace: %s",
            workspace / SNAPSHOTS_DIR,
        )
    return owned


def _named_by_saved(history: ProjectHistory) -> set[str]:
    """The file names of saved snapshots. One that was found in history is a step's own file."""
    return {Path(saved.snapshot_file).name for saved in history.snapshots}


def remove_pruned_snapshots(
    project_file: Path, workspace: Path, history: ProjectHistory, pruned_ids: Collection[str]
) -> None:
    """Delete the files of the steps that the history limit dropped, once the project is saved.

    A second project file may name them. Then they stay, and the sweep takes them after it is gone.
    """
    if not pruned_ids or other_project_files(project_file):
        return
    snapshots_dir = snapshots_dir_in_workspace(workspace)
    if snapshots_dir is None:
        return
    saved = _named_by_saved(history)
    for entry_id in pruned_ids:
        name = f"{entry_id}.json"
        if name in saved:
            continue
        if _GENERATED_SNAPSHOT_FILE.fullmatch(name) is None:
            log.warning("Skipping unsafe pruned history snapshot id %r", entry_id)
            continue
        path = snapshots_dir / name
        if path.resolve().parent != snapshots_dir:
            log.warning("Skipping pruned history snapshot outside %s: %s", snapshots_dir, path)
            continue
        path.unlink(missing_ok=True)


def remove_orphan_snapshots(workspace: Path, history: ProjectHistory) -> int:
    """Delete generated snapshot files no history entry names; return how many went."""
    snapshots_dir = snapshots_dir_in_workspace(workspace)
    if snapshots_dir is None:
        return 0
    named = {Path(entry.snapshot_file).name for entry in history.entries} | _named_by_saved(history)
    removed = 0
    for path in _json_files(snapshots_dir):
        if path.name in named or _GENERATED_SNAPSHOT_FILE.fullmatch(path.name) is None:
            continue
        try:
            path.unlink()
        except OSError:
            log.warning("Could not remove orphan history snapshot %s", path.name)
            continue
        removed += 1
    return removed


def other_project_files(project_file: Path) -> list[Path]:
    """The project files beside *project_file*, also one whose content is not on this computer.

    A folder named like one is none, nor is macOS's ``._`` metadata file. iCloud leaves
    ``.<name>.icloud`` in place of a file that it moved off the computer.
    """
    suffix = f".{PROJECT_FILE_EXTENSION}"
    return sorted(
        path
        for path in project_file.parent.iterdir()
        if not is_same_file(path, project_file)
        and (
            _is_moved_off(path) or (path.suffix.lower() == suffix and not path.name.startswith("."))
        )
        and (path.is_file() or path.is_symlink())
    )


def is_same_file(path: Path, project_file: Path) -> bool:
    """Whether *path* is *project_file*, also on a disk that ignores the letter case of names."""
    if path.name == project_file.name:
        return True
    if path.name.casefold() != project_file.name.casefold():
        return False
    try:
        return path.samefile(project_file)
    except OSError:
        return False


def _is_moved_off(path: Path) -> bool:
    return path.name.startswith(".") and path.name.lower().endswith(
        f".{PROJECT_FILE_EXTENSION}.icloud"
    )


def _root_files(project_file: Path, history_dir: Path) -> Iterable[tuple[Path, bool]]:
    yield project_file, False
    for path in other_project_files(project_file):
        if _is_moved_off(path):
            raise unavailable_error(f"a project file is not on this computer: {path.name}")
        yield path, False
    for path in _json_files(history_dir / "snapshots"):
        yield path, True
    for path in _json_files(history_dir / "saved"):
        yield path, True


def mark(project_file: Path, history_dir: Path) -> set[str]:
    """The hashes the project files, the history snapshots and the saved snapshots name."""
    marked: set[str] = set()
    for path, snapshot in _root_files(project_file, history_dir):
        marked |= referenced_hashes(_read_root(path, snapshot=snapshot))
    return marked


def _sweep_unmarked(objects_dir: Path, marked: set[str], cutoff: float) -> tuple[int, int]:
    removed = size = 0
    with os.scandir(objects_dir) as entries:
        for entry in entries:
            is_blob = SHA256_NAME.fullmatch(entry.name) is not None
            is_temp = entry.name.startswith(".") and entry.name.endswith(".tmp")
            if not (is_blob or is_temp) or (is_blob and entry.name in marked):
                continue
            try:
                stat = entry.stat(follow_symlinks=False)
                if stat.st_mtime >= cutoff or not entry.is_file(follow_symlinks=False):
                    continue
                os.unlink(entry.path)
            except FileNotFoundError:
                continue
            removed += 1
            size += stat.st_size
    return removed, size


def sweep_objects(
    project_file: Path,
    history: ProjectHistory,
    *,
    now: float | None = None,
    grace_sec: float = GRACE_SEC,
) -> SweepResult:
    """Sweep ``objects/`` beside ``project_file``. The caller holds the commit lock.

    Raises ``ObjectUnavailableError`` for a symlinked ``objects/`` or an unreadable root,
    before any blob is deleted.
    """
    workspace = project_file.parent
    objects_dir = workspace / OBJECTS_DIRNAME
    if owned_folder(workspace, OBJECTS_DIRNAME) is None:
        raise unavailable_error("the objects folder is a symbolic link")
    if not objects_dir.is_dir():
        return SweepResult(0, 0, 0, 0)
    if any(owned_folder(workspace, name) is None for name in HISTORY_FOLDERS):
        log.warning("Skipped the object sweep: the history folder of %s is a link", workspace)
        return SweepResult(0, 0, 0, 0)
    history_dir = workspace / "history"
    alone = not other_project_files(project_file)
    removed_snapshots = remove_orphan_snapshots(workspace, history) if alone else 0
    marked = mark(project_file, history_dir)
    cutoff = (time.time() if now is None else now) - grace_sec
    removed, size = _sweep_unmarked(objects_dir, marked, cutoff)
    return SweepResult(removed, size, removed_snapshots, len(marked))


def sweep_state_path(workspace: Path) -> Path:
    return workspace_artifacts_dir(workspace) / SWEEP_STATE_NAME


def sweep_due(workspace: Path, *, now: float, interval_sec: float = SWEEP_INTERVAL_SEC) -> bool:
    try:
        return now - sweep_state_path(workspace).stat().st_mtime >= interval_sec
    except FileNotFoundError:
        return True


def sweep_if_due(
    project_file: Path, history: ProjectHistory, *, now: float | None = None
) -> SweepResult | None:
    """``sweep_objects`` at most once an hour; a failure is logged, never raised.

    The state file is touched whether or not the sweep succeeded, so a damaged project is
    not rescanned on every commit.
    """
    workspace = project_file.parent
    current = time.time() if now is None else now
    if not (workspace / OBJECTS_DIRNAME).is_dir() or not sweep_due(workspace, now=current):
        return None
    try:
        return sweep_objects(project_file, history, now=current)
    except (OSError, ObjectUnavailableError) as exc:
        log.warning("Skipped the object sweep: %s", exc)
        return None
    finally:
        _touch_state(workspace)


def _touch_state(workspace: Path) -> None:
    state = sweep_state_path(workspace)
    try:
        state.parent.mkdir(parents=True, exist_ok=True)
        state.touch()
    except OSError:
        log.warning("Could not record the object sweep time")
