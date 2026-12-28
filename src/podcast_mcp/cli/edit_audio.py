"""Audio diagnostics, reconciliation, and bleed subcommands registered on ``podcast edit``."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import typer

import podcast_mcp.services.document_sync as document_sync
from podcast_mcp.cli.bleed import (
    edit_debleed_cmd,
    edit_set_clip_auto_reduction_cmd,
    edit_set_debleed_cmd,
)
from podcast_mcp.cli.context import get_progress
from podcast_mcp.cli.edit_submit import cli_submit
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import AnalysisService


def edit_analyze_cleanup_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
) -> None:
    svc = AnalysisService(ProjectWorkspace.open(project))
    typer.echo(
        json.dumps(
            svc.analyze_cleanup(track_id=track, speaker=speaker, progress=get_progress()), indent=2
        )
    )


def edit_audio_diagnostics_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
    start: float | None = typer.Option(None, "--start"),
    end: float | None = typer.Option(None, "--end"),
) -> None:
    svc = AnalysisService(ProjectWorkspace.open(project))
    typer.echo(
        json.dumps(
            svc.audio_diagnostics(track_id=track, speaker=speaker, start_sec=start, end_sec=end),
            indent=2,
        )
    )


def edit_recommend_fades_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
) -> None:
    svc = AnalysisService(ProjectWorkspace.open(project))
    typer.echo(json.dumps(svc.recommend_fades(track_id=track, speaker=speaker), indent=2))


def edit_low_audibility_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
) -> None:
    svc = AnalysisService(ProjectWorkspace.open(project))
    typer.echo(
        json.dumps(
            svc.low_audibility_words(track_id=track, speaker=speaker, progress=get_progress()),
            indent=2,
        )
    )


def edit_suppress_low_audibility_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
) -> None:
    reply = document_sync.submit_host_document_command(
        project,
        "SuppressLowAudibility",
        {"track_id": track, "speaker": speaker},
        client_id="cli:host",
    )
    typer.echo(json.dumps(document_sync.host_command_result(reply), indent=2))


def edit_gate_overreach_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
) -> None:
    svc = AnalysisService(ProjectWorkspace.open(project))
    typer.echo(
        json.dumps(
            svc.gate_overreach(track_id=track, speaker=speaker, progress=get_progress()), indent=2
        )
    )


def edit_audibility_map_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
) -> None:
    svc = AnalysisService(ProjectWorkspace.open(project))
    typer.echo(
        json.dumps(
            svc.audibility_map(track_id=track, speaker=speaker, progress=get_progress()), indent=2
        )
    )


def edit_flagged_words_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
) -> None:
    svc = AnalysisService(ProjectWorkspace.open(project))
    typer.echo(
        json.dumps(
            svc.flagged_words(track_id=track, speaker=speaker, progress=get_progress()), indent=2
        )
    )


def edit_reconciliation_status_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(json.dumps(AnalysisService(ws).reconciliation_status(), indent=2))


def edit_reconcile_transcript_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Preview suppressions without applying (default applies per transcript_mode)",
    ),
    apply: bool = typer.Option(
        False,
        "--apply",
        help="Force apply even when transcript_mode is flag or suggest",
    ),
    start: float | None = typer.Option(None, "--start", help="Limit to words at/after (sec)"),
    end: float | None = typer.Option(None, "--end", help="Limit to words before (sec)"),
) -> None:
    result: Mapping[str, Any]
    if dry_run:
        ws = ProjectWorkspace.open(project)
        result = AnalysisService(ws).preview_reconcile_transcript(
            track_id=track,
            speaker=speaker,
            start_sec=start,
            end_sec=end,
            progress=get_progress(),
        )
    else:
        dry_run_param: Literal[False] | None = False if apply else None
        result = cli_submit(
            project,
            "ReconcileTranscript",
            {
                "track_id": track,
                "speaker": speaker,
                "dry_run": dry_run_param,
                "start_sec": start,
                "end_sec": end,
            },
        )
    typer.echo(json.dumps(result, indent=2))


def edit_bleed_words_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
    start: float | None = typer.Option(None, "--start"),
    end: float | None = typer.Option(None, "--end"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(
        json.dumps(
            AnalysisService(ws).list_bleed_words(
                track_id=track,
                speaker=speaker,
                start_sec=start,
                end_sec=end,
                progress=get_progress(),
            ),
            indent=2,
        )
    )


def edit_suppress_bleed_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str | None = typer.Option(None, "--track"),
    speaker: str | None = typer.Option(None, "--speaker"),
    start: float | None = typer.Option(None, "--start"),
    end: float | None = typer.Option(None, "--end"),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Preview candidates without applying (default applies suppressions)",
    ),
    words_json: str | None = typer.Option(
        None,
        "--words-json",
        help="JSON array of {track_id, source_id?, word_index}; source_id is required on a multi-take lane",
    ),
    exclude_words_json: str | None = typer.Option(
        None, "--exclude-words-json", help="JSON array of word keys to skip"
    ),
) -> None:
    words = json.loads(words_json) if words_json else None
    exclude = json.loads(exclude_words_json) if exclude_words_json else None
    if words is not None and not isinstance(words, list):
        raise typer.BadParameter("--words-json must be a JSON array")
    if exclude is not None and not isinstance(exclude, list):
        raise typer.BadParameter("--exclude-words-json must be a JSON array")

    payload = {
        "track_id": track,
        "speaker": speaker,
        "words": words,
        "exclude_words": exclude,
        "start_sec": start,
        "end_sec": end,
    }
    result: Mapping[str, Any]
    if dry_run:
        checked = document_sync.validate_payload("SuppressBleed", payload)
        ws = ProjectWorkspace.open(project)
        result = AnalysisService(ws).suppress_bleed(
            track_id=track,
            speaker=speaker,
            word_keys=checked["words"],
            exclude_word_keys=checked["exclude_words"],
            start_sec=start,
            end_sec=end,
            apply=False,
            progress=get_progress(),
        )
    else:
        result = document_sync.host_command_result(
            document_sync.submit_host_document_command(
                project, "SuppressBleed", payload, client_id="cli:host"
            )
        )
    typer.echo(json.dumps(result, indent=2))


def edit_overlap_duplicates_cmd(
    project: Path = typer.Option(..., "--project"),
    start: float | None = typer.Option(None, "--start"),
    end: float | None = typer.Option(None, "--end"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(
        json.dumps(
            AnalysisService(ws)
            .overlap_duplicates(
                start_sec=start,
                end_sec=end,
                progress=get_progress(),
            )
            .model_dump(),
            indent=2,
        )
    )


def register_audio_commands(edit_app: typer.Typer) -> None:
    """Register audio diagnostics, reconciliation, and bleed subcommands onto ``edit_app``."""
    edit_app.command("analyze-cleanup")(edit_analyze_cleanup_cmd)
    edit_app.command("audio-diagnostics")(edit_audio_diagnostics_cmd)
    edit_app.command("recommend-fades")(edit_recommend_fades_cmd)
    edit_app.command("low-audibility")(edit_low_audibility_cmd)
    edit_app.command("suppress-low-audibility")(edit_suppress_low_audibility_cmd)
    edit_app.command("gate-overreach")(edit_gate_overreach_cmd)
    edit_app.command("audibility-map")(edit_audibility_map_cmd)
    edit_app.command("flagged-words")(edit_flagged_words_cmd)
    edit_app.command("reconciliation-status")(edit_reconciliation_status_cmd)
    edit_app.command("reconcile-transcript")(edit_reconcile_transcript_cmd)
    edit_app.command("bleed-words")(edit_bleed_words_cmd)
    edit_app.command("suppress-bleed")(edit_suppress_bleed_cmd)
    edit_app.command("debleed")(edit_debleed_cmd)
    edit_app.command("set-debleed")(edit_set_debleed_cmd)
    edit_app.command("set-clip-auto-reduction")(edit_set_clip_auto_reduction_cmd)
    edit_app.command("overlap-duplicates")(edit_overlap_duplicates_cmd)
