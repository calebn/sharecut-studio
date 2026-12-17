"""Room-tone bed document command payloads: cut one from a track, take it off, replace it, or keep the current one."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from podcast_mcp.services.document_sync.proposal_payloads import DocumentCommandEnvelope


class ExtractRoomToneBedPayload(BaseModel):
    track_id: str = Field(
        description="The track to cut a room-tone bed for from its own audio. A recorded or "
        "assigned bed, or unchanged audio, leaves it as it is and the reply says why."
    )


class ClearExtractedRoomToneBedPayload(BaseModel):
    track_id: str = Field(
        description="The track to take its extracted room-tone bed off. A recorded or "
        "assigned bed is never removed."
    )


class ReplaceRoomToneBedPayload(BaseModel):
    session_id: str = Field(description="The record session that holds the room-tone bed.")
    participant_id: str = Field(description="The participant who recorded that bed.")
    track_id: str | None = Field(
        default=None,
        description="The track that takes the bed. Omitted, it is the track the session's "
        "landing matched that participant to.",
    )


class KeepRoomToneBedPayload(BaseModel):
    session_id: str = Field(description="The record session that holds the room-tone bed.")
    participant_id: str = Field(description="The participant who recorded that bed.")


class ExtractRoomToneBedCommand(DocumentCommandEnvelope):
    type: Literal["ExtractRoomToneBed"] = "ExtractRoomToneBed"
    payload: ExtractRoomToneBedPayload


class ClearExtractedRoomToneBedCommand(DocumentCommandEnvelope):
    type: Literal["ClearExtractedRoomToneBed"] = "ClearExtractedRoomToneBed"
    payload: ClearExtractedRoomToneBedPayload


class ReplaceRoomToneBedCommand(DocumentCommandEnvelope):
    type: Literal["ReplaceRoomToneBed"] = "ReplaceRoomToneBed"
    payload: ReplaceRoomToneBedPayload


class KeepRoomToneBedCommand(DocumentCommandEnvelope):
    type: Literal["KeepRoomToneBed"] = "KeepRoomToneBed"
    payload: KeepRoomToneBedPayload
