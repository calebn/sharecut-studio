"""Content identity, bounded quick-fingerprinting, streaming SHA-256, and relink engine for video."""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import FileStamp, file_stamp

VIDEO_MEDIA_EXTENSIONS: frozenset[str] = frozenset({".mp4", ".mov", ".m4v", ".mkv", ".webm"})
QUICK_FP_VERSION = "v1"
QUICK_FP_WINDOW_BYTES = 1 << 20
DEFAULT_STREAM_CHUNK_BYTES = 4 * 1024 * 1024

RelinkStatus = Literal["matched", "ambiguous", "missing"]
RelinkVerification = Literal["quick_fp", "sha256", "none"]


class StreamHashCancelled(Exception):
    """Raised when a streaming hash or relink operation is cooperatively cancelled."""


@dataclass(frozen=True)
class QuickFingerprint:
    """Bounded O(1) fingerprint computed from file size and up to three sampled windows."""

    digest: str
    size_bytes: int
    window_bytes: int = QUICK_FP_WINDOW_BYTES
    version: str = QUICK_FP_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "digest": self.digest,
            "size_bytes": self.size_bytes,
            "window_bytes": self.window_bytes,
            "version": self.version,
        }


@dataclass(frozen=True)
class StreamHashProgress:
    """Progress snapshot emitted while streaming a full-file SHA-256."""

    bytes_read: int
    total_bytes: int
    fraction: float


@dataclass(frozen=True)
class StreamHashResult:
    """Completed full-file SHA-256 digest and read statistics."""

    sha256: str
    size_bytes: int
    chunks_read: int


@dataclass(frozen=True)
class RelinkTarget:
    """Previously recorded video asset identity to relocate on disk."""

    media_id: str
    quick_fp: str
    size_bytes: int
    sha256: str | None = None
    original_name: str | None = None
    window_bytes: int = QUICK_FP_WINDOW_BYTES


@dataclass(frozen=True)
class RelinkMatch:
    """Relink outcome for a single ``RelinkTarget``; *reason* says why it isn't matched."""

    media_id: str
    status: RelinkStatus
    matched_path: Path | None = None
    verified_by: RelinkVerification = "none"
    reason: str = ""
    #: The file's stamp from before it was read in full, or None where samples told enough.
    read_at: FileStamp | None = None
    #: Nothing there fits, so *reason* has nothing to say of this file alone.
    nothing_fits: bool = False


def is_video_media_path(path: Path) -> bool:
    """Return True when ``path`` has a supported video media suffix (case-insensitive)."""
    return path.suffix.lower() in VIDEO_MEDIA_EXTENSIONS


def _read_exact_into(
    handle: Any,
    digest: Any,
    buf: bytearray,
    total_bytes: int,
    path: Path,
    offset: int,
) -> None:
    """Read ``total_bytes`` from ``handle`` at ``offset`` into ``buf`` and feed ``digest``."""
    remaining = total_bytes
    chunk_cap = len(buf)
    buf_view = memoryview(buf)
    while remaining > 0:
        to_read = min(remaining, chunk_cap)
        n = handle.readinto(buf_view[:to_read])
        if not n:
            raise OSError(f"unexpected EOF reading {path} at offset {offset}")
        digest.update(buf_view[:n])
        remaining -= n


