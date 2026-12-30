"""Host-only project setting payloads: whether the host's assistants wait for review."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from podcast_mcp.models.agent_policy import AgentReview
from podcast_mcp.services.document_sync.proposal_payloads import DocumentCommandEnvelope


class SetAgentReviewPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: AgentReview = Field(
        description="required: the host's assistants wait for the host to approve their edits "
        "(the default). off: the host lets assistants apply edits directly."
    )


class SetAgentReviewCommand(DocumentCommandEnvelope):
    type: Literal["SetAgentReview"] = "SetAgentReview"
    payload: SetAgentReviewPayload


class SetRoomToneExtractPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = Field(
        description="true: pipeline runs cut a room-tone bed from each dialogue track. "
        "false: they skip it. null: clear the saved choice, so the default applies."
    )


class SetRoomToneExtractCommand(DocumentCommandEnvelope):
    type: Literal["SetRoomToneExtract"] = "SetRoomToneExtract"
    payload: SetRoomToneExtractPayload
