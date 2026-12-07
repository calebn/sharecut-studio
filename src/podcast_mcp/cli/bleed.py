"""CLI for acoustic before-vs-after bleed diagnostics (#5630)."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import BleedDiagnoseService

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
