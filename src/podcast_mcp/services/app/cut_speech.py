"""Application-layer cut-speech confirmation extraction and CLI audio-check override helpers."""

from __future__ import annotations

import getpass
from collections.abc import Mapping
from contextlib import AbstractContextManager

from podcast_mcp.edits.audio_check_override import AudioCheckOverride, audio_check_override
from podcast_mcp.edits.cut_speech import CutSpeechConfirmation


def pending_cut_speech_message(result: object) -> str | None:
    """Extract the hold confirmation message from a ``CutSpeechConfirmation`` or wire mapping."""
    if isinstance(result, CutSpeechConfirmation):
        return str(result.model_dump(mode="json")["message"])
    if isinstance(result, Mapping):
        pending = result.get("needs_confirmation")
        if pending is None:
            return None
        return str(pending["message"])
    return None


def cli_actor_label() -> str:
    """Return the ``cli:<user>`` actor label, falling back cleanly when OS lookup fails."""
    try:
        return f"cli:{getpass.getuser()}"
    except (KeyError, OSError):
        return "cli:unknown"


def cli_audio_check_override(
    *, enabled: bool = True
) -> AbstractContextManager[AudioCheckOverride | None]:
    """Scope an owner audio-check override attributed to the local CLI user."""
    return audio_check_override(cli_actor_label(), "cli", enabled=enabled)


__all__ = [
    "cli_actor_label",
    "cli_audio_check_override",
    "pending_cut_speech_message",
]
