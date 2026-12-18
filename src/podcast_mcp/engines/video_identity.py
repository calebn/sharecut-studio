"""Content identity, bounded quick-fingerprinting, streaming SHA-256, and relink engine for video."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.util.coded_error import CodedValueError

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
    """Relink outcome for a single ``RelinkTarget``."""

    media_id: str
    status: RelinkStatus
    matched_path: Path | None
    candidates: tuple[Path, ...]
    verified_by: RelinkVerification
    reason: str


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


def _is_readable_file(path: Path) -> bool:
    try:
        resolved = path.resolve()
        if not resolved.is_file():
            return False
        with resolved.open("rb"):
            return True
    except OSError:
        return False


def _collect_dir_candidates(
    directory: Path,
    ext_set: frozenset[str],
    seen: dict[Path, Path],
    should_cancel: Callable[[], bool] | None,
) -> None:
    try:
        root_resolved = directory.resolve()
    except OSError:
        return
    for dirpath, _dirnames, filenames in os.walk(directory, followlinks=False):
        _check_cancelled(should_cancel, "relink scan")
        base = Path(dirpath)
        for fname in filenames:
            cand = base / fname
            if cand.suffix.lower() not in ext_set:
                continue
            try:
                resolved = cand.resolve()
            except OSError:
                continue
            if not resolved.is_relative_to(root_resolved):
                continue
            if resolved not in seen and _is_readable_file(resolved):
                seen[resolved] = resolved


def _collect_candidates(
    search_paths: Sequence[Path],
    extensions: frozenset[str],
    should_cancel: Callable[[], bool] | None,
) -> list[Path]:
    ext_set = frozenset(ext.lower() for ext in extensions)
    seen: dict[Path, Path] = {}
    for entry in search_paths:
        _check_cancelled(should_cancel, "relink scan")
        try:
            if entry.is_dir():
                _collect_dir_candidates(entry, ext_set, seen, should_cancel)
            elif entry.is_file():
                resolved = entry.resolve()
                if resolved not in seen and _is_readable_file(resolved):
                    seen[resolved] = resolved
        except OSError:
            continue
    return sorted(seen.values(), key=lambda p: str(p))


def _index_by_size(candidates: Sequence[Path]) -> dict[int, list[Path]]:
    by_size: dict[int, list[Path]] = {}
    for cand in candidates:
        try:
            size = cand.stat().st_size
        except OSError:
            continue
        by_size.setdefault(size, []).append(cand)
    return by_size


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


def _cached_sha256(
    path: Path,
    cache: dict[Path, str | None],
    should_cancel: Callable[[], bool] | None,
) -> str | None:
    if path not in cache:
        try:
            cache[path] = stream_sha256(path, should_cancel=should_cancel).sha256
        except OSError:
            cache[path] = None
    return cache[path]


def _resolve_single_hit(
    target: RelinkTarget,
    candidate: Path,
    *,
    verify_unique_sha256: bool,
    sha_cache: dict[Path, str | None],
    should_cancel: Callable[[], bool] | None,
) -> RelinkMatch:
    if verify_unique_sha256 and target.sha256 is not None:
        digest = _cached_sha256(candidate, sha_cache, should_cancel)
        if digest != target.sha256:
            return RelinkMatch(
                media_id=target.media_id,
                status="missing",
                matched_path=None,
                candidates=(),
                verified_by="none",
                reason="Candidate quick_fp matched, but full SHA-256 verification failed.",
            )
        return RelinkMatch(
            media_id=target.media_id,
            status="matched",
            matched_path=candidate,
            candidates=(candidate,),
            verified_by="sha256",
            reason="Unique quick_fp match verified by full SHA-256.",
        )
    return RelinkMatch(
        media_id=target.media_id,
        status="matched",
        matched_path=candidate,
        candidates=(candidate,),
        verified_by="quick_fp",
        reason="Unique size and quick_fp match.",
    )


def _resolve_collision_hits(
    target: RelinkTarget,
    hits: tuple[Path, ...],
    *,
    verify_sha256_on_collision: bool,
    sha_cache: dict[Path, str | None],
    should_cancel: Callable[[], bool] | None,
) -> RelinkMatch:
    if not verify_sha256_on_collision or target.sha256 is None:
        return RelinkMatch(
            media_id=target.media_id,
            status="ambiguous",
            matched_path=None,
            candidates=hits,
            verified_by="quick_fp",
            reason=f"Multiple files ({len(hits)}) matched quick_fp; SHA-256 unavailable to disambiguate.",
        )
    sha_hits = tuple(
        cand for cand in hits if _cached_sha256(cand, sha_cache, should_cancel) == target.sha256
    )
    if len(sha_hits) == 1:
        return RelinkMatch(
            media_id=target.media_id,
            status="matched",
            matched_path=sha_hits[0],
            candidates=hits,
            verified_by="sha256",
            reason="quick_fp collision disambiguated by full SHA-256.",
        )
    if len(sha_hits) > 1:
        return RelinkMatch(
            media_id=target.media_id,
            status="ambiguous",
            matched_path=None,
            candidates=sha_hits,
            verified_by="sha256",
            reason=f"Multiple identical copies ({len(sha_hits)}) matched full SHA-256.",
        )
    return RelinkMatch(
        media_id=target.media_id,
        status="missing",
        matched_path=None,
        candidates=hits,
        verified_by="none",
        reason="Multiple quick_fp matches found, but none matched expected SHA-256.",
    )


def relink_by_quick_fp(
    targets: Sequence[RelinkTarget],
    search_paths: Sequence[Path],
    *,
    extensions: frozenset[str] = VIDEO_MEDIA_EXTENSIONS,
    verify_sha256_on_collision: bool = True,
    verify_unique_sha256: bool = False,
    should_cancel: Callable[[], bool] | None = None,
) -> list[RelinkMatch]:
    """Relocate moved or renamed video files by size pre-filter, ``quick_fp``, and optional SHA-256."""
    candidates = _collect_candidates(search_paths, extensions, should_cancel)
    by_size = _index_by_size(candidates)
    qfp_cache: dict[tuple[Path, int], QuickFingerprint | None] = {}
    sha_cache: dict[Path, str | None] = {}
    results: list[RelinkMatch] = []

    for target in targets:
        _check_cancelled(should_cancel, "relink")
        size_matches = by_size.get(target.size_bytes, [])
        hits_list: list[Path] = []
        for cand in size_matches:
            _check_cancelled(should_cancel, "relink")
            fp = _cached_quick_fp(cand, target.window_bytes, qfp_cache)
            if fp is not None and fp.digest == target.quick_fp:
                hits_list.append(cand)
        hits = tuple(hits_list)
        if not hits:
            results.append(
                RelinkMatch(
                    media_id=target.media_id,
                    status="missing",
                    matched_path=None,
                    candidates=(),
                    verified_by="none",
                    reason="No candidate matched size and quick_fp.",
                )
            )
        elif len(hits) == 1:
            results.append(
                _resolve_single_hit(
                    target,
                    hits[0],
                    verify_unique_sha256=verify_unique_sha256,
                    sha_cache=sha_cache,
                    should_cancel=should_cancel,
                )
            )
        else:
            results.append(
                _resolve_collision_hits(
                    target,
                    hits,
                    verify_sha256_on_collision=verify_sha256_on_collision,
                    sha_cache=sha_cache,
                    should_cancel=should_cancel,
                )
            )
    return results
