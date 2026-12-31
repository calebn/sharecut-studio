"""Whether a video file on this computer is still the one the project knows (#6034)."""

from __future__ import annotations

from contextlib import suppress
from pathlib import Path

from podcast_mcp.engines.video_cache import (
    ensure_cache_entry,
    is_entry,
    read_entry_timestamps,
    resolve_video_cache_location,
    validate_quick_fp,
)
from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import FileStamp, file_stamp

VIDEO_FILE_CHANGED = "video_file_changed"
VIDEO_FILE_MISSING = "video_file_missing"

_QUICK_FP: BoundedCache[tuple[str, FileStamp], str] = BoundedCache(maxsize=256)


def file_quick_fp(path: Path) -> str:
    """The ``quick_fp`` of the file at *path* now, read again only when its stamp changed."""
    key = (str(path), file_stamp(path))
    digest = _QUICK_FP.get(key)
    if digest is None:
        digest = compute_quick_fp(path).digest
        _QUICK_FP.put(key, digest)
    return digest


def _verified_stamp(workspace: Path, quick_fp: str) -> FileStamp | None:
    with suppress(OSError, TypeError, ValueError):
        validate_quick_fp(quick_fp)
        entry = resolve_video_cache_location(workspace).cache_root / quick_fp
        if is_entry(entry):
            return FileStamp(*(load_json_object(entry / "verified.json") or {}).get("stamp") or ())
    return None


def _keep_verified(workspace: Path, quick_fp: str, stamp: FileStamp) -> None:
    if _verified_stamp(workspace, quick_fp) == stamp:
        return
    with suppress(OSError, ValueError):
        loc = resolve_video_cache_location(workspace)
        entry = ensure_cache_entry(loc.cache_root, quick_fp, workspace_root=loc.workspace_root)
        write_json_atomic(entry / "verified.json", {"stamp": stamp})


def _changed_since_cached(workspace: Path, quick_fp: str, stamp: FileStamp) -> bool:
    with suppress(OSError, ValueError):
        validate_quick_fp(quick_fp)
        entry = resolve_video_cache_location(workspace).cache_root / quick_fp
        if is_entry(entry):
            made_ns = read_entry_timestamps(entry)[1] * 1_000_000
            return max(stamp.mtime_ns, stamp.ctime_ns) > made_ns
    return False


def looks_changed(
    path: Path, quick_fp: str | None, size_bytes: int | None, workspace: Path | None = None
) -> bool:
    """Whether *path* is another file than the imported one, as far as can be told unread.

    Reading a file can download it from a cloud drive, so a look at a list reads one only when
    its stamp is not the one that last matched in *workspace*, or, where none is kept, when it
    changed after its preview cache entry was made.
    """
    info = path.stat()
    if size_bytes is not None and info.st_size != size_bytes:
        return True
    if quick_fp is None:
        return False
    stamp = file_stamp(info)
    known = _QUICK_FP.get((str(path), stamp))
    if workspace is not None:
        verified = _verified_stamp(workspace, quick_fp)
        if verified is None:
            suspect = known is not None or _changed_since_cached(workspace, quick_fp, stamp)
        else:
            suspect = stamp != verified
        if suspect:
            return is_another_file(path, quick_fp, workspace)
    return known is not None and known != quick_fp


def is_another_file(path: Path, quick_fp: str, workspace: Path | None = None) -> bool:
    """Whether *path* now holds another file than *quick_fp*; one that can't be read does not."""
    try:
        stamp = file_stamp(path)
        if file_quick_fp(path) != quick_fp:
            return True
    except OSError:
        return False
    if workspace is not None:
        _keep_verified(workspace, quick_fp, stamp)
    return False


def require_file(path: Path) -> None:
    """Refuse a place where there is no file."""
    if not path.is_file():
        raise CodedValueError(
            "This video file isn't where it was. Connect its drive, or find it in Cameras.",
            code=VIDEO_FILE_MISSING,
        )


def require_same_file(path: Path, quick_fp: str, workspace: Path | None = None) -> None:
    """Refuse a file that took the place of *quick_fp*."""
    if is_another_file(path, quick_fp, workspace):
        raise CodedValueError(
            "This video file changed since it was imported. Press Use changed file "
            "in Cameras if it is the same recording, or find the original there.",
            code=VIDEO_FILE_CHANGED,
        )
