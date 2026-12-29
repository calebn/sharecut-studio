"""CLI-oriented orchestration and report formatting for ``podcast bleed`` and de-bleed commands."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from podcast_mcp.models.actor import agent_is_held
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.bleed_diagnose import (
    BleedDiagnoseReport,
    BleedDiagnoseService,
)
from podcast_mcp.services.document.track_topology import (
    TrackTopologyReport,
    TrackTopologyService,
)
from podcast_mcp.services.document_sync import (
    submit_debleed,
    submit_host_command_result,
    submit_track_debleed,
)
from podcast_mcp.services.jobs import run_audio_edit
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import ProgressReporter
from podcast_mcp.util.project_state import RENDER_LOCK_TIMEOUT_SEC


def diagnose_bleed_for_project(
    project: Path,
    *,
    start: float | None = None,
    end: float | None = None,
    victim_track_id: str | None = None,
    peer_track_id: str | None = None,
) -> BleedDiagnoseReport:
    """Run ``BleedDiagnoseService`` on a project path and return its report."""
    ws = ProjectWorkspace.open(project)
    return (
        BleedDiagnoseService(ws)
        .diagnose(
            start=start,
            end=end,
            victim_track_id=victim_track_id,
            peer_track_id=peer_track_id,
        )
        .report
    )


def format_bleed_diagnosis_report(report: Mapping[str, Any]) -> str:
    """Format a ``BleedDiagnoseReport`` mapping for CLI output."""
    win = report["window"]
    lines = [f"Bleed diagnosis [{win['start']:.2f}s .. {win['end']:.2f}s] (timeline):"]
    if not report["pairs"]:
        lines.append("  No dialogue track pairs to diagnose.")
        return "\n".join(lines)
    for pair in report["pairs"]:
        lag_str = f"{pair['lag_ms']:.1f}ms" if pair["lag_ms"] is not None else "n/a"
        red_str = f"{pair['reduction_db']:.1f}dB" if pair["reduction_db"] is not None else "n/a"
        res_str = (
            f"+{pair['residual_above_floor_db']:.1f}dB"
            if pair["residual_above_floor_db"] is not None
            else "n/a"
        )
        causes_str = ",".join(pair["causes"]) if pair["causes"] else "none"
        lines.append(
            f"  {pair['victim_track_id']} <- {pair['peer_track_id']}: "
            f"regime={pair['regime']} lag={lag_str} "
            f"ncc={pair['ncc_before']:.2f}->{pair['ncc_after']:.2f} "
            f"reduction={red_str} residual={res_str} "
            f"continuity={pair['room_floor_continuity_score']:.2f} "
            f"preservation={pair['own_speech_preservation_score']:.2f} "
            f"causes={causes_str}"
        )
    return "\n".join(lines)


def bleed_topology_for_project(
    project: Path,
    *,
    start: float | None = None,
    end: float | None = None,
) -> TrackTopologyReport:
    """Run ``TrackTopologyService`` on a project path and return its report."""
    ws = ProjectWorkspace.open(project)
    return TrackTopologyService(ws).report(start=start, end=end)


def format_track_topology_report(report: Mapping[str, Any]) -> str:
    """Format a ``TrackTopologyReport`` mapping for CLI output."""
    win = report["window"]
    note = " (first part only)" if win["truncated"] else ""
    lines = [f"Track topology [{win['start']:.2f}s .. {win['end']:.2f}s]{note}:"]
    if not report["pairs"]:
        lines.append("  No dialogue track pairs to check.")
        return "\n".join(lines)
    for pair in report["pairs"]:
        level = pair["peer_level_db"]
        level_str = f" peer at {level:+.1f}dB" if level is not None else ""
        lines.append(f"  {pair['track_id']} vs {pair['peer_id']}: {pair['kind']}{level_str}")
    if not report["findings"]:
        lines.append("Nothing to fix: de-bleed handles these tracks on its own.")
        return "\n".join(lines)
    for finding in report["findings"]:
        lines.append(finding["message"])
        for action in finding["actions"]:
            mark = " (recommended)" if action["recommended"] else ""
            lines.append(f"  - {action['label']}{mark}")
        clips = ", ".join(f"{c['start']:.1f}-{c['end']:.1f}s" for c in finding["preview"]["clips"])
        if clips:
            lines.append(f"  Listen: {finding['preview']['track_id']} at {clips}")
    return "\n".join(lines)


def set_clip_auto_reduction_for_project(
    project: Path,
    *,
    clip_id: str,
    enabled: bool,
) -> Mapping[str, Any]:
    """Submit a host ``SetClipAutoReduction`` command after validating clip membership."""
    ws = ProjectWorkspace.open(project)
    current = next((c for c in ws.project.clips if c.id == clip_id), None)
    if current is None:
        raise CodedValueError(f"unknown clip_id: {clip_id!r}", code="clip_not_found")
    return submit_host_command_result(
        project,
        "SetClipAutoReduction",
        {
            "clip_id": clip_id,
            "auto_reduction": enabled,
            "expected": {"auto_reduction": current.auto_reduction},
        },
        client_id="cli",
    )


def debleed_for_project(
    project: Path,
    *,
    force: bool = False,
    progress: ProgressReporter | None = None,
) -> Mapping[str, Any]:
    """Run or hold-submit multitrack acoustic de-bleed for a project."""
    ws = ProjectWorkspace.open(project)
    if agent_is_held(ws.project):
        return submit_debleed(ws, force=force)
    return run_audio_edit(
        ws,
        "debleed_tracks",
        {"force": force},
        lock_timeout=RENDER_LOCK_TIMEOUT_SEC,
        progress=progress,
    )


def set_track_debleed_for_project(
    project: Path,
    *,
    track_id: str | None = None,
    speaker: str | None = None,
    enabled: bool = True,
) -> Mapping[str, Any]:
    """Run or hold-submit per-track de-bleed toggle for a project."""
    ws = ProjectWorkspace.open(project)
    if agent_is_held(ws.project):
        return submit_track_debleed(ws, track_id=track_id, speaker=speaker, enabled=enabled)
    return run_audio_edit(
        ws,
        "set_track_debleed",
        {"track_id": track_id, "speaker": speaker, "enabled": enabled},
        lock_timeout=RENDER_LOCK_TIMEOUT_SEC,
    )


__all__ = [
    "bleed_topology_for_project",
    "debleed_for_project",
    "diagnose_bleed_for_project",
    "format_bleed_diagnosis_report",
    "format_track_topology_report",
    "set_clip_auto_reduction_for_project",
    "set_track_debleed_for_project",
]
