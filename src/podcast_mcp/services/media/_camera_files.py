"""Read, copy or clone the files of a camera import before the project is touched (#6033).

A copy can take minutes, and nobody could edit the show if it were made while the project is
held. So the files are made in a folder of their own beside the ones of the show, and the
import only has to rename them.
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import re
import secrets
import shutil
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import IO

from podcast_mcp.engines.video_ingest_plan import StorageMode
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_json import atomic_write
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.process import pid_is_alive
from podcast_mcp.util.project_state import FileRevision, file_revision

__all__ = [
    "FileToRead",
    "HowFar",
    "ReadyFile",
    "reading",
    "ready_files",
    "refuse_changed",
    "staging_folder",
]

_CHUNK = 8 * 1024 * 1024
_OWNER = re.compile(r"\.import-(\d+)-")
_ORPHAN_AGE_SEC = 3600


@dataclass(frozen=True)
class FileToRead:
    path: Path
    mode: StorageMode
    #: When it was checked, so one that is still being written is noticed.
    size_bytes: int


@dataclass(frozen=True)
class HowFar:
    """How much of one file was read, or copied, and of all files up to there."""

    name: str
    copying: bool
    done_bytes: int
    size_bytes: int
    done_of_all: int


@dataclass(frozen=True)
class _Read:
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class ReadyFile:
    """A file that was read in full. ``staged`` is its copy or clone, or None where it stays."""

    mode: StorageMode
    sha256: str
    staged: Path | None


def _clone(source: Path, dest: Path) -> bool:
    """Clone on APFS, which takes no time and no space. False where the disk can't."""
    if host_platform.current().kernel != "darwin":
        return False
    try:
        clonefile = ctypes.CDLL(None, use_errno=True).clonefile
        clonefile.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32)
        clonefile.restype = ctypes.c_int
        if clonefile(os.fsencode(source), os.fsencode(dest), 0) != 0:
            return False
        # A file locked in Finder has a locked clone, which can't get its name or be removed.
        if unlock := getattr(os, "chflags", None):
            unlock(dest, 0)
        return True
    except (OSError, AttributeError):
        return False


@contextmanager
def reading(name: str) -> Iterator[None]:
    """Tell a file that can't be read apart from a project folder that can't be written."""
    try:
        yield
    except OSError as exc:
        raise CodedValueError(
            f"{name} can't be read. Check the card or disk it is on.",
            code="source_unreadable",
        ) from exc


def _changed(name: str) -> CodedValueError:
    return CodedValueError(
        f"{name} changed while it was read. It may still be copying. Import it when that is done.",
        code="source_changed",
    )


def refuse_changed(path: Path, before: FileRevision) -> None:
    """Refuse a file that stays in its place when another one is there than *before*."""
    with reading(path.name):
        if file_revision(path) != before:
            raise _changed(path.name)


def _chunks(source: Path, name: str) -> Iterator[bytes]:
    with reading(name), open(source, "rb") as handle:
        while chunk := handle.read(_CHUNK):
            yield chunk


def _read(
    source: Path, name: str, on_bytes: Callable[[int], None], out: IO[bytes] | None = None
) -> _Read:
    digest, size = hashlib.sha256(), 0
    on_bytes(size)
    for chunk in _chunks(source, name):
        if out is not None:
            out.write(chunk)
        digest.update(chunk)
        size += len(chunk)
        on_bytes(size)
    return _Read(digest.hexdigest(), size)


def _copy(source: Path, dest: Path, on_bytes: Callable[[int], None]) -> _Read:
    """Copy with its date, which is how people find their footage again.

    Not with its mode: a card's read-only file could not be removed from the show on Windows.
    """
    seen: list[_Read] = []
    with reading(source.name):
        date = file_stamp(source).mtime_ns
    atomic_write(
        dest,
        lambda out: seen.append(_read(source, source.name, on_bytes, out)),
        prepare_temp=lambda made: os.utime(made, ns=(date, date)),
    )
    return seen[-1]


def _sweep(folder: Path) -> None:
    """Remove what an import left behind when the app quit in the middle of it.

    The hour is for a computer that shares the disk, whose processes can't be seen from here.
    """
    for left in folder.glob(".import-*"):
        owner = _OWNER.match(left.name)
        if owner is None or pid_is_alive(int(owner[1])):
            continue
        try:
            touched = max(path.stat().st_mtime for path in (left, *left.iterdir()))
        except OSError:
            continue
        if time.time() - touched > _ORPHAN_AGE_SEC:
            shutil.rmtree(left, ignore_errors=True)


def _staging(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    _sweep(folder)
    # Not mkdtemp: on Windows its folder is private to one account, and so are the files made in it.
    staging = folder / f".import-{os.getpid()}-{secrets.token_hex(8)}"
    staging.mkdir()
    with suppress(OSError):  # some disks have no modes
        staging.chmod(0o700)  # nobody else listens in, where *folder* is for everyone's files
    return staging


@contextmanager
def staging_folder(folder: Path) -> Iterator[Path]:
    """A folder in *folder* for files that are not in the show yet, gone again at the end."""
    staging = _staging(folder)
    try:
        yield staging
    finally:
        shutil.rmtree(staging, ignore_errors=True)


@contextmanager
def ready_files(
    files: Sequence[FileToRead], folder: Path, on_bytes: Callable[[HowFar], None]
) -> Iterator[list[ReadyFile]]:
    """Read each file once, and copy or clone it into a folder in *folder* where its mode says so.

    *on_bytes* is told how far it is, and may raise to stop. What is still in the folder at the
    end is removed.
    """
    ready: list[ReadyFile] = []
    before = 0

    def tell(file: FileToRead, copying: bool, done: int) -> None:
        on_bytes(HowFar(file.path.name, copying, done, file.size_bytes, before + done))

    staging: Path | None = None
    try:
        for n, file in enumerate(files):
            mode, staged = file.mode, None
            if mode != "reference":
                staging = staging or _staging(folder)
                # No video suffix: a search for moved files must not find it.
                staged = staging / f"{n}.part"
                if mode == "clone" and not _clone(file.path, staged):
                    mode = "copy"
            if mode == "copy" and staged is not None:
                read = _copy(file.path, staged, partial(tell, file, True))
            else:
                read = _read(staged or file.path, file.path.name, partial(tell, file, False))
            if read.size_bytes != file.size_bytes:
                raise _changed(file.path.name)
            ready.append(ReadyFile(mode, read.sha256, staged))
            before += read.size_bytes
        yield ready
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
