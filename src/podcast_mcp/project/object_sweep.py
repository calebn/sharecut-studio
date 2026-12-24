"""Mark and sweep for ``objects/`` (#6495): delete blobs nothing names any more.

A commit that drops the last reference to a blob (an old history entry pruned, a saved
snapshot purged, a tail cut or rollback that left a snapshot file behind) leaves it on disk.
``sweep_objects`` runs at the end of ``ProjectStore.commit``, under the commit lock, and:

1. removes snapshot files no history entry names (a tail cut or rollback left them), so the
   blobs they alone named can be freed;
2. marks every 64-hex sha256 quoted in the roots: the project file just written, the
   snapshots the history index names (plus any snapshot file it cannot prove orphaned) and
   every ``history/saved`` file. The scan is over the JSON bytes (a compressed snapshot is
   inflated first), so it does not depend on the JSON shape; it also matches media hashes,
   which only keeps too much;
3. deletes every unmarked blob whose modified time is older than ``GRACE_SEC``. The grace
   protects a writer that does not hold the lock (a blob is published before the file that
   names it), and ``ObjectStore.put`` refreshes the time of a blob it finds again.

A plain JSON snapshot with no ``version`` key, or one older than 2.30, holds no references
and is not read past its first bytes. Any root that cannot be read or inflated aborts the
sweep before it deletes any blob, and a history folder that is a link skips it: a link whose
target is away (an unplugged drive) would read as no snapshots, and their blobs would go.
Only ``episode.sharecut`` roots the sweep: a second project file in the folder (a backup
copy) is not a root, and its blobs can be swept; keep backups with their ``objects/``.
The sweep runs at most once an hour, tracked by the modified time of
``artifacts/objects.swept`` (beside the commit lock; ``objects/`` holds only blobs).
"""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Iterable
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
from podcast_mcp.project.snapshot_objects import decode_snapshot
from podcast_mcp.project.workspace_folders import HISTORY_FOLDERS, SNAPSHOTS_DIR, owned_folder

log = logging.getLogger(__name__)

SWEEP_INTERVAL_SEC = 3600.0
GRACE_SEC = 3600.0
SWEEP_STATE_NAME = "objects.swept"
_REF = re.compile(rb'"([0-9a-f]{64})"')
_GENERATED_SNAPSHOT_FILE = re.compile(r"[0-9a-f]{12}\.json\Z")
_VERSION_HEAD = re.compile(rb'\A\s*\{\s*"version"\s*:\s*"(\d+)\.(\d+)"')
_HEAD_BYTES = 128
_FIRST_REFERENCING_VERSION = (2, 30)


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
    """The bytes of a root to scan for references; raises when they cannot all be read."""
    try:
        with path.open("rb") as handle:
            if not snapshot:
                return handle.read()
            head = handle.read(_HEAD_BYTES)
            if head.lstrip().startswith(b"{") and not _holds_references(head):
                return b""
            return decode_snapshot(head + handle.read())
    except (OSError, ValueError) as exc:
        raise unavailable_error(f"a root file could not be read: {path.name}") from exc


def _holds_references(head: bytes) -> bool:
    """Snapshots written from 2.30 start with ``{"version":"2.x"``; older ones hold no refs."""
    match = _VERSION_HEAD.match(head)
    if match is None:
        return False
    return (int(match.group(1)), int(match.group(2))) >= _FIRST_REFERENCING_VERSION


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


def remove_orphan_snapshots(workspace: Path, history: ProjectHistory) -> int:
    """Delete generated snapshot files no history entry names; return how many went."""
    snapshots_dir = snapshots_dir_in_workspace(workspace)
    if snapshots_dir is None:
        return 0
    named = {Path(entry.snapshot_file).name for entry in history.entries}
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


def _root_files(project_file: Path, history_dir: Path) -> Iterable[tuple[Path, bool]]:
    yield project_file, False
    for path in _json_files(history_dir / "snapshots"):
        yield path, True
    for path in _json_files(history_dir / "saved"):
        yield path, True


def mark(project_file: Path, history_dir: Path) -> set[str]:
    """The hashes the project file, its history snapshots and its saved snapshots name."""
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
    removed_snapshots = remove_orphan_snapshots(workspace, history)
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
