"""Keep a project's bucket copies when a snapshot is restored."""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.models.video import MediaStorage


def with_remote_copy(sources: Sequence[SourceRecording]) -> list[SourceRecording]:
    """The sources whose record names a copy in the bucket. Nothing may drop one."""
    return [s for s in sources if s.storage is not None and s.storage.remote is not None]


def without_rows_no_edit_made(saved: dict[str, Any], live: dict[str, Any]) -> dict[str, Any]:
    """``live`` editable state without the source rows that are no change from ``saved``.

    A history move carries a row with a bucket copy into a snapshot that lacks it, and a sync
    gives earlier imports their rows (``src_`` ids). Recording either as an edit would drop redo.
    An edit that adds a source changes a track, clip or camera as well. A file that stayed where
    it is now (``_only_here_now``) is no edit either.
    """
    held = {source["id"]: source for source in saved.get("sources", [])}
    rows = [
        _in_the_old_place(source, held.get(source["id"]))
        for source in live.get("sources", [])
        if source["id"] in held
        or not (source["id"].startswith("src_") or (source.get("storage") or {}).get("remote"))
    ]
    return {**live, "sources": rows}


def keep_remote_copies(
    current: Sequence[SourceRecording], snapshot_sources: Sequence[dict[str, Any]]
) -> list[SourceRecording]:
    """The snapshot's sources, each with its ``storage.remote`` taken from ``current`` by id.

    A copy in the bucket is a fact about the world, not an edit, so going back in history never
    adds, drops or un-releases one. A source the project does not hold now keeps the snapshot's,
    and one with a bucket copy that the snapshot does not hold is kept, since only its record says
    where the copy is. So is the place of a camera file whose original is gone.
    """
    restored = [SourceRecording.model_validate(s) for s in snapshot_sources]
    held = {source.id: source for source in current}
    merged = [
        _with_held_remote(source, held[source.id]) if source.id in held else source
        for source in restored
    ]
    known = {source.id for source in restored}
    return merged + [source for source in with_remote_copy(current) if source.id not in known]


def _only_here_now(then: SourceRecording, now: SourceRecording) -> bool:
    """Whether the same video lies in the project now and no longer where it was *then*.

    Collect media brought it in, and the card is empty since, or the copy went to the bucket.
    """
    old, new = then.storage, now.storage
    if old is None or new is None or old.quick_fp is None or old.quick_fp != new.quick_fp:
        return False
    if now.video is None or Path(now.path).is_absolute() or not Path(then.path).is_absolute():
        return False
    # ``Path.is_file`` raises when a network disk is down.
    return (new.remote is not None and new.remote.released) or not os.path.isfile(then.path)


def _in_the_old_place(live: dict[str, Any], saved: dict[str, Any] | None) -> dict[str, Any]:
    """*live* with the place that *saved* has, where a history move kept the copy.

    Collect media itself leaves the same two states, but its original is still there.
    """
    if saved is None or live.get("path") == saved.get("path"):
        return live
    now, then = SourceRecording.model_validate(live), SourceRecording.model_validate(saved)
    if not _only_here_now(then, now):
        return live
    return {**live, "path": saved["path"], "storage": saved["storage"]}


def without_copy(storage: MediaStorage) -> MediaStorage | None:
    """*storage* without its bucket copy, nor the sha256 and size that were recorded with it.

    None where nothing else is left, which is what history has for such a source: a sync is no edit.
    """
    if storage.mode == "copy" and storage.quick_fp is None and storage.bookmark is None:
        return None
    return storage.model_copy(update={"remote": None, "sha256": None, "size_bytes": None})


def _with_held_remote(source: SourceRecording, held: SourceRecording) -> SourceRecording:
    if _only_here_now(source, held):
        return source.model_copy(update={"path": held.path, "storage": held.storage})
    now = held.storage
    remote = now.remote if now is not None else None
    storage = source.storage
    if storage is None:
        return source if remote is None else source.model_copy(update={"storage": now})
    if storage.remote == remote:
        return source
    if now is None or remote is None:
        kept = (
            without_copy(storage)
            if source.video is None
            else storage.model_copy(update={"remote": None})
        )
        return source.model_copy(update={"storage": kept})
    try:
        merged = type(storage).model_validate(
            {**storage.model_dump(), "remote": remote.model_dump()}
        )
    except ValueError:
        merged = now
    return source.model_copy(update={"storage": merged})
