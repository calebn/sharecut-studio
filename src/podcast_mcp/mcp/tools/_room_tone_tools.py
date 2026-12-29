from __future__ import annotations

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.document_sync import submit_host_command_result


def extract_room_tone_bed_tool(project_path: str, track_id: str) -> str:
    """Cut a room-tone bed for ``track_id`` from its own quiet stretch, in one undo step.

    The bed is what later fills (tighten pads and mutes, gap fills, gate fill) use in
    place of comfort noise. A track with a recorded or assigned bed, or whose audio is
    unchanged since the last extraction, is left as it is. With no clean stretch the reply
    says why (``extracted: false`` plus ``reason``). Undo restores the earlier bed state.
    A later ``clear_extracted_room_tone_bed_tool`` keeps automatic extraction off for the
    track until a successful explicit Extract.
    """
    return to_json(
        submit_host_command_result(project_path, "ExtractRoomToneBed", {"track_id": track_id})
    )


def clear_extracted_room_tone_bed_tool(project_path: str, track_id: str) -> str:
    """Take the extracted room-tone bed off ``track_id``, in one undo step.

    Only a bed cut from the track's own audio goes; a recorded or assigned bed is never
    removed (``cleared: false``, ``reason: recorded_bed``). Fills baked into mutes keep their
    own copy of the bed; fills under timing holes follow the track's bed. Undo brings the bed
    back. Automatic extraction leaves the bed off until a successful explicit Extract.
    """
    return to_json(
        submit_host_command_result(
            project_path, "ClearExtractedRoomToneBed", {"track_id": track_id}
        )
    )


def replace_room_tone_bed_tool(
    project_path: str, session_id: str, participant_id: str, track_id: str | None = None
) -> str:
    """Give a track the room-tone bed a record session kept, in one undo step.

    Only on this request does a recorded bed replace the track's current one. ``track_id``
    names the track; left out, it is the track the session's landing matched ``participant_id``
    to. The reply says ``replaced: true`` with the new ``path`` and the ``previous_path``, or
    ``replaced: false`` with a ``reason``: ``no_bed`` (nothing was recorded), ``bed_missing``
    (the file is gone), ``bed_changed`` (it changed on disk), ``already_current``,
    ``no_track`` (no matched track and no ``track_id``), ``missing_track`` or
    ``not_dialogue_track``. Undo restores the earlier bed.
    """
    payload = {"session_id": session_id, "participant_id": participant_id}
    if track_id is not None:
        payload["track_id"] = track_id
    return to_json(submit_host_command_result(project_path, "ReplaceRoomToneBed", payload))


def keep_room_tone_bed_tool(project_path: str, session_id: str, participant_id: str) -> str:
    """Keep the track's current room tone and leave a session's new bed unused, the answer to the ask.

    A recorded or assigned bed is never swapped for a later session's bed on its own: landing holds
    the new one until the host chooses. This keeps the current bed (``kept: true``); the project and
    its History do not change, and the new bed stays in the record store, so
    ``replace_room_tone_bed_tool`` can still give it to a track later. The reply says
    ``kept: false`` with a ``reason`` of ``no_bed`` (nothing was recorded) or ``not_waiting``
    (the bed already landed, or has not been held for the host).
    """
    return to_json(
        submit_host_command_result(
            project_path,
            "KeepRoomToneBed",
            {"session_id": session_id, "participant_id": participant_id},
        )
    )
