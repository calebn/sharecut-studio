"""Keep the rendered pieces of video exports from filling the disk (#6038)."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import stat
import time
from collections.abc import Collection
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
_PART_PREFIXES = (".part-", ".sub-", ".concat-", ".captions-")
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


def piece_storage(workspace: Path) -> PieceStorage:
    """The space *workspace*'s finished export pieces take, and whether a render needs them now."""
    size = sum(piece_bytes(folder) for folder in _piece_dirs(workspace))
    return PieceStorage(size, video_pieces_in_use(workspace))


def clear_pieces(workspace: Path) -> int:
    """Remove *workspace*'s finished export pieces and return the bytes freed.

    The next export makes them again. While a render counts on them they all stay.
    """
    if video_pieces_in_use(workspace):
        return 0
    return sum(_drop_pieces(folder, before=None) for folder in _piece_dirs(workspace))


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
    before = time.time() - _STALE_PART_SEC
    with contextlib.suppress(OSError):
        for path in list(folder.iterdir()):
            if path.name.startswith(_PART_PREFIXES):
                with contextlib.suppress(OSError):
                    info = path.lstat()
                    if stat.S_ISREG(info.st_mode) and info.st_mtime < before:
                        path.unlink()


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
