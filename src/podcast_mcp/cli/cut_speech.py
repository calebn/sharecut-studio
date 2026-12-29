"""CLI helpers for cut-speech confirmation prompts and ``--override-audio-checks``."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any, TypeVar

import typer

from podcast_mcp.services.app import (
    cli_actor_label,
    cli_audio_check_override,
    pending_cut_speech_message,
)

T = TypeVar("T")


def require_cut_applied(run: Callable[[], T], *, what: str = "this cut") -> T:
    """Run ``run``; a held result prints its message and exits, naming ``what`` it would apply."""
    result = run()
    message = pending_cut_speech_message(result)
    if message is None:
        return result
    typer.echo(message, err=True)
    typer.echo(
        f"Nothing changed. To apply {what} as is, repeat the command with --override-audio-checks.",
        err=True,
    )
    raise typer.Exit(1)


def override_audio_checks_option() -> Any:
    return typer.Option(
        False,
        "--override-audio-checks",
        help=(
            "Apply even if the automatic audio-quality and cut-position checks would hold "
            "this edit (a mid-word or harsh cut you want anyway). Recorded in the edit log."
        ),
    )


def cli_actor() -> str:
    return cli_actor_label()


def cli_override(enabled: bool) -> AbstractContextManager[Any]:
    return cli_audio_check_override(enabled=enabled)
