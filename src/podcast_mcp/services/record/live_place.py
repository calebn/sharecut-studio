"""Where the take that records now goes on the timeline, for the room's clock."""

from __future__ import annotations

from collections.abc import Collection, Mapping

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record.landing_edits import session_edits
from podcast_mcp.services.record.landing_math import (
    record_source_prefix,
    session_end_origin_s,
    session_take_offsets_s,
)
from podcast_mcp.services.record.landing_plan import RecordedTakes
from podcast_mcp.services.record.state import RecordSnapshot
from podcast_mcp.services.record.upload import RecordUploadStore
from podcast_mcp.util.bounded_cache import BoundedCache

_PLACES: BoundedCache[tuple[object, ...], float] = BoundedCache(8)
"""The room asks several times a second, and following hundreds of cuts takes a second."""


def live_take_start_s(
    project: EpisodeProject,
    session_id: str,
    snap: RecordSnapshot,
    uploads: RecordUploadStore,
    tombstoned: Collection[int],
) -> float | None:
    """Where the current take lands: after the edits of the takes before it."""
    from podcast_mcp.services.record.sessions import load_session_landed_origin_s

    end_origin_s = (
        session_end_origin_s(
            project,
            session_id,
            stored_origin_s=load_session_landed_origin_s(project, session_id),
        )
        if snap.target.kind == "end"
        else None
    )
    offsets = session_take_offsets_s(
        snap.takes,
        project.clips,
        session_id,
        snap.target,
        tombstoned=frozenset(tombstoned),
        origin_override_s=end_origin_s,
    )
    recorded = offsets.get(snap.take_index)
    if recorded is None:
        return None
    key = _state(project, session_id, snap.take_index, offsets)
    if (place := _PLACES.get(key)) is None:
        place = _after_edits(project, session_id, snap, uploads, offsets)
        _PLACES.put(key, place)
    return place


def _after_edits(
    project: EpisodeProject,
    session_id: str,
    snap: RecordSnapshot,
    uploads: RecordUploadStore,
    offsets: Mapping[int, float],
) -> float:
    recorded = offsets[snap.take_index]
    prefix = record_source_prefix(session_id)
    if not any((clip.source_id or "").startswith(prefix) for clip in project.clips):
        return recorded
    from podcast_mcp.services.pipeline import run_defaults_for

    takes = RecordedTakes(
        snap=snap, offsets=offsets, segments=uploads.status(session_id=session_id)
    )
    defaults = dict(run_defaults_for(project.workspace_path()))
    edits = session_edits(project, takes, session_id, (), defaults=defaults)
    if edits is None or snap.take_index in edits.takes:
        return recorded
    return edits.after(snap.take_index, recorded)


def _state(
    project: EpisodeProject, session_id: str, take: int, offsets: Mapping[int, float]
) -> tuple[object, ...]:
    """All that the place depends on."""
    return (
        str(project.workspace_path()),
        session_id,
        take,
        tuple(offsets.items()),
        tuple(
            (c.source_id, c.source_start, c.source_end, c.timeline_start, c.timing is None)
            for c in project.clips
        ),
        tuple(record.id for record in project.editorial.edit_log),
    )
