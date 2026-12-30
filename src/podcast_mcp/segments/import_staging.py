"""Where an uploaded ``.sharecutseg`` or ``.sharecutkit`` waits, checked, until the person adds or cancels it.

``<library>/.staging/<token>.sharecutseg`` is the zip itself; a clip played in the preview is
copied beside it on first request. A token is 32 lowercase hex characters and is checked
before any path is built from it. Nothing here touches the library proper. A kind (segment
or kit) sets the suffix, the size cap and the ``segment_*`` or ``kit_*`` error codes; each
kind keeps its own folder and its own slots.
"""

from __future__ import annotations

import os
import re
import secrets
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from podcast_mcp.segments import bundle
from podcast_mcp.segments.bundle import MAX_BUNDLE_BYTES, staged_clip
from podcast_mcp.segments.kit import KitStore
from podcast_mcp.segments.store import SegmentStore
from podcast_mcp.util.atomic_file import retry_windows_sharing
from podcast_mcp.util.coded_error import CodedValueError

STAGING_DIRNAME = ".staging"
PARTIAL_SUFFIX = ".partial"
MAX_STAGED = 4
STAGED_TTL_SEC = 3600.0
# The zip, its checked unpack and the copy the library keeps.
_ROOM_FACTOR = 3
_TOKEN = re.compile(r"[0-9a-f]{32}")
_CLAIM_PREFIX = ".claim-"
_DROP_PREFIX = ".drop-"


@dataclass(frozen=True)
class StagedKind:
    """What differs between a staged segment file and a staged kit file."""

    name: str
    suffix: str
    max_bytes: int

    def code(self, stem: str) -> str:
        return f"{self.name}_{stem}"

    @property
    def keeps_file(self) -> frozenset[str]:
        return frozenset(self.code(stem) for stem in ("busy", "no_room", "write_failed"))


SEGMENT_KIND = StagedKind("segment", ".sharecutseg", MAX_BUNDLE_BYTES)
KIT_KIND = StagedKind("kit", ".sharecutkit", MAX_BUNDLE_BYTES)
SUFFIX = SEGMENT_KIND.suffix

_BEGIN = threading.Lock()


@dataclass(frozen=True)
class Upload:
    token: str
    partial: Path


def bundle_no_room(kind: StagedKind = SEGMENT_KIND) -> CodedValueError:
    return CodedValueError(
        "There is not enough free disk space to check this file.", code=kind.code("no_room")
    )


def bundle_too_large(kind: StagedKind, max_bytes: int) -> CodedValueError:
    limit = f"{max_bytes // 1024**2} MiB" if max_bytes >= 1024**2 else f"{max_bytes} bytes"
    return CodedValueError(
        f"This file is larger than the {limit} a {kind.name} file can be.",
        code=kind.code("upload_too_large"),
    )


