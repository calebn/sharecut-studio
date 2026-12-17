"""Where a room-tone bed is copied, and whether a land still owes it to the project."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from podcast_mcp.edits.session_suggestions import session_suggestion_for
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record.upload import (
    ROOM_TONE_WAITING_REASONS,
    RecordUploadService,
    parse_participant_id,
    parse_session_id,
)
from podcast_mcp.util.atomic_json import copy_file_atomic
from podcast_mcp.util.hashing import sha256_file

_BED_PATH = re.compile(r"raw/room-tone/(?P<sid>[^/]+)/(?P<pid>[^/]+?)(?:-[0-9a-f]{12})?\.wav")


def room_tone_missing(
    project: EpisodeProject, session_id: str, track_id: str, staged: bool = False
) -> bool:
    if staged:
        suggestion = session_suggestion_for(project, session_id)
        return suggestion is None or all(bed.track_id != track_id for bed in suggestion.room_tone)
    track = project.track_by_id(track_id)
    # An extracted bed is the pipeline's stand-in: a recorded bed still lands over it.
    return track is None or track.room_tone is None or track.room_tone_origin is not None


def room_tone_waits_on_host(row: Mapping[str, Any]) -> bool:
    """Whether a bed row has been held for the host's choice or kept by it, so landing leaves it."""
    return row.get("land_conflict_reason") in ROOM_TONE_WAITING_REASONS


def room_tone_raw_rel(session_id: str, participant_id: str) -> str:
    """Return the session-qualified raw path for a room-tone bed."""
    sid = parse_session_id(session_id)
    pid = parse_participant_id(participant_id)
    return f"raw/room-tone/{sid}/{pid}.wav"


def room_tone_bed_rel(session_id: str, participant_id: str, sha256: str) -> str:
    """Return the content-addressed raw path a Replace writes its copy of a bed to."""
    sid = parse_session_id(session_id)
    pid = parse_participant_id(participant_id)
    return f"raw/room-tone/{sid}/{pid}-{sha256[:12]}.wav"


def is_session_bed(path: str, session_id: str, participant_id: str) -> bool:
    """Whether ``path`` is this person's landed bed or a Replace copy of one of their beds."""
    if path == room_tone_raw_rel(session_id, participant_id):
        return True
    prefix = room_tone_bed_rel(session_id, participant_id, "")[: -len(".wav")]
    stem = path[len(prefix) :] if path.startswith(prefix) else ""
    return (
        len(stem) == len("012345678901.wav")
        and stem.endswith(".wav")
        and all(c in "0123456789abcdef" for c in stem[:12])
    )


def room_tone_bed_owner(rel: str) -> tuple[str, str] | None:
    """The session and participant a ``raw/room-tone`` bed path belongs to, else None."""
    match = _BED_PATH.fullmatch(rel)
    if match is None:
        return None
    try:
        return parse_session_id(match["sid"]), parse_participant_id(match["pid"])
    except ValueError:
        return None


def bed_replace_ask(
    project: EpisodeProject,
    track_id: str,
    session_id: str,
    participant_id: str,
    *,
    same_device: bool | None,
) -> bool:
    """Whether landing this person's bed would swap a bed the host did not give up.

    A track's recorded or assigned bed (no extraction origin) stays until the host chooses.
    The same person's bed from the same session, on the same input, is their own redo and lands.
    """
    track = project.track_by_id(track_id)
    if track is None or track.room_tone is None or track.room_tone_origin is not None:
        return False
    return (
        not is_session_bed(track.room_tone.path, session_id, participant_id)
        or same_device is not True
    )


def bed_sha_prefix(path: str, session_id: str, participant_id: str) -> str | None:
    """The 12 hex digits a content-addressed bed path carries, None for the older fixed path."""
    if path == room_tone_raw_rel(session_id, participant_id) or not is_session_bed(
        path, session_id, participant_id
    ):
        return None
    return path[-len("012345678901.wav") : -len(".wav")]


def session_bed_asks(
    project: EpisodeProject,
    upload: RecordUploadService,
    track_id: str,
    session_id: str,
    bed: Mapping[str, Any],
) -> bool:
    """Whether landing this session's bed (an upload row or a copied item) waits for the host.

    A redo of the track's own bed from this session lands only on the same input device: the
    device the bed landed on is read back from the store, and an unknown device on either side
    asks. A bed whose file is gone from the project asks too, since nothing proves it matches.
    """
    track = project.track_by_id(track_id)
    if track is None or track.room_tone is None or track.room_tone_origin is not None:
        return False
    participant_id = str(bed["participant_id"])
    input_device = bed.get("input_device")
    path = track.room_tone.path
    same_device: bool | None = None
    if is_session_bed(path, session_id, participant_id):
        if not (Path(project.workspace_dir) / path).is_file():
            return True
        prefix = bed_sha_prefix(path, session_id, participant_id) or sha256_file(
            Path(project.workspace_dir) / path
        )
        if str(bed.get("file_sha256") or "").startswith(prefix):
            return False
        held = upload.landed_input_device(session_id, participant_id, prefix)
        if held is not None and input_device is not None:
            same_device = held == input_device
    return bed_replace_ask(project, track_id, session_id, participant_id, same_device=same_device)


def copy_room_tone(
    project: EpisodeProject, acked: Path, session_id: str, participant_id: str, sha256: str
) -> str:
    ws = Path(project.workspace_dir)
    rel = room_tone_bed_rel(session_id, participant_id, sha256)
    copy_file_atomic(acked, ws / rel)
    return rel
