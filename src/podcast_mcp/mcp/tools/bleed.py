"""MCP tools for acoustic de-bleed, bleed diagnostics and track topology (#5630, #5631, #5693)."""

from __future__ import annotations

from mcp.server import MCPServer
from mcp.types import AudioContent, TextContent

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    BleedDiagnoseService,
    TrackTopologyService,
    to_mcp_audio_content,
)
from podcast_mcp.services.document_sync import prepare_unless_held, submit_host_command_result
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.tracks import resolve_track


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
    with deterministic root-cause tokens. Set ``include_audio=true`` to attach a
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


def track_topology_tool(
    project_path: str,
    start: float | None = None,
    end: float | None = None,
) -> str:
    """Find combined call recordings and duplicate copies among the dialogue tracks.

    Read-only; runs on raw timeline audio, no stems needed. ``pairs`` lists every dialogue
    track pair both ways as ``independent``, ``bleed``, ``contains_peer``, ``duplicate`` or
    ``unknown``. Clean mics and bleed need nothing: de-bleed handles them. Each
    ``contains_peer`` (a track carrying its peer's voice at full level, like a combined call
    recording) and each ``duplicate`` pair is also a ``finding`` with a plain message, the
    ways to fix it (each naming the tool that does it, the recommended one first) and a
    timeline preview: one 10 s span holding both voices, or two 5 s spans, one per voice.
    Without ``end``, at most the first 30 minutes are read (``window.truncated``).
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(TrackTopologyService(ws).report(start=start, end=end))


def debleed_tracks_tool(
    project_path: str,
    force: bool = False,
) -> str:
    """Run pre-compression multitrack acoustic de-bleed across aligned dialogue tracks.

    Produces per-track de-bled source WAVs under ``artifacts/debleed/`` using lag-compensated
    expander + spectral postfilter de-bleed before compression and mastering. Tracks with
    ``debleed_disabled=true`` are bypassed. One History Undo by the host reverses the change. An
    agent's call is held for the host by default (the reply is pending_host_approval and no
    audio changes until the host approves; stop and wait, do not retry; after approval the item
    stays listed while the de-bleed runs); the counts come back
    only at agent review `off`, where the audio is prepared first and then applies at once.
    """
    prepare_unless_held(project_path, "DebleedTracks", {"force": force})
    return to_json(submit_host_command_result(project_path, "DebleedTracks", {"force": force}))


def set_track_debleed_tool(
    project_path: str,
    enabled: bool,
    track_id: str | None = None,
    speaker: str | None = None,
) -> str:
    """Enable or bypass pre-compression acoustic de-bleed on one dialogue track.

    A speaker name is resolved to its track id now, so a later rename cannot change what the
    host approves. An agent's call is held for the host by default (pending_host_approval; the
    track keeps its audio until the host approves; stop and wait, do not retry; after approval
    the item stays listed while the job runs); at agent review `off` it applies at once.
    """
    ws = ProjectWorkspace.open(project_path)
    resolved = resolve_track(ws.project, track_id=track_id, speaker=speaker)
    payload = {"track_id": resolved, "enabled": enabled}
    prepare_unless_held(project_path, "SetTrackDebleed", payload)
    return to_json(submit_host_command_result(project_path, "SetTrackDebleed", payload))


def set_clip_auto_reduction_tool(project_path: str, clip_id: str, auto_reduction: bool) -> str:
    """Enable or bypass automatic track bleed reduction on one clip.

    One undo step covers the change; turning it off restores the clip's un-reduced source
    audio without changing sibling clips and marks the track's stem stale.
    """
    ws = ProjectWorkspace.open(project_path)
    clip = next((c for c in ws.project.clips if c.id == clip_id), None)
    if clip is None:
        raise CodedValueError(
            f"unknown clip_id: {clip_id!r}; call list_clips_tool to see valid clip IDs",
            code="clip_not_found",
        )
    return to_json(
        submit_host_command_result(
            project_path,
            "SetClipAutoReduction",
            {
                "clip_id": clip_id,
                "auto_reduction": bool(auto_reduction),
                "expected": {"auto_reduction": clip.auto_reduction},
            },
        )
    )


def register(mcp: MCPServer) -> None:
    for fn in (
        diagnose_bleed_tool,
        track_topology_tool,
        debleed_tracks_tool,
        set_track_debleed_tool,
        set_clip_auto_reduction_tool,
    ):
        mcp.tool()(fn)
