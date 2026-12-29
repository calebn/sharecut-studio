from __future__ import annotations

from podcast_mcp.services.collaboration import ReviewRole
from podcast_mcp.services.document_sync.command_spec import (
    GENERIC_CLI,
    GENERIC_MCP,
    GUI_SENT,
    HOLD,
    CommandSpec,
    gap,
    named,
)
from podcast_mcp.services.document_sync.handlers import episode
from podcast_mcp.services.document_sync.handlers.media_import import compare_batch
from podcast_mcp.services.document_sync.payloads_media import ImportMediaBatchPayload
from podcast_mcp.services.document_sync.payloads_tracks import SetTrackMediaPayload

MEDIA_COMMAND_SPECS: dict[str, CommandSpec] = {
    "ImportMediaBatch": CommandSpec(
        payload=ImportMediaBatchPayload,
        handler=episode.import_media_batch,
        prepare=compare_batch,
        guest=ReviewRole.EDITOR,
        gui=GUI_SENT,
        mcp=named(GENERIC_MCP),
        cli=named(GENERIC_CLI),
        agent=HOLD,
    ),
    "SetTrackMedia": CommandSpec(
        payload=SetTrackMediaPayload,
        handler=episode.set_track_media,
        prepare=episode.compare_track_media,
        guest=ReviewRole.EDITOR,
        gui=GUI_SENT,
        mcp=named("track_set_media_tool"),
        cli=gap(
            "podcast doc submit attaches audio already in the workspace raw/ folder; importing a file "
            "from elsewhere (the GUI upload) has no CLI, and podcast episode add-track adds a new track",
            GENERIC_CLI,
            partial=True,
        ),
        agent=HOLD,
    ),
}
