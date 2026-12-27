"""CLI for acoustic before-vs-after bleed diagnostics (#5630)."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from podcast_mcp.cli.context import get_progress
from podcast_mcp.models.actor import agent_is_held
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import BleedDiagnoseService, TrackTopologyService
from podcast_mcp.services.document_sync import submit_debleed, submit_track_debleed
from podcast_mcp.services.jobs import run_audio_edit
from podcast_mcp.util.project_state import RENDER_LOCK_TIMEOUT_SEC

bleed_app = typer.Typer(help="Acoustic bleed verification and diagnostics.")


@bleed_app.command("diagnose")
def bleed_diagnose_cmd(
    project: Path = typer.Argument(..., help="Path to episode project file or folder."),
    start: float | None = typer.Option(None, "--start", help="Window start (timeline seconds)."),
    end: float | None = typer.Option(None, "--end", help="Window end (timeline seconds)."),
    victim: str | None = typer.Option(None, "--victim", help="Victim dialogue track ID."),
    peer: str | None = typer.Option(None, "--peer", help="Peer dialogue track ID."),
    json_output: bool = typer.Option(False, "--json", help="Emit structured JSON report."),
) -> None:
    """Measure before-vs-after acoustic bleed, ±500 ms lag coherence, continuity, and causes."""
    ws = ProjectWorkspace.open(project)
    bundle = BleedDiagnoseService(ws).diagnose(
        start=start,
        end=end,
        victim_track_id=victim,
        peer_track_id=peer,
    )
    if json_output:
        typer.echo(json.dumps(bundle.report, indent=2))
        return
    win = bundle.report["window"]
    typer.echo(f"Bleed diagnosis [{win['start']:.2f}s .. {win['end']:.2f}s] (timeline):")
    if not bundle.report["pairs"]:
        typer.echo("  No dialogue track pairs to diagnose.")
        return
    for pair in bundle.report["pairs"]:
        lag_str = f"{pair['lag_ms']:.1f}ms" if pair["lag_ms"] is not None else "n/a"
        red_str = f"{pair['reduction_db']:.1f}dB" if pair["reduction_db"] is not None else "n/a"
        res_str = (
            f"+{pair['residual_above_floor_db']:.1f}dB"
            if pair["residual_above_floor_db"] is not None
            else "n/a"
        )
        causes_str = ",".join(pair["causes"]) if pair["causes"] else "none"
        typer.echo(
            f"  {pair['victim_track_id']} <- {pair['peer_track_id']}: "
            f"regime={pair['regime']} lag={lag_str} "
            f"ncc={pair['ncc_before']:.2f}->{pair['ncc_after']:.2f} "
            f"reduction={red_str} residual={res_str} "
            f"continuity={pair['room_floor_continuity_score']:.2f} "
            f"preservation={pair['own_speech_preservation_score']:.2f} "
            f"causes={causes_str}"
        )


@bleed_app.command("topology")
def bleed_topology_cmd(
    project: Path = typer.Argument(..., help="Path to episode project file or folder."),
    start: float | None = typer.Option(None, "--start", help="Window start (timeline seconds)."),
    end: float | None = typer.Option(None, "--end", help="Window end (timeline seconds)."),
    json_output: bool = typer.Option(False, "--json", help="Emit structured JSON report."),
) -> None:
    """Find combined call recordings and duplicate copies among the dialogue tracks."""
    ws = ProjectWorkspace.open(project)
    report = TrackTopologyService(ws).report(start=start, end=end)
    if json_output:
        typer.echo(json.dumps(report, indent=2))
        return
    win = report["window"]
    note = " (first part only)" if win["truncated"] else ""
    typer.echo(f"Track topology [{win['start']:.2f}s .. {win['end']:.2f}s]{note}:")
    if not report["pairs"]:
        typer.echo("  No dialogue track pairs to check.")
        return
    for pair in report["pairs"]:
        level = pair["peer_level_db"]
        level_str = f" peer at {level:+.1f}dB" if level is not None else ""
        typer.echo(f"  {pair['track_id']} vs {pair['peer_id']}: {pair['kind']}{level_str}")
    if not report["findings"]:
        typer.echo("Nothing to fix: de-bleed handles these tracks on its own.")
        return
    for finding in report["findings"]:
        typer.echo(finding["message"])
        for action in finding["actions"]:
            mark = " (recommended)" if action["recommended"] else ""
            typer.echo(f"  - {action['label']}{mark}")
        clips = ", ".join(f"{c['start']:.1f}-{c['end']:.1f}s" for c in finding["preview"]["clips"])
        if clips:
            typer.echo(f"  Listen: {finding['preview']['track_id']} at {clips}")


def edit_set_clip_auto_reduction_cmd(
    project: Path = typer.Option(..., "--project"),
    clip: str = typer.Option(..., "--clip", help="Clip id"),
    enabled: bool = typer.Option(
        ...,
        "--enabled/--disabled",
        help="Enable or bypass automatic track bleed reduction on this clip",
    ),
) -> None:
    """Enable or bypass automatic track bleed reduction on one clip."""
    from podcast_mcp.services.document_sync import submit_host_command_result
    from podcast_mcp.util.coded_error import CodedValueError

    ws = ProjectWorkspace.open(project)
    current = next((c for c in ws.project.clips if c.id == clip), None)
    if current is None:
        raise CodedValueError(f"unknown clip_id: {clip!r}", code="clip_not_found")
    result = submit_host_command_result(
        project,
        "SetClipAutoReduction",
        {
            "clip_id": clip,
            "auto_reduction": enabled,
            "expected": {"auto_reduction": current.auto_reduction},
        },
        client_id="cli",
    )
    typer.echo(json.dumps(result, indent=2))


def edit_debleed_cmd(
    project: Path = typer.Option(..., "--project"),
    force: bool = typer.Option(
        False, "--force", help="Recompute de-bleed WAVs even when inputs are unchanged"
    ),
) -> None:
    """Run pre-compression multitrack acoustic de-bleed across dialogue tracks."""
    ws = ProjectWorkspace.open(project)
    if agent_is_held(ws.project):
        result = submit_debleed(ws, force=force)
    else:
        result = run_audio_edit(
            ws,
            "debleed_tracks",
            {"force": force},
            lock_timeout=RENDER_LOCK_TIMEOUT_SEC,
            progress=get_progress(),
        )
    typer.echo(json.dumps(result, indent=2))


def edit_set_debleed_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
    enabled: bool = typer.Option(
        True, "--enabled/--disabled", help="Enable or bypass pre-compression de-bleed on this track"
    ),
) -> None:
    """Enable or bypass pre-compression acoustic de-bleed on a dialogue track."""
    ws = ProjectWorkspace.open(project)
    if agent_is_held(ws.project):
        result = submit_track_debleed(ws, track_id=track, speaker=speaker, enabled=enabled)
    else:
        result = run_audio_edit(
            ws,
            "set_track_debleed",
            {"track_id": track, "speaker": speaker, "enabled": enabled},
            lock_timeout=RENDER_LOCK_TIMEOUT_SEC,
        )
    typer.echo(json.dumps(result, indent=2))
