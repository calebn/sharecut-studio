"""Deliver and podcast-listing document-command payloads."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from podcast_mcp.models.deliver_skip import DeliverSkipOutput
from podcast_mcp.models.feed import FieldValue, PinAuthor
from podcast_mcp.services.document_sync.proposal_payloads import DocumentCommandEnvelope


class SetFeedFieldPayload(BaseModel):
    """Pin one podcast-listing value for this episode; ``key`` is a ``feed fields`` key."""

    key: str = Field(min_length=1, max_length=200)
    value: FieldValue
    by: PinAuthor = "person"


class ClearFeedFieldPayload(BaseModel):
    """Drop an episode's pin so the listing value goes back to automatic."""

    key: str = Field(min_length=1, max_length=200)


class SetFeedShowPayload(BaseModel):
    """Link to an existing, resolved show id, or unlink with null."""

    show_id: str | None = Field(max_length=64)


class SetDeliverSkipPayload(BaseModel):
    """Skip or re-include one optional Deliver output for this episode."""

    output: DeliverSkipOutput
    skip: bool


class SetFeedFieldCommand(DocumentCommandEnvelope):
    type: Literal["SetFeedField"] = "SetFeedField"
    payload: SetFeedFieldPayload


class ClearFeedFieldCommand(DocumentCommandEnvelope):
    type: Literal["ClearFeedField"] = "ClearFeedField"
    payload: ClearFeedFieldPayload


class SetFeedShowCommand(DocumentCommandEnvelope):
    type: Literal["SetFeedShow"] = "SetFeedShow"
    payload: SetFeedShowPayload


class SetDeliverSkipCommand(DocumentCommandEnvelope):
    type: Literal["SetDeliverSkip"] = "SetDeliverSkip"
    payload: SetDeliverSkipPayload
