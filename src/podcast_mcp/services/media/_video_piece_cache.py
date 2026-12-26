"""Keep the rendered pieces of video exports, and what killed ones left, from filling the disk
(#6038)."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import stat
import time
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.engines.video_cache import (
    DiskUsageFn,
    compute_cache_budget_bytes,
    resolve_video_cache_location,
)
from podcast_mcp.services.media._video_master import drop_abandoned_holds
from podcast_mcp.util import host_platform
from podcast_mcp.util.export_marker import video_pieces_in_use

PIECE_DIR_REL = "cache/video_chunks"

#: A crash can leave a hidden part file behind. No render takes this long to finish one.
_STALE_PART_SEC = 24 * 60 * 60.0
#: A synced project that was not exported for this long may be gone.
_LEFT_BEHIND_SEC = 30 * 24 * 60 * 60.0
#: A file made after a look at the running exports is never this old.
_CRASHED_PART_SEC = 60.0
#: The names of the temporary files that ``tempfile`` makes for a render.
_PART_NAME = re.compile(
    r"\.((part|clipchunk|sub-\d+)-[a-z0-9_]{8}\.mp4|concat-[a-z0-9_]{8}\.txt"
    r"|captions-[a-z0-9_]{8}\.ass)"
)
_PIECE_NAME = re.compile(r"[0-9a-f]{64}\.mp4")


def mark_used(piece: Path) -> None:
    """Note that an export counts on *piece*, so another one that ends first keeps it."""
    with contextlib.suppress(OSError):
        os.utime(piece)


def piece_bytes(cache_dir: Path) -> int:
    """The bytes the rendered pieces in *cache_dir* take now."""
    total = 0
    with contextlib.suppress(OSError):
        for path in cache_dir.iterdir():
            if _PIECE_NAME.fullmatch(path.name):
                with contextlib.suppress(OSError):
                    total += path.lstat().st_size
    return total


@dataclass(frozen=True, slots=True)
class PieceStorage:
    bytes: int
    in_use: bool


def _shelf() -> Path:
    """The folder in this computer's own cache that holds the pieces of synced projects."""
    return (host_platform.current().data_roots(Path.home()).cache / "video-exports").resolve()


def piece_root(workspace: Path) -> Path:
    """The folder that holds ``PIECE_DIR_REL``: the project, or this computer's own cache when a
    cloud drive syncs the project. An hour's pieces take gigabytes that only this computer uses.
    """
    location = resolve_video_cache_location(workspace)
    if not location.redirected_for_cloud_sync:
        return location.workspace_root
    return _shelf() / location.workspace_key


def other_piece_disk(workspace: Path) -> Path | None:
    """A folder on the disk that takes *workspace*'s pieces, when that is not the project's."""
    folder = piece_root(workspace)
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    return folder if folder.stat().st_dev != workspace.stat().st_dev else None


def _piece_dirs(workspace: Path) -> list[Path]:
    """*workspace*'s piece folders, without one that a link leads out of where it belongs.

    A project that was synced later still has the pieces it made before in its own folder.
    """
    roots = {piece_root(workspace), workspace.expanduser().resolve()}
    dirs = [(root.resolve(), (root / PIECE_DIR_REL).resolve()) for root in roots]
    return [folder for root, folder in dirs if folder.is_relative_to(root)]


def _export_dirs(workspace: Path) -> list[Path]:
    """The folders that take *workspace*'s finished videos, without one that is a link."""
    export = workspace.expanduser().resolve() / "export"
    return [folder for folder in (export, export / "clips") if folder.resolve() == folder]


def _part_files(folder: Path, *, before: float) -> Iterator[tuple[Path, int]]:
    """The half made files of a render in *folder* last written *before* then, and their bytes."""
    with contextlib.suppress(OSError):
        for path in list(folder.iterdir()):
            if _PART_NAME.fullmatch(path.name):
                with contextlib.suppress(OSError):
                    info = path.lstat()
                    if stat.S_ISREG(info.st_mode) and info.st_mtime < before:
                        yield path, info.st_size


def _crashed_parts(workspace: Path, folders: Collection[Path]) -> list[tuple[Path, int]]:
    """What killed exports left half made in *folders*: nothing while any export may write there."""
    now = time.time()  # before the look, for an export that starts now
    if video_pieces_in_use(workspace):
        return []
    # A cloud drive brings the files of an export on another computer, but not its lock.
    synced = resolve_video_cache_location(workspace).redirected_for_cloud_sync
    before = now - (_STALE_PART_SEC if synced else _CRASHED_PART_SEC)
    return [part for folder in folders for part in _part_files(folder, before=before)]


