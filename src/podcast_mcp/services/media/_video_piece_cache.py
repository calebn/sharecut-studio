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

from podcast_mcp.engines.video_cache import DiskUsageFn, compute_cache_budget_bytes
from podcast_mcp.util.export_marker import video_pieces_in_use

PIECE_DIR_REL = "cache/video_chunks"

#: A crash can leave a hidden part file behind. No render takes this long to finish one.
_STALE_PART_SEC = 24 * 60 * 60.0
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


def _piece_dir(workspace: Path) -> Path | None:
    """*workspace*'s piece folder, or ``None`` when a link leads out of the project."""
    folder = (workspace / PIECE_DIR_REL).resolve()
    return folder if folder.is_relative_to(workspace.resolve()) else None


def piece_storage(workspace: Path) -> PieceStorage:
    """The space *workspace*'s finished export pieces take, and whether a render needs them now."""
    folder = _piece_dir(workspace)
    return PieceStorage(piece_bytes(folder) if folder else 0, video_pieces_in_use(workspace))


def clear_pieces(workspace: Path) -> int:
    """Remove *workspace*'s finished export pieces and return the bytes freed.

    The next export makes them again. While a render counts on them they all stay.
    """
    folder = _piece_dir(workspace)
    if folder is None or video_pieces_in_use(workspace):
        return 0
    freed = 0
    with contextlib.suppress(OSError):
        for path in list(folder.iterdir()):
            if _PIECE_NAME.fullmatch(path.name):
                with contextlib.suppress(OSError):
                    info = path.lstat()
                    if stat.S_ISREG(info.st_mode):
                        path.unlink()
                        freed += info.st_size
    return freed


def prune_pieces(
    cache_dir: Path, used: Collection[Path], *, disk_usage: DiskUsageFn = shutil.disk_usage
) -> None:
    """Drop the pieces unused for longest until the folder fits its budget.

    *used* are the pieces of the export that just finished: they stay whatever their size, so
    the next export of the same edit still finds them. An export that already has its file must
    not fail over this, so a piece that can't be removed is left for the next time.
    """
    now = time.time()
    keep = {path.name for path in used}
    kept_bytes = 0
    unused: list[tuple[float, int, Path]] = []
    for path in list(cache_dir.iterdir()):
        with contextlib.suppress(OSError):
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                continue
            if path.name.startswith(_PART_PREFIXES):
                if now - info.st_mtime > _STALE_PART_SEC:
                    path.unlink()
            elif path.name in keep:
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
