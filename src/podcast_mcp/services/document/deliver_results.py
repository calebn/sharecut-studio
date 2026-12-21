"""Typed result models for ``podcast_mcp.services.document.deliver``."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from podcast_mcp.models.deliver_skip import DeliverSkipOutput

DeliverOutputId = Literal["episode", "chapters", "listen", "feed", "clips"]


class SetDeliverSkipResult(BaseModel):
    """Outcome of skipping or re-including an optional Deliver output."""

    output: DeliverSkipOutput
    skipped: bool
    deliver_skip: list[DeliverSkipOutput]
    history_head_id: str
    edit_head_id: str


class DeliverOutputRowView(BaseModel):
    """Derived Deliver status row for one output."""

    id: DeliverOutputId
    title: str
    need: Literal["required", "optional"]
    state: Literal["queued", "running", "done", "needs-you", "failed", "unavailable"]
    status: str
    skipped: bool = False
    holds_nothing: bool | None = None


class DeliverStatusView(BaseModel):
    """Server-derived Deliver state (rows, skips, empty flags, and Next)."""

    rows: list[DeliverOutputRowView]
    deliver_skip: list[DeliverSkipOutput]
    next: DeliverOutputId | None = None
