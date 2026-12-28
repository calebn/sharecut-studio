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
