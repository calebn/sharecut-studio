"""Host-only MCP tools for pre-compression acoustic de-bleed and bleed diagnostics (#5630, #5631)."""

from __future__ import annotations

from mcp.server import MCPServer
from mcp.types import AudioContent, TextContent

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    BleedDiagnoseService,
    to_mcp_audio_content,
)
from podcast_mcp.services.jobs import run_audio_edit
from podcast_mcp.util.project_state import REQUEST_RENDER_LOCK_TIMEOUT_SEC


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


def debleed_tracks_tool(
    project_path: str,
    force: bool = False,
) -> str:
    """Run pre-compression multitrack acoustic de-bleed across aligned dialogue tracks.

    Produces per-track de-bled source WAVs under ``artifacts/debleed/`` using lag-compensated
    expander + spectral postfilter de-bleed before compression and mastering. Tracks with
    ``debleed_disabled=true`` are bypassed. One History Undo reverses the change.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(
        run_audio_edit(
            ws,
            "debleed_tracks",
            {"force": force},
            lock_timeout=REQUEST_RENDER_LOCK_TIMEOUT_SEC,
        )
    )


def set_track_debleed_tool(
    project_path: str,
    enabled: bool,
    track_id: str | None = None,
    speaker: str | None = None,
) -> str:
    """Enable or bypass pre-compression acoustic de-bleed on one dialogue track."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(
        run_audio_edit(
            ws,
            "set_track_debleed",
            {"track_id": track_id, "speaker": speaker, "enabled": enabled},
            lock_timeout=REQUEST_RENDER_LOCK_TIMEOUT_SEC,
        )
    )


def register(mcp: MCPServer) -> None:
    for fn in (diagnose_bleed_tool, debleed_tracks_tool, set_track_debleed_tool):
        mcp.tool()(fn)
