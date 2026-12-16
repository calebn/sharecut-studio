from __future__ import annotations

from mcp.server import MCPServer

from podcast_mcp.mcp.tools import (
    align,
    bleed,
    clips,
    comments,
    deliver,
    document,
    edits,
    episode,
    feed,
    gui,
    history,
    ingest,
    kits,
    models,
    pipeline,
    play,
    record,
    review,
    segments,
    session,
    speaker,
    timeline,
    transcript,
)


def register_all(mcp: MCPServer) -> None:
    episode.register(mcp)
    transcript.register(mcp)
    align.register(mcp)
    bleed.register(mcp)
    edits.register(mcp)
    timeline.register(mcp)
    clips.register(mcp)
    comments.register(mcp)
    deliver.register(mcp)
    document.register(mcp)
    feed.register(mcp)
    review.register_core(mcp)
    pipeline.register(mcp)
    models.register(mcp)
    history.register(mcp)
    play.register(mcp)
    record.register(mcp)
    session.register(mcp)
    segments.register(mcp)
    kits.register(mcp)
    ingest.register(mcp)
    speaker.register(mcp)
    gui.register(mcp)
    from podcast_mcp.extensions.loader import load_extensions

    registry = load_extensions()
    for registrar in registry.mcp_registrars:
        registrar(mcp)
