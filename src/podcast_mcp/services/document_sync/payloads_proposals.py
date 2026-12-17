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


class ProposeCommandCommand(DocumentCommandEnvelope):
    type: Literal["ProposeCommand"] = "ProposeCommand"
    payload: ProposeCommandPayload
