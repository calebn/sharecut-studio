"""Commands that edit the show where a phrase is said."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field

from podcast_mcp.services.document_sync.proposal_payloads import (
    OVERRIDE_DESCRIPTION,
    DocumentCommandEnvelope,
)

PhraseAt = Annotated[
    float | None,
    Field(
        ge=0,
        allow_inf_nan=False,
        description=(
            "The second of the show where the phrase that is meant starts; the nearest place "
            "is taken. Left out, it is the first place where the phrase is said."
        ),
    ),
]


class MoveByTextPayload(BaseModel):
    source_query: str
    destination_query: str
    position: Literal["before", "after"] = "after"
    source_at: PhraseAt = None
    destination_at: PhraseAt = None


class RippleDeleteTextPayload(BaseModel):
    query: str
    at: PhraseAt = None
    use_inaudible_opt: bool | None = None
    override_audio_checks: bool = Field(default=False, description=OVERRIDE_DESCRIPTION)


class MoveByTextCommand(DocumentCommandEnvelope):
    type: Literal["MoveByText"] = "MoveByText"
    payload: MoveByTextPayload


class RippleDeleteTextCommand(DocumentCommandEnvelope):
    type: Literal["RippleDeleteText"] = "RippleDeleteText"
    payload: RippleDeleteTextPayload
