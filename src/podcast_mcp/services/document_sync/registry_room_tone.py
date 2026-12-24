"""Registry entries for the room-tone bed commands."""

from __future__ import annotations

from podcast_mcp.services.document_sync import payloads_room_tone as p
from podcast_mcp.services.document_sync.command_spec import (
    GUI_SENT,
    HOLD,
    CommandSpec,
    named,
)
from podcast_mcp.services.document_sync.handlers import edits

ROOM_TONE_COMMAND_SPECS: dict[str, CommandSpec] = {
    "ExtractRoomToneBed": CommandSpec(
        payload=p.ExtractRoomToneBedPayload,
        handler=edits.extract_room_tone_bed,
        reads_originals=True,
        host_only_reason="decodes the track's whole source audio on the host, which a share link never reaches",
        gui=GUI_SENT,
        mcp=named("extract_room_tone_bed_tool"),
        cli=named("podcast track room-tone extract"),
        agent=HOLD,
    ),
    "ClearExtractedRoomToneBed": CommandSpec(
        payload=p.ClearExtractedRoomToneBedPayload,
        handler=edits.clear_extracted_room_tone_bed,
        host_only_reason="undoes a host-side extraction, which a share link never makes",
        gui=GUI_SENT,
        mcp=named("clear_extracted_room_tone_bed_tool"),
        cli=named("podcast track room-tone clear"),
        agent=HOLD,
    ),
    "ReplaceRoomToneBed": CommandSpec(
        payload=p.ReplaceRoomToneBedPayload,
        handler=edits.replace_room_tone_bed,
        host_only_reason="copies a bed from the host's record store into the project, which a share link never reaches",
        gui=GUI_SENT,
        mcp=named("replace_room_tone_bed_tool"),
        cli=named("podcast track room-tone replace"),
        agent=HOLD,
    ),
    "KeepRoomToneBed": CommandSpec(
        payload=p.KeepRoomToneBedPayload,
        handler=edits.keep_room_tone_bed,
        host_only_reason="answers the host's own record store, which a share link never reaches",
        gui=GUI_SENT,
        mcp=named("keep_room_tone_bed_tool"),
        cli=named("podcast track room-tone keep"),
        agent=HOLD,
    ),
}
