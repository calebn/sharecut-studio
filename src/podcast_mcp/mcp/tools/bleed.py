"""Host-only MCP tools for acoustic before-vs-after bleed diagnostics (#5630)."""

from __future__ import annotations

from mcp.server import MCPServer
from mcp.types import AudioContent, TextContent

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import BleedDiagnoseService, to_mcp_audio_content


def diagnose_bleed_tool(
    project_path: str,
    start: float | None = None,
    end: float | None = None,
    victim_track_id: str | None = None,
    peer_track_id: str | None = None,
    include_audio: bool = False,
    boost_db: float = 0.0,
) -> str | list[TextContent | AudioContent]:
    """Measure before-vs-after acoustic bleed, ±500 ms lag coherence, continuity, and causes.

    Runs on raw vs processed timeline audio without requiring pre-existing full-episode stems.
    Reports peer-only residual bleed, lag-compensated overlap-normalized NCC up to ±500 ms
    (``comb_filter_risk``, ``echo_risk``, or ``clean``), room-floor continuity / pumping /
    digital-silence dropout scores, own-speech preservation, and worst-first residual windows
    with deterministic root-cause tokens. Set host-only ``include_audio=true`` to attach a
    bounded 16 kHz mono WAV A/B pair (soloed raw victim + soloed processed victim, ``<= 6.0 s``
    each, optional peak-safe ``boost_db`` in ``[-24, +24]`` dB) as MCP ``AudioContent``.
    """
    ws = ProjectWorkspace.open(project_path)
    bundle = BleedDiagnoseService(ws).diagnose(
        start=start,
        end=end,
        victim_track_id=victim_track_id,
        peer_track_id=peer_track_id,
        include_audio=include_audio,
        boost_db=boost_db,
    )
    if not include_audio:
        return to_json(bundle.report)
    return [
        TextContent(type="text", text=to_json(bundle.report)),
        *(to_mcp_audio_content(clip) for clip in bundle.clips),
    ]


def register(mcp: MCPServer) -> None:
    mcp.tool()(diagnose_bleed_tool)
