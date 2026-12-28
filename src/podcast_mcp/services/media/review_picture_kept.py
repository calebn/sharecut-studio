"""The pictures drawn for review links, each kept so that it is drawn once for everybody (#6044).

They are kept in the preview cache beside a file that the link shows. So they stay for as long as
that file does, which is while a link needs it, and go when it is cleared.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Callable, Sequence
from contextlib import suppress
from pathlib import Path
from weakref import WeakValueDictionary

from podcast_mcp.engines.video_cache import ensure_cache_entry, resolve_cache_bucket_path
from podcast_mcp.services.media.review_picture_plan import PicturePlan
from podcast_mcp.services.media.video_proxies import VideoProxyService
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.hashing import short_digest

log = logging.getLogger(__name__)

#: Another one when the same show is drawn in another way, so that no older picture is served.
_DRAWN_REV = 1
_KEPT_BYTES = 200 * 1024 * 1024
_FOLDER = "over"

_TURNS: WeakValueDictionary[str, threading.Lock] = WeakValueDictionary()
_TURNS_GUARD = threading.Lock()


def kept_picture(
    plan: PicturePlan, root: Path, what: Sequence[object], draw: Callable[[], bytes]
) -> bytes:
    """What *draw* makes of *what*. Those who ask for the same at the same time wait for it."""
    kept = _kept_at(plan, root, short_digest(json.dumps([_DRAWN_REV, *what]), 32))
    if kept is None:
        return draw()
    with _TURNS_GUARD:
        turn = _TURNS.setdefault(str(kept), threading.Lock())
    with turn:
        with suppress(OSError):
            data = kept.read_bytes()
            os.utime(kept)  # The ones that nobody asks for go first.
            return data
        data = draw()
        try:
            _keep(plan, root, kept, data)
        except (CodedValueError, OSError) as exc:
            log.warning("Could not keep a picture of a review link: %s", exc)
        return data


def _kept_at(plan: PicturePlan, root: Path, name: str) -> Path | None:
    """Where the picture *name* is kept. None for a link that shows no file, so nothing is."""
    loc = VideoProxyService(root).cache_location()
    beside = min(plan.quick_fps(), default=None)
    if beside is None:
        return None
    try:
        folder = resolve_cache_bucket_path(
            loc.cache_root, beside, "stills", workspace_root=loc.workspace_root
        )
    except CodedValueError:
        return None
    kept = folder / _FOLDER / name
    return None if kept.parent.is_symlink() or kept.is_symlink() else kept


def _keep(plan: PicturePlan, root: Path, kept: Path, data: bytes) -> None:
    loc = VideoProxyService(root).cache_location()
    ensure_cache_entry(loc.cache_root, min(plan.quick_fps()), workspace_root=loc.workspace_root)
    atomic_write(kept, lambda out: out.write(data))
    files = []
    for path in kept.parent.iterdir():
        with suppress(OSError):
            stamp = file_stamp(path)
            files.append((stamp.mtime_ns, stamp.size, path))
    too_much = sum(size for _made, size, _path in files) - _KEPT_BYTES
    for _made, size, path in sorted(files):
        if too_much <= 0:
            break
        if path != kept:
            with suppress(OSError):
                path.unlink()
                too_much -= size
