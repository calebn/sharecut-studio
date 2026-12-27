"""Camera video per record session, the guests' and the host's own, for the CLI and MCP.

The sessions list carries live recovery links, so only the named fields leave here.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from typing_extensions import TypedDict

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record.sessions import list_record_sessions
from podcast_mcp.services.record.sessions_video import RecordedUntil, SessionVideo


class PersonVideoStatus(TypedDict):
    participant_id: str
    display_label: str
    removed: bool
    recorded_until: list[RecordedUntil]
    video: SessionVideo | None


class SessionVideoStatus(TypedDict):
    session_id: str
    number: int | None
    name: str | None
    state: str
    video_status: str
    people: list[PersonVideoStatus]


class RecordVideoStatus(TypedDict):
    sessions: list[SessionVideoStatus]


def _person(row: Mapping[str, Any], *, removed: bool) -> PersonVideoStatus:
    return {
        "participant_id": row["participant_id"],
        "display_label": row.get("display_label") or row["display_name"],
        "removed": removed,
        "recorded_until": row["recorded_until"],
        "video": row["video"],
    }


def record_video_status(project: EpisodeProject) -> RecordVideoStatus:
    """Each session's camera video, as the sessions list sums it. Never writes."""
    return {
        "sessions": [
            {
                "session_id": session["session_id"],
                "number": session["number"],
                "name": session["name"],
                "state": session["state"],
                "video_status": session["video_status"],
                "people": [_person(row, removed=False) for row in session["participants"]]
                + [_person(row, removed=True) for row in session["removed_people"]],
            }
            for session in list_record_sessions(project)
        ]
    }


__all__ = ["record_video_status"]
