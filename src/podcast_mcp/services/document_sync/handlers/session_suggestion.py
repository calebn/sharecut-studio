"""Document-plane handlers for staged record sessions (insert and replace suggestions)."""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any

from podcast_mcp.edits.audio_check_override import active_override, mcp_host_override
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    AcceptResult,
    SelectTakeWire,
    SessionSuggestionService,
    SessionSuggestionWire,
)


def accept_session_suggestion(ws: ProjectWorkspace, p: dict[str, Any]) -> AcceptResult:
    """Place the session; a replace that would cut other speech returns ``needs_confirmation``."""
    take = p.get("take_index")
    override_checks = bool(p.get("override_audio_checks", False))
    current = active_override()
    override = (
        mcp_host_override(enabled=override_checks)
        if current is not None and current.surface == "agent" and p.get("_author") is None
        else nullcontext()
    )
    with override:
        return SessionSuggestionService(ws).accept(
            str(p["suggestion_id"]),
            take_index=None if take is None else int(take),
            override_audio_checks=override_checks,
        )


def skip_session_suggestion(ws: ProjectWorkspace, p: dict[str, Any]) -> SessionSuggestionWire:
    return SessionSuggestionService(ws).skip(str(p["suggestion_id"]))


def select_session_take(ws: ProjectWorkspace, p: dict[str, Any]) -> SelectTakeWire:
    return SessionSuggestionService(ws).select_take(str(p["suggestion_id"]), int(p["take_index"]))