def _drop_parts(parts: Iterable[tuple[Path, int]]) -> int:
    freed = 0
    for path, size in parts:
        with contextlib.suppress(OSError):
            path.unlink()
            freed += size
    return freed


def crashed_export_bytes(workspace: Path) -> int:
    """The bytes in the export folder that the next export frees before it starts."""
    return sum(size for _, size in _crashed_parts(workspace, _export_dirs(workspace)))


def drop_crashed_parts(workspace: Path) -> int:
    """Remove what killed exports of *workspace* left half made and return the bytes freed.

    A whole show can be gigabytes. For an export to call before it takes its own marker.
    """
    folders = [*_export_dirs(workspace), *_piece_dirs(workspace)]
    return _drop_parts(_crashed_parts(workspace, folders))


def piece_storage(workspace: Path) -> PieceStorage:
    """The space that *workspace*'s export pieces and what killed exports left take, and whether
    a render needs them now."""
    folders = _piece_dirs(workspace)
    crashed = _crashed_parts(workspace, [*_export_dirs(workspace), *folders])
    size = sum(piece_bytes(folder) for folder in folders) + sum(size for _, size in crashed)
    return PieceStorage(size, video_pieces_in_use(workspace))


def clear_pieces(workspace: Path) -> int:
    """Remove *workspace*'s export pieces, and what killed exports left; return the bytes freed.

    The next export makes them again. While a render counts on them they all stay.
    """
    if video_pieces_in_use(workspace):
        return 0
    freed = drop_crashed_parts(workspace)
    return freed + sum(_drop_pieces(folder, before=None) for folder in _piece_dirs(workspace))


def _drop_pieces(folder: Path, *, before: float | None) -> int:
    """Remove the finished pieces in *folder*, or those last used *before* then."""
    freed = 0
    with contextlib.suppress(OSError):
        for path in list(folder.iterdir()):
            if not _PIECE_NAME.fullmatch(path.name):
                continue
            with contextlib.suppress(OSError):
                info = path.lstat()
                if stat.S_ISREG(info.st_mode) and (before is None or info.st_mtime < before):
                    path.unlink()
                    freed += info.st_size
    return freed


def _drop_stale_parts(folder: Path) -> None:
    """Remove what a killed render left half made in *folder*."""
    _drop_parts(_part_files(folder, before=time.time() - _STALE_PART_SEC))


def drop_left_behind(workspace: Path) -> None:
    """Remove pieces that no export needs any more, after an export of *workspace*.

    That is what a project kept in its own folder before a cloud drive synced it, and what other
    synced projects did not use lately: their pieces don't go with a project that is deleted,
    renamed or moved.
    """
    root = piece_root(workspace)
    if root != workspace.expanduser().resolve():
        current = (root / PIECE_DIR_REL).resolve()
        for folder in _piece_dirs(workspace):
            if folder != current:
                _drop_pieces(folder, before=None)
    before = time.time() - _LEFT_BEHIND_SEC
    with contextlib.suppress(OSError):
        for other in list(_shelf().iterdir()):
            folder = other / PIECE_DIR_REL
            if other == root or folder.resolve() != folder:
                continue  # this project's own, or a link that leads elsewhere
            with contextlib.suppress(OSError):  # not a piece folder, or not empty yet
                # An export that starts now has just made its folder.
                quiet = folder.stat().st_mtime < before
                _drop_pieces(folder, before=before)
                _drop_stale_parts(folder)
                drop_abandoned_holds(folder)
                for empty in (folder, folder.parent, other) if quiet else ():
                    empty.rmdir()


def prune_pieces(
    cache_dir: Path, used: Collection[Path], *, disk_usage: DiskUsageFn = shutil.disk_usage
) -> None:
    """Drop the pieces unused for longest until the folder fits its budget.

    *used* are the pieces of the export that just finished: they stay whatever their size, so
    the next export of the same edit still finds them. An export that already has its file must
    not fail over this, so a piece that can't be removed is left for the next time.
    """
    _drop_stale_parts(cache_dir)
    keep = {path.name for path in used}
    kept_bytes = 0
    unused: list[tuple[float, int, Path]] = []
    for path in list(cache_dir.iterdir()):
        with contextlib.suppress(OSError):
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                continue
            if path.name in keep:
                mark_used(path)
                kept_bytes += info.st_size
            elif _PIECE_NAME.fullmatch(path.name):
                unused.append((info.st_mtime, info.st_size, path))
    budget = compute_cache_budget_bytes(cache_dir, disk_usage=disk_usage)[0]
    total = kept_bytes + sum(size for _, size, _ in unused)
    for _, size, path in sorted(unused):
        if total <= budget:
            return
        with contextlib.suppress(OSError):
            path.unlink()
            total -= size
