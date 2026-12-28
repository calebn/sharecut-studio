"""Characterization tests for the split ``podcast edit`` CLI subcommand modules."""

from __future__ import annotations

from typer.testing import CliRunner

from podcast_mcp.cli import edit as cli_edit
from podcast_mcp.cli import edit_audio, edit_markers, edit_timeline
from podcast_mcp.cli.main import app


def test_edit_app_registers_all_split_subcommands() -> None:
    registered = {
        cmd.name or (cmd.callback.__name__ if cmd.callback else "")
        for cmd in cli_edit.edit_app.registered_commands
    }
    expected = {
        "inspect-clip-bleed",
        "restore-clip-bleed",
        "applied",
        "restore-edit",
        "search",
        "cut-range",
        "cut-text",
        "cut-utterance",
        "approve",
        "held",
        "apply-suggested",
        "reject",
        "list",
        "impact",
        "transcript",
        "preview-cut",
        "suggest-handoff-cut",
        "join-quality",
        "join-sweep",
        "join-label",
        "join-train",
        # markers
        "list-envelope",
        "duck",
        "add-chapter",
        "update-chapter",
        "remove-chapter",
        "list-chapters",
        # timeline
        "strip-silence",
        "ripple-delete",
        "move",
        "move-clips",
        "delete-clips",
        "propose-range-cut",
        "copy-segment",
        "paste-segment",
        "insert-gap",
        "fade-joins",
        "crossfade-joins",
        "set-clip-fade",
        "set-clip-join",
        "trim-clip",
        "roll-join",
        "list-clips",
        "list-applied",
        "render-status",
        "shorten-gaps",
        # audio
        "analyze-cleanup",
        "audio-diagnostics",
        "recommend-fades",
        "low-audibility",
        "suppress-low-audibility",
        "gate-overreach",
        "audibility-map",
        "flagged-words",
        "reconciliation-status",
        "reconcile-transcript",
        "bleed-words",
        "suppress-bleed",
        "debleed",
        "set-debleed",
        "set-clip-auto-reduction",
        "overlap-duplicates",
    }
    assert expected <= registered
    assert edit_timeline.register_timeline_commands is not None
    assert edit_audio.register_audio_commands is not None
    assert edit_markers.register_marker_commands is not None


def test_edit_help_lists_timeline_and_audio_subcommands() -> None:
    runner = CliRunner()
    result = runner.invoke(app, ["edit", "--help"])
    assert result.exit_code == 0
    for name in (
        "approve",
        "trim-clip",
        "crossfade-joins",
        "reconcile-transcript",
        "suppress-bleed",
    ):
        assert name in result.stdout
