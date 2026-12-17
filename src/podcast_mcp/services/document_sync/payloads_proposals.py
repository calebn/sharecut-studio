from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from podcast_mcp.services.document_sync.proposal_payloads import DocumentCommandEnvelope


class ProposeCommandPayload(BaseModel):
    command_type: str = Field(description="The held command's type.")
    proposed_command_id: str = Field(
        min_length=1, description="The command id the held command was sent with."
    )
    payload: dict[str, Any] = Field(
        default_factory=dict, description="The held command's own payload, checked at hold time."
    )
    summary: str = Field(description="What the host reads in the Review Queue.")
    span: tuple[float, float] | None = Field(
        default=None, description="Timeline seconds the held command covers, when it has a span."
    )
    track_ids: list[str] = Field(default_factory=list)
    overrides_audio_checks: bool = False


class ProposeCommandCommand(DocumentCommandEnvelope):
    type: Literal["ProposeCommand"] = "ProposeCommand"
    payload: ProposeCommandPayload
