"""Whether the recording room is in use, which is more than a record link being live."""

from __future__ import annotations

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record.service import (
    RecordSessionService,
    hub_has_live_connections,
    record_hub_key,
)


def room_in_use(project: EpisodeProject, *, bypass_cache: bool = False) -> bool:
    """Whether a take or its countdown runs, or someone besides the host is in the room.

    A link nobody has opened is not in use, and nor is the host's own Studio socket, which
    joins as soon as a link exists.
    """
    session_id = RecordSessionService.active_session_id(project, bypass_cache=bypass_cache)
    if session_id is None:
        return False
    room = RecordSessionService(project, session_id=session_id).snapshot()
    return (
        room["state"] in ("recording", "paused")
        or bool(room["pre_roll_left_ms"] or room["countdown_left_ms"])
        or hub_has_live_connections(record_hub_key(project), host=False)
    )
