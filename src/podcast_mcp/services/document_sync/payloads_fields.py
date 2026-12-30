"""Field types shared by more than one command payload module."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from podcast_mcp.models.editorial import EditMode

EditModeField = Annotated[
    EditMode,
    Field(
        description=(
            "ripple: close or open the time on every dialogue track, so speakers stay "
            "in sync. gap: leave silence (or paste over) and move nothing else."
        )
    ),
]

EXPECTED_TEXT_DESCRIPTION = (
    "Optional stale-index guard: the text (words joined by spaces) the "
    "client saw at these indices. When it no longer matches (whitespace-collapsed, "
    "case-sensitive) or those indices no longer exist, the command is rejected with a 409 "
    "conflict and nothing changes. Omit to skip the check."
)
