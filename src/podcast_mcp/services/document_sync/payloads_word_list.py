from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from podcast_mcp.services.document_sync.proposal_payloads import DocumentCommandEnvelope


class ApplyWordListPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dry_run: bool = Field(
        default=False,
        description="Plan only: nothing is written and no history entry is made. The reply "
        "carries plan_token; send it as expected_plan_token to apply exactly that plan.",
    )
    expected_plan_token: str | None = Field(default=None, min_length=1, max_length=128)


class ApplyWordListCommand(DocumentCommandEnvelope):
    type: Literal["ApplyWordList"] = "ApplyWordList"
    payload: ApplyWordListPayload