def compute_quick_fp(path: Path, *, window_bytes: int = QUICK_FP_WINDOW_BYTES) -> QuickFingerprint:
    """Compute a domain-separated O(1) fingerprint over head, middle, and tail windows.

    Files with ``size <= 3 * window_bytes`` are streamed end-to-end in bounded chunks.
    Larger files sample ``window_bytes`` at start, middle, and end without loading the
    full media file into memory.
    """
    if window_bytes <= 0:
        raise CodedValueError("window_bytes must be positive", code="invalid_arguments")
    with path.open("rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        header = f"sharecut-qfp-{QUICK_FP_VERSION}\0{size}\0{window_bytes}\0".encode("ascii")
        digest = hashlib.sha256(header)
        if size > 0:
            chunk_cap = min(window_bytes, DEFAULT_STREAM_CHUNK_BYTES)
            buf = bytearray(min(size, chunk_cap))
            if size <= 3 * window_bytes:
                _read_exact_into(handle, digest, buf, size, path, 0)
            else:
                offsets = (0, (size - window_bytes) // 2, size - window_bytes)
                for offset in offsets:
                    handle.seek(offset)
                    _read_exact_into(handle, digest, buf, window_bytes, path, offset)
    return QuickFingerprint(
        digest=digest.hexdigest(),
        size_bytes=size,
        window_bytes=window_bytes,
        version=QUICK_FP_VERSION,
    )


def _check_cancelled(should_cancel: Callable[[], bool] | None, stage: str) -> None:
    if should_cancel is not None and should_cancel():
        raise StreamHashCancelled(f"{stage} cancelled")


def stream_sha256(
    path: Path,
    *,
    chunk_size: int = DEFAULT_STREAM_CHUNK_BYTES,
    on_progress: Callable[[StreamHashProgress], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> StreamHashResult:
    """Stream full-file SHA-256 with a single reusable buffer, progress, and cancellation."""
    if chunk_size <= 0:
        raise CodedValueError("chunk_size must be positive", code="invalid_arguments")
    _check_cancelled(should_cancel, "sha256 stream")
    with path.open("rb") as handle:
        total = os.fstat(handle.fileno()).st_size
        digest = hashlib.sha256()
        if total == 0:
            if on_progress is not None:
                on_progress(StreamHashProgress(bytes_read=0, total_bytes=0, fraction=1.0))
            return StreamHashResult(sha256=digest.hexdigest(), size_bytes=0, chunks_read=0)
        buf = bytearray(min(chunk_size, total))
        buf_view = memoryview(buf)
        bytes_read = 0
        chunks_read = 0
        while True:
            _check_cancelled(should_cancel, "sha256 stream")
            n = handle.readinto(buf_view)
            if not n:
                break
            digest.update(buf_view[:n])
            bytes_read += n
            chunks_read += 1
            if on_progress is not None:
                fraction = min(1.0, bytes_read / total) if total > 0 else 1.0
                on_progress(
                    StreamHashProgress(bytes_read=bytes_read, total_bytes=total, fraction=fraction)
                )
        if chunks_read == 0 and on_progress is not None:
            on_progress(StreamHashProgress(bytes_read=0, total_bytes=total, fraction=1.0))
    return StreamHashResult(
        sha256=digest.hexdigest(),
        size_bytes=bytes_read,
        chunks_read=chunks_read,
    )


#: Folders of a drive or a card that nobody may list, and that hold no camera files.
_SYSTEM_FOLDERS = frozenset({"system volume information", "$recycle.bin", "lost+found"})


def _is_system_folder(folder: Path, searched: Path) -> bool:
    """Whether *folder*, in the *searched* one, is one of them or in one of them."""
    return folder.is_relative_to(searched) and any(
        name.startswith(".") or name.lower() in _SYSTEM_FOLDERS
        for name in folder.relative_to(searched).parts
    )


@dataclass
class _Candidates:
    """The video files under the searched folders, by size, and the folders that can't be read."""

    extensions: frozenset[str]
    should_cancel: Callable[[], bool] | None
    by_size: dict[int, list[Path]] = field(default_factory=dict)
    seen: set[Path] = field(default_factory=set)
    unread: dict[Path, None] = field(default_factory=dict)

    def add(self, path: Path, inside: Path | None = None) -> bool:
        """Take *path*, unless it is no file or leads out of the folder *inside*. False where
        that can't be told."""
        try:
            resolved = path.resolve()
            if resolved in self.seen or not (inside is None or resolved.is_relative_to(inside)):
                return True
            info = resolved.stat()
        except FileNotFoundError:  # a link to nothing, or a file that went away just now
            return True
        except OSError:
            return os.path.islink(path)
        if stat.S_ISREG(info.st_mode):
            self.seen.add(resolved)
            self.by_size.setdefault(info.st_size, []).append(resolved)
        return True

    def add_folder(self, folder: Path) -> None:
        def refused(unread: Path) -> None:
            if not _is_system_folder(unread, folder):
                self.unread[unread] = None

        try:
            inside = folder.resolve()
        except OSError:
            self.unread[folder] = None
            return
        for dirpath, _dirnames, filenames in os.walk(
            folder, onerror=lambda exc: refused(Path(exc.filename or folder)), followlinks=False
        ):
            _check_cancelled(self.should_cancel, "relink scan")
            for name in filenames:
                path = Path(dirpath, name)
                if path.suffix.lower() in self.extensions and not self.add(path, inside):
                    refused(path.parent)


def _collect_candidates(
    search_paths: Sequence[Path],
    extensions: frozenset[str],
    should_cancel: Callable[[], bool] | None,
) -> _Candidates:
    found = _Candidates(frozenset(ext.lower() for ext in extensions), should_cancel)
    for entry in search_paths:
        _check_cancelled(should_cancel, "relink scan")
        if os.path.isfile(entry):
            found.add(entry)
        else:  # also one that is gone, which the walk says
            found.add_folder(entry)
    for paths in found.by_size.values():
        paths.sort(key=str)
    return found


def _cached_quick_fp(
    path: Path,
    window_bytes: int,
    cache: dict[tuple[Path, int], QuickFingerprint | None],
) -> QuickFingerprint | None:
    key = (path, window_bytes)
    if key not in cache:
        try:
            cache[key] = compute_quick_fp(path, window_bytes=window_bytes)
        except OSError:
            cache[key] = None
    return cache[key]


@dataclass
class _WholeReads:
    """The files that were read in full, each once, however many targets ask."""

    should_cancel: Callable[[], bool] | None
    on_read: Callable[[Path, StreamHashProgress], None] | None
    read: dict[Path, tuple[str, FileStamp] | None] = field(default_factory=dict)

    def sha256(self, path: Path) -> str | None:
        """The hash of *path*, or None where it can't be read."""
        if path not in self.read:
            on_read = self.on_read
            try:
                stamp = file_stamp(path)
                whole = stream_sha256(
                    path,
                    on_progress=partial(on_read, path) if on_read is not None else None,
                    should_cancel=self.should_cancel,
                )
                self.read[path] = whole.sha256, stamp
            except OSError:
                self.read[path] = None
        found = self.read[path]
        return None if found is None else found[0]

    def stamp(self, path: Path) -> FileStamp | None:
        found = self.read.get(path)
        return None if found is None else found[1]


#: A job's refusal is cut there (``services/jobs/job.py``).
_REASON_MOST = 200
#: A name is not cut below this many characters.
_NAME_LEAST = 8


def short_name(name: str, most: int) -> str:
    """*name* with its middle left out where it is longer than *most*: its ends tell files apart."""
    if len(name) <= most:
        return name
    head = most // 2
    return f"{name[:head]}\u2026{name[head + 1 - most :]}"


def _named_apart(paths: Sequence[Path], room: int) -> str:
    """*paths* with as many of their folders as it takes to tell them apart, in *room* characters.

    Where that is too long, the folders between the first ones and the file are left out, and
    then the middle of long names.
    """
    for parts in range(2, 1 + max(len(path.parts) for path in paths)):
        tails = [path.parts[-parts:] for path in paths]
        if len(set(tails)) == len(tails):
            break
    more = [f"{len(tails) - 2} more"] if len(tails) > 3 else []
    shown = tails[:2] if more else tails
    whole = ", ".join([*(Path(*tail).as_posix() for tail in shown), *more])
    if len(whole) <= room:
        return whole
    for folders in range(1, 1 + max(len(tail) for tail in shown)):
        kept = [
            (*tail[:folders], "\u2026", tail[-1]) if len(tail) > folders + 2 else tail
            for tail in shown
        ]
        if len(set(kept)) == len(kept):
            break
    longest = max(len(part) for tail in kept for part in tail)
    for most in range(longest, _NAME_LEAST - 1, -1):
        names = ["/".join(short_name(part, most) for part in tail) for tail in kept]
        said = ", ".join([*names, *more])
        if len(said) <= room:
            break
    return said


def _reason(advice: str, files: Sequence[Path], end: str) -> str:
    """A refusal that names *files* and is never cut: the names get the room the rest leaves."""
    return f"{advice}{_named_apart(files, _REASON_MOST - len(advice) - len(end))}{end}"


def unread_reason(files: Sequence[Path]) -> str:
    """Why none of *files* was taken, which are the target's as far as can be told unread."""
    return _reason(
        "Check the drive or the file permissions, then try again. The right file could be ",
        files,
        ", which can't be read.",
    )


def _resolve_hits(
    target: RelinkTarget,
    hits: Sequence[Path],
    unread: list[Path],
    reads: _WholeReads,
) -> RelinkMatch:
    """The hit that is the target's file. Of identical copies any will do, so one is picked.

    *unread* are files of its size whose samples couldn't be read.
    """
    name = short_name(target.original_name or "The file", 60)
    hits = sorted(
        hits, key=lambda hit: (hit.name != target.original_name, len(hit.parts), str(hit))
    )
    if target.sha256 is not None:
        # A camera file can take minutes to read, so no copy is read after the right one.
        for hit in hits:
            digest = reads.sha256(hit)
            if digest == target.sha256:
                return RelinkMatch(
                    target.media_id, "matched", hit, "sha256", read_at=reads.stamp(hit)
                )
            if digest is None:
                unread.append(hit)
    elif len(hits) > 1:
        digests = {reads.sha256(hit) for hit in hits}
        if None in digests or len(digests) > 1:
            return RelinkMatch(
                target.media_id,
                "ambiguous",
                reason=_reason(
                    "Search a folder that holds only the right file. It could be any of these "
                    "different files: ",
                    hits,
                    ".",
                ),
            )
    if target.sha256 is not None or not hits:
        if unread:
            return RelinkMatch(target.media_id, "missing", reason=unread_reason(unread))
        return RelinkMatch(
            target.media_id,
            "missing",
            reason=f"{name} isn't there. Only the same file counts, not a new export of it.",
            nothing_fits=True,
        )
    return RelinkMatch(
        target.media_id, "matched", hits[0], "quick_fp", read_at=reads.stamp(hits[0])
    )


def relink_by_quick_fp(
    targets: Sequence[RelinkTarget],
    search_paths: Sequence[Path],
    *,
    extensions: frozenset[str] = VIDEO_MEDIA_EXTENSIONS,
    should_cancel: Callable[[], bool] | None = None,
    on_read: Callable[[Path, StreamHashProgress], None] | None = None,
    on_target: Callable[[int], None] | None = None,
    on_unread: Callable[[Path], None] | None = None,
) -> list[RelinkMatch]:
    """Relocate moved or renamed video files by size, ``quick_fp``, and SHA-256 when one is known.

    Only a file with the size and the samples of a target is read in full, and *on_read* is told
    how far that is. *on_target* is told the place of each target as its turn comes, and
    *on_unread* each folder that can't be read, where a file could be.
    """
    candidates = _collect_candidates(search_paths, extensions, should_cancel)
    if on_unread is not None:
        for folder in candidates.unread:
            on_unread(folder)
    qfp_cache: dict[tuple[Path, int], QuickFingerprint | None] = {}
    reads = _WholeReads(should_cancel, on_read)
    results: list[RelinkMatch] = []

    for place, target in enumerate(targets):
        _check_cancelled(should_cancel, "relink")
        if on_target is not None:
            on_target(place)
        hits: list[Path] = []
        unread: list[Path] = []
        for cand in candidates.by_size.get(target.size_bytes, []):
            _check_cancelled(should_cancel, "relink")
            fp = _cached_quick_fp(cand, target.window_bytes, qfp_cache)
            if fp is None:
                unread.append(cand)
            elif fp.digest == target.quick_fp:
                hits.append(cand)
        results.append(_resolve_hits(target, hits, unread, reads))
    return results