class ImportStaging:
    def __init__(self, store: SegmentStore | KitStore, kind: StagedKind = SEGMENT_KIND) -> None:
        self.directory = store.directory / STAGING_DIRNAME
        self.kind = kind

    def _unknown(self) -> CodedValueError:
        return CodedValueError(
            "This import is no longer waiting. Choose the file again.",
            code=self.kind.code("import_unknown"),
        )

    def _ensure(self) -> None:
        try:
            self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(self.directory, 0o700)
        except OSError as exc:
            raise CodedValueError(
                f"The import folder {self.directory} cannot be opened: {exc.strerror or exc}.",
                code=self.kind.code("write_failed"),
            ) from exc

    def _sweep_locked(self, now: float | None = None) -> None:
        cutoff = (time.time() if now is None else now) - STAGED_TTL_SEC
        if not self.directory.is_dir():
            return
        for entry in self.directory.iterdir():
            try:
                if entry.stat().st_mtime < cutoff:
                    entry.unlink()
            except OSError:
                continue

    def sweep(self, now: float | None = None) -> None:
        """Remove everything older than the expiry (abandoned tabs, crashed uploads)."""
        with _BEGIN:
            self._sweep_locked(now)

    def _is_slot(self, name: str) -> bool:
        if name.endswith(self.kind.suffix):
            return bool(_TOKEN.fullmatch(name.removesuffix(self.kind.suffix)))
        if name.endswith(PARTIAL_SUFFIX):
            return bool(_TOKEN.fullmatch(name.removesuffix(PARTIAL_SUFFIX)))
        if name.startswith(_CLAIM_PREFIX):
            return bool(_TOKEN.fullmatch(name.removeprefix(_CLAIM_PREFIX)))
        return False

    def _waiting(self) -> list[Path]:
        """Staged files, uploads in progress and commits in progress, oldest first."""
        aged: list[tuple[float, Path]] = []
        for entry in self.directory.iterdir():
            if not self._is_slot(entry.name):
                continue
            try:
                aged.append((entry.stat().st_mtime, entry))
            except FileNotFoundError:
                continue
        return [entry for _, entry in sorted(aged, key=lambda pair: pair[0])]

    def begin(self, declared_bytes: int | None, *, max_bytes: int | None = None) -> Upload:
        """Make room for one upload and create its partial file, under the shared staging lock.

        When every slot is taken the oldest staged file goes, so abandoned previews never
        lock the person out. Raises ``<kind>_staging_full`` when every slot is an upload
        or commit still in progress, ``<kind>_upload_too_large`` when ``declared_bytes``
        exceeds ``max_bytes`` (default ``kind.max_bytes``), and ``<kind>_no_room`` for a
        file the disk cannot take.
        """
        cap = self.kind.max_bytes if max_bytes is None else max_bytes
        if cap <= 0:
            raise CodedValueError("max_bytes must be positive", code="out_of_range")
        if declared_bytes is not None and declared_bytes > cap:
            raise bundle_too_large(self.kind, cap)
        self._ensure()
        needed = _ROOM_FACTOR * min(declared_bytes or 0, cap)
        if needed and bundle.free_bytes(self.directory) < needed:
            raise bundle_no_room(self.kind)
        with _BEGIN:
            self._sweep_locked()
            waiting = self._waiting()
            while len(waiting) >= MAX_STAGED:
                oldest = next(
                    (entry for entry in waiting if entry.name.endswith(self.kind.suffix)), None
                )
                if oldest is None:
                    raise CodedValueError(
                        "Other files are still uploading. Try again in a moment.",
                        code=self.kind.code("staging_full"),
                    )
                self._discard_locked(oldest.name.removesuffix(self.kind.suffix))
                waiting = self._waiting()
            token = secrets.token_hex(16)
            partial = self.directory / f"{token}{PARTIAL_SUFFIX}"
            os.close(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        return Upload(token, partial)

    def ensure_room(self, received: int) -> None:
        """Raise ``<kind>_no_room`` once the bytes received so far leave too little for the unpack and the add."""
        if bundle.free_bytes(self.directory) < (_ROOM_FACTOR - 1) * received:
            raise bundle_no_room(self.kind)

    def open_partial(self, upload: Upload) -> BinaryIO:
        return os.fdopen(os.open(upload.partial, os.O_WRONLY | os.O_TRUNC), "wb")

    def finish(self, upload: Upload) -> None:
        with _BEGIN:
            target = self._path(upload.token)
            retry_windows_sharing(lambda: os.replace(upload.partial, target))

    def drop_partial(self, upload: Upload) -> None:
        with _BEGIN:
            upload.partial.unlink(missing_ok=True)

    def _path(self, token: str) -> Path:
        if not _TOKEN.fullmatch(token):
            raise self._unknown()
        return self.directory / f"{token}{self.kind.suffix}"

    def path(self, token: str) -> Path:
        """The staged file for ``token``. Raises ``<kind>_import_unknown``."""
        path = self._path(token)
        if not path.is_file() or path.is_symlink():
            raise self._unknown()
        return path

    def _open_clip_fd(self, dest: Path) -> int:
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
        return os.open(dest, flags)

    def _ensure_clip(self, token: str, index: int, *, open_fd: bool) -> tuple[Path, int | None]:
        if self.kind is not SEGMENT_KIND:
            raise AssertionError("Only a staged segment file has clips.")
        with _BEGIN:
            source = self.path(token)
            dest = self.directory / f"{token}.clip-{index}.flac"
            if dest.is_file() and not dest.is_symlink():
                return dest, (self._open_clip_fd(dest) if open_fd else None)
        handle, name = tempfile.mkstemp(prefix=".clip-", dir=self.directory)
        temp = Path(name)
        try:
            os.close(handle)
            try:
                staged_clip(source, index, temp)
            except (CodedValueError, FileNotFoundError) as exc:
                with _BEGIN:
                    self.path(token)
                if isinstance(exc, FileNotFoundError) or isinstance(
                    exc.__cause__, FileNotFoundError
                ):
                    raise self._unknown() from None
                raise
            with _BEGIN:
                self.path(token)
                retry_windows_sharing(lambda: os.replace(temp, dest))
                fd = self._open_clip_fd(dest) if open_fd else None
                return dest, fd
        finally:
            temp.unlink(missing_ok=True)

    def clip(self, token: str, index: int) -> Path:
        """Clip ``index`` of the staged segment bundle as its own file (copied once)."""
        dest, _ = self._ensure_clip(token, index, open_fd=False)
        return dest

    def open_clip(self, token: str, index: int) -> BinaryIO:
        """Open clip ``index`` of the staged segment bundle under the staging lock.

        Opening under ``_BEGIN`` keeps the clip readable even if eviction, cancel or commit
        unlinks the staged files immediately afterward.
        """
        _, fd = self._ensure_clip(token, index, open_fd=True)
        assert fd is not None
        try:
            return os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise

    def committing(self, token: str) -> bool:
        return (
            bool(_TOKEN.fullmatch(token)) and (self.directory / f"{_CLAIM_PREFIX}{token}").exists()
        )

    @contextmanager
    def claim(self, token: str) -> Iterator[Path]:
        """Take the staged file for one commit. A second commit finds it gone.

        While the block runs, the claimed file keeps a non-evictable slot under the
        shared staging lock, so concurrent previews cannot exceed the cap if a retryable
        failure puts it back.

        The file is removed when the block ends. When the library is busy, the disk cannot
        take it or a write failed in a way a retry can fix, it is put back so the person
        can try again without uploading twice; any other failure (a file that does not
        verify) removes it, so a bad file does not keep its slot.
        """
        with _BEGIN:
            source = self.path(token)
            claimed = self.directory / f"{_CLAIM_PREFIX}{token}"
            try:
                os.rename(source, claimed)
                os.utime(claimed)
            except OSError:
                raise self._unknown() from None
        try:
            yield claimed
        except CodedValueError as exc:
            with _BEGIN:
                if exc.code in self.kind.keeps_file:
                    with suppress(FileNotFoundError):
                        os.replace(claimed, source)
                else:
                    claimed.unlink(missing_ok=True)
                    self._discard_locked(token)
            raise
        except BaseException:
            with _BEGIN:
                claimed.unlink(missing_ok=True)
                self._discard_locked(token)
            raise
        with _BEGIN:
            claimed.unlink(missing_ok=True)
            self._discard_locked(token)

    def cancel(self, token: str) -> None:
        """Remove a waiting file. Raises ``<kind>_import_committing`` while a commit holds it.

        The file is taken by one rename under the shared staging lock, the same step a
        commit takes, so a cancel and a commit that arrive together cannot both succeed.
        """
        if not _TOKEN.fullmatch(token):
            return
        with _BEGIN:
            try:
                os.rename(self._path(token), self.directory / f"{_DROP_PREFIX}{token}")
            except FileNotFoundError:
                if self.committing(token):
                    raise CodedValueError(
                        "This file is being added to the library right now.",
                        code=self.kind.code("import_committing"),
                    ) from None
            except OSError:
                pass
            (self.directory / f"{_DROP_PREFIX}{token}").unlink(missing_ok=True)
            self._discard_locked(token)

    def _discard_locked(self, token: str) -> None:
        if not _TOKEN.fullmatch(token) or not self.directory.is_dir():
            return
        for entry in self.directory.glob(f"{token}*"):
            entry.unlink(missing_ok=True)

    def discard(self, token: str) -> None:
        """Remove a staged file and its clip copies. An unknown token is not an error."""
        with _BEGIN:
            self._discard_locked(token)
