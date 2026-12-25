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
    storage,
    timeline,
    transcript,
    video,
    video_camera,
)


def register_all(mcp: MCPServer, *, profile: str | None = None) -> None:
    from podcast_mcp.util.mcp_profiles import host_profile_tools

    allowed = host_profile_tools(profile)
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
    storage.register(mcp)
    gui.register(mcp)
    video.register(mcp)
    video_camera.register(mcp)
    from podcast_mcp.extensions.loader import load_extensions

    registry = load_extensions()
    for registrar in registry.mcp_registrars:
        registrar(mcp)
    if allowed is not None:
        for tool in list(mcp._tool_manager.list_tools()):
            if tool.name not in allowed:
                mcp.remove_tool(tool.name)
