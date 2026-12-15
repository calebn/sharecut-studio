"""Where a room-tone bed is copied, and whether a land still owes it to the project."""

from __future__ import annotations

from pathlib import Path

from podcast_mcp.edits.session_suggestions import session_suggestion_for
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record.upload import parse_participant_id, parse_session_id
from podcast_mcp.util.atomic_json import copy_file_atomic


def room_tone_missing(
    project: EpisodeProject, session_id: str, track_id: str, staged: bool = False
) -> bool:
    if staged:
        suggestion = session_suggestion_for(project, session_id)
        return suggestion is None or all(bed.track_id != track_id for bed in suggestion.room_tone)
    track = project.track_by_id(track_id)
    # An extracted bed is the pipeline's stand-in: a recorded bed still lands over it.
    return track is None or track.room_tone is None or track.room_tone_origin is not None


def room_tone_raw_rel(session_id: str, participant_id: str) -> str:
    """Return the session-qualified raw path for a room-tone bed."""
    sid = parse_session_id(session_id)
    pid = parse_participant_id(participant_id)
    return f"raw/room-tone/{sid}/{pid}.wav"


def copy_room_tone(
    project: EpisodeProject, acked: Path, session_id: str, participant_id: str
) -> str:
    ws = Path(project.workspace_dir)
    rel = room_tone_raw_rel(session_id, participant_id)
    copy_file_atomic(acked, ws / rel)
    return rel
