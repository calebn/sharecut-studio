"""Whether a video file on this computer is still the one the project knows (#6034)."""

from __future__ import annotations

from pathlib import Path

from podcast_mcp.engines.video_identity import compute_quick_fp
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


def looks_changed(path: Path, quick_fp: str | None, size_bytes: int | None) -> bool:
    """Whether *path* is another file than the imported one, as far as can be told unread.

    Reading a file can download it from a cloud drive, which a look at a list must not start.
    """
    info = path.stat()
    if size_bytes is not None and info.st_size != size_bytes:
        return True
    known = _QUICK_FP.get((str(path), file_stamp(info)))
    return known is not None and quick_fp is not None and known != quick_fp


def is_another_file(path: Path, quick_fp: str) -> bool:
    """Whether *path* now holds another file than *quick_fp*; one that can't be read does not."""
    try:
        return file_quick_fp(path) != quick_fp
    except OSError:
        return False


def require_file(path: Path) -> None:
    """Refuse a place where there is no file."""
    if not path.is_file():
        raise CodedValueError(
            "This video file isn't where it was. Connect its drive, or find it in Cameras.",
            code=VIDEO_FILE_MISSING,
        )


def require_same_file(path: Path, quick_fp: str) -> None:
    """Refuse a file that took the place of *quick_fp*."""
    if is_another_file(path, quick_fp):
        raise CodedValueError(
            "This video file changed since it was imported. Press Use changed file "
            "in Cameras if it is the same recording, or find the original there.",
            code=VIDEO_FILE_CHANGED,
        )
