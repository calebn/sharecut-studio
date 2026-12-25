"""Wire shape of one guest inbox item (``GET /api/record/sessions``)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from podcast_mcp.services.record import ItemReason, ItemState


class RecordInboxItemResponse(BaseModel):
    """One recording that is in temporary storage and not on the episode."""

    envelope_id: str
    state: ItemState
    reason: ItemReason
    #: None when not known.
    kind: Literal["take", "room_tone"] | None
    #: None for room tone and when not known.
    take_index: int | None
    session_id: str | None
    sent_at: str
    delete_by: str
    duration_ms: int
