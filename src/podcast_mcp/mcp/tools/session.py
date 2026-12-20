from __future__ import annotations

from mcp.server import MCPServer

from podcast_mcp.mcp.args import JsonObject
from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import SessionControlService


def get_session_state_tool(project_path: str) -> str:
    """Read shared DAW/agent session state (playhead, region, mode, selection).

    Also reports ``agent_review`` (``required`` or ``off``): whether the host's assistants wait
    for the host to approve their edits. Only the host changes it.
    """
    ws = ProjectWorkspace.open(project_path)
    state = SessionControlService(ws).get_state()
    agent_review = ws.project.meta.agent_review
    if state is None:
        return to_json(
            {
                "available": False,
                "agent_review": agent_review,
                "hint": "Call open_gui_tool (or podcast gui --background) or play/seek to create session state",
            },
        )
    return to_json({"available": True, "agent_review": agent_review, **state})


def get_session_presence_tool(project_path: str) -> str:
    """Who is in the ShareCut Studio session: display names, cursor, selection, viewport, transport, follow relationships.

    `viewport` is the time window a follower should show. Near the start of a
    phone's fixed-playhead timeline it begins at 0 and can be wider than what
    is on that screen.
    """
    ws = ProjectWorkspace.open(project_path)
    roster = SessionControlService(ws).presence()
    if not roster:
        return to_json(
            {
                "available": True,
                "clients": [],
                "hint": "No live clients. Open ShareCut Studio or wait for a guest to join.",
            },
        )
    return to_json({"available": True, "clients": roster})


def seek_session_tool(
    project_path: str,
    playhead_sec: float,
    selection: JsonObject | None = None,
) -> str:
    """Seek the open DAW playhead (no OS audio). Optional selection highlights a modifier."""
    ws = ProjectWorkspace.open(project_path)
    state = SessionControlService(ws).seek(playhead_sec, selection=selection)
    return to_json(state)


def set_session_selection_tool(
    project_path: str,
    selection: JsonObject | None = None,
) -> str:
    """Highlight a DAW modifier: selection {kind, id?, track_id?, time?}; null or omit to clear."""
    ws = ProjectWorkspace.open(project_path)
    state = SessionControlService(ws).set_selection(selection)
    return to_json(state)


def set_session_playing_tool(project_path: str, playing: bool) -> str:
    """Start or pause DAW browser transport (no OS audio)."""
    ws = ProjectWorkspace.open(project_path)
    state = SessionControlService(ws).set_playing(playing)
    return to_json(state)


def stop_session_tool(project_path: str) -> str:
    """Pause DAW transport in place and clear the highlight region (GUI Pause and return (K) also returns to the play start; this tool does not)."""
    ws = ProjectWorkspace.open(project_path)
    state = SessionControlService(ws).stop()
    return to_json(state)


def set_session_mode_tool(project_path: str, mode: str) -> str:
    """Set DAW audition mode: mix | fx | raw."""
    ws = ProjectWorkspace.open(project_path)
    state = SessionControlService(ws).set_mode(mode)
    return to_json(state)


def set_session_region_tool(
    project_path: str,
    start_sec: float,
    end_sec: float,
    playing: bool = False,
    query: str | None = None,
    selection: JsonObject | None = None,
) -> str:
    """Highlight a timeline region in the DAW; optionally start browser playback."""
    ws = ProjectWorkspace.open(project_path)
    state = SessionControlService(ws).set_region(
        start_sec,
        end_sec,
        playing=playing,
        query=query,
        selection=selection,
    )
    return to_json(state)


def register(mcp: MCPServer) -> None:
    """Register session control tools on the MCP server."""
    mcp.tool()(get_session_state_tool)
    mcp.tool()(get_session_presence_tool)
    mcp.tool()(seek_session_tool)
    mcp.tool()(set_session_selection_tool)
    mcp.tool()(set_session_playing_tool)
    mcp.tool()(stop_session_tool)
    mcp.tool()(set_session_mode_tool)
    mcp.tool()(set_session_region_tool)
