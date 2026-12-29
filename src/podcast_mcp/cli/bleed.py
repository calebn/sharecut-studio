"""CLI for acoustic before-vs-after bleed diagnostics (#5630). Thin over ``services.document``."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from podcast_mcp.cli.context import get_progress
from podcast_mcp.services.document import (
    bleed_topology_for_project,
    debleed_for_project,
    diagnose_bleed_for_project,
    format_bleed_diagnosis_report,
    format_track_topology_report,
    set_clip_auto_reduction_for_project,
    set_track_debleed_for_project,
)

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
    report = diagnose_bleed_for_project(
        project,
        start=start,
        end=end,
        victim_track_id=victim,
        peer_track_id=peer,
    )
    if json_output:
        typer.echo(json.dumps(report, indent=2))
        return
    typer.echo(format_bleed_diagnosis_report(report))


@bleed_app.command("topology")
def bleed_topology_cmd(
    project: Path = typer.Argument(..., help="Path to episode project file or folder."),
    start: float | None = typer.Option(None, "--start", help="Window start (timeline seconds)."),
    end: float | None = typer.Option(None, "--end", help="Window end (timeline seconds)."),
    json_output: bool = typer.Option(False, "--json", help="Emit structured JSON report."),
) -> None:
    """Find combined call recordings and duplicate copies among the dialogue tracks."""
    report = bleed_topology_for_project(project, start=start, end=end)
    if json_output:
        typer.echo(json.dumps(report, indent=2))
        return
    typer.echo(format_track_topology_report(report))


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
    result = set_clip_auto_reduction_for_project(project, clip_id=clip, enabled=enabled)
    typer.echo(json.dumps(result, indent=2))


def edit_debleed_cmd(
    project: Path = typer.Option(..., "--project"),
    force: bool = typer.Option(
        False, "--force", help="Recompute de-bleed WAVs even when inputs are unchanged"
    ),
) -> None:
    """Run pre-compression multitrack acoustic de-bleed across dialogue tracks."""
    result = debleed_for_project(project, force=force, progress=get_progress())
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
    result = set_track_debleed_for_project(
        project,
        track_id=track,
        speaker=speaker,
        enabled=enabled,
    )
    typer.echo(json.dumps(result, indent=2))
