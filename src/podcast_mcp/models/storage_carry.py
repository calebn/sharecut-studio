"""Keep a project's bucket copies when a snapshot is restored."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.models.video import MediaStorage


def with_remote_copy(sources: Sequence[SourceRecording]) -> list[SourceRecording]:
    """The sources whose record names a copy in the bucket. Nothing may drop one."""
    return [s for s in sources if s.storage is not None and s.storage.remote is not None]


def keep_remote_copies(
    current: Sequence[SourceRecording], snapshot_sources: Sequence[dict[str, Any]]
) -> list[SourceRecording]:
    """The snapshot's sources, each with its ``storage.remote`` taken from ``current`` by id.

    A copy in the bucket is a fact about the world, not an edit, so going back in history never
    adds, drops or un-releases one. A source the project does not hold now keeps the snapshot's,
    and one with a bucket copy that the snapshot does not hold is kept, since only its record says
    where the copy is.
    """
    restored = [SourceRecording.model_validate(s) for s in snapshot_sources]
    held = {source.id: source.storage for source in current}
    merged = [
        _with_held_remote(source, held) if source.id in held else source for source in restored
    ]
    known = {source.id for source in restored}
    return merged + [source for source in with_remote_copy(current) if source.id not in known]


def _with_held_remote(
    source: SourceRecording, held: dict[str, MediaStorage | None]
) -> SourceRecording:
    now = held[source.id]
    remote = now.remote if now is not None else None
    storage = source.storage
    if storage is None:
        return source if remote is None else source.model_copy(update={"storage": now})
    if storage.remote == remote:
        return source
    if now is None or remote is None:
        return source.model_copy(update={"storage": storage.model_copy(update={"remote": None})})
    try:
        merged = type(storage).model_validate(
            {**storage.model_dump(), "remote": remote.model_dump()}
        )
    except ValueError:
        merged = now
    return source.model_copy(update={"storage": merged})
