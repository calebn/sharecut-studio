"""Which file name a new piece of project media may take.

A name is taken when anything is at it on disk or any source or track of the project names it:
a freed original's file is absent, not gone. Only a writer that is regenerating that same file
takes a taken name.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass
from itertools import count
from pathlib import Path

from podcast_mcp.models import EpisodeProject


@dataclass(frozen=True)
class NameClaims:
    """The names a run may not take, and those of its own earlier outputs that it rewrites."""

    reserved: Collection[str] = ()
    regenerating: Collection[str] = ()


def reserved_raw_paths(project: EpisodeProject) -> set[str]:
    """The stored paths the project names."""
    tracks = {track.media.path for track in project.tracks if track.media is not None}
    return tracks | {source.path for source in project.sources}


def folded_path(path: str) -> str:
    # Names that differ only by case are one file on default APFS and NTFS, and on APFS so are
    # two spellings of one accented letter.
    composed = unicodedata.normalize("NFC", path.replace("\\", "/"))
    return unicodedata.normalize("NFC", composed.casefold())


def is_reserved_raw_path(rel: str, reserved: Collection[str]) -> bool:
    wanted = folded_path(rel)
    return any(folded_path(path) == wanted for path in reserved)


def numbered_names(folder: Path, name: str) -> Iterator[Path]:
    """``folder / name``, then ``stem_2``, ``stem_3`` and on."""
    stem, suffix = Path(name).stem, Path(name).suffix
    yield folder / name
    for i in count(2):
        yield folder / f"{stem}_{i}{suffix}"


def create_empty(path: Path) -> None:
    """Take ``path`` for a new file; ``FileExistsError`` when something is there already."""
    path.open("xb").close()


def claim_path(
    root: Path,
    candidates: Iterator[Path],
    reserved: Collection[str],
    *,
    create: Callable[[Path], object] = create_empty,
    regenerating: Collection[str] = (),
) -> Path:
    """The first candidate this caller may write, made by ``create`` so no other writer takes it.

    ``reserved`` and ``regenerating`` are paths relative to ``root``. A candidate in
    ``regenerating`` is returned as it is, to be rewritten. ``create`` must raise
    ``FileExistsError`` rather than replace what is there.
    """
    own = {folded_path(path) for path in regenerating}
    for path in candidates:
        rel = path.relative_to(root).as_posix()
        if folded_path(rel) in own:
            return path
        if path.is_symlink() or path.exists() or is_reserved_raw_path(rel, reserved):
            continue
        try:
            create(path)
        except FileExistsError:
            continue
        return path
    raise FileExistsError("no free file name")


def fill_claimed(claimed: Path, fill: Callable[[Path], object]) -> Path:
    """Write a claimed file; a failed write gives the name back."""
    try:
        fill(claimed)
    except BaseException:
        claimed.unlink(missing_ok=True)
        raise
    return claimed
