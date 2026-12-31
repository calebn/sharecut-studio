from __future__ import annotations

from mcp.server import MCPServer

from podcast_mcp.services.collaboration import launch_viewer_for_sharing


def open_gui_tool(
    project_path: str,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    tls: bool = False,
) -> str:
    """Start the DAW web viewer (background) and return its URL.

    Idempotent: if a healthy viewer is already listening on host:port, reuses it
    and optionally opens the browser to this project. Requires the ``gui`` extra
    (``uv sync --extra gui``) and a built ``gui/web`` dist for the HTML UI.
    For a viewer already running on a network address it can instead open no browser, or
    fail; ``hint`` or ``error`` says why.

    Pass ``tls=True`` to serve HTTPS using a local self-signed TLS certificate
    covering ``host`` (required for iPhone/Safari audio playback on a LAN IP).

    Binding every interface (``0.0.0.0`` or ``::``) also returns ``network_url``,
    this computer's network address, when it has one. An assistant's ``network_url``
    has no session token, so another device is refused by it; use
    ``deliver_review_share_tool`` for a link another device can open.

    Loopback binds run immediately. Non-loopback binds obey the shared
    delegated-sharing authorization policy: they run directly for the host or
    under an active scoped host approval; otherwise, at either ``agent_review``
    setting, an assistant's call waits for host approval in Studio's Review Queue
    (``pending_host_approval``) and resumes automatically once approved without
    rerunning.
    """
    return launch_viewer_for_sharing(
        project_path,
        host=host,
        port=port,
        open_browser=open_browser,
        tls=tls,
        surface="mcp",
    ).to_json()


def register(mcp: MCPServer) -> None:
    """Register GUI tools on the MCP server."""
    mcp.tool()(open_gui_tool)
