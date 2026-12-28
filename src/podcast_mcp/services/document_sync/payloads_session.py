"""Project rename and record session document-command payloads."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from podcast_mcp.services.document_sync.proposal_payloads import DocumentCommandEnvelope


class RenameProjectPayload(BaseModel):
    name: str


class SetRecordSessionNamePayload(BaseModel):
    session_id: str
    name: str


class AcceptSessionSuggestionPayload(BaseModel):
    suggestion_id: str
    take_index: int | None = None
    override_audio_checks: bool = False


class SkipSessionSuggestionPayload(BaseModel):
    suggestion_id: str


class SelectSessionTakePayload(BaseModel):
    suggestion_id: str
    take_index: int


class RenameProjectCommand(DocumentCommandEnvelope):
    type: Literal["RenameProject"] = "RenameProject"
    payload: RenameProjectPayload


class SetRecordSessionNameCommand(DocumentCommandEnvelope):
    type: Literal["SetRecordSessionName"] = "SetRecordSessionName"
    payload: SetRecordSessionNamePayload


class AcceptSessionSuggestionCommand(DocumentCommandEnvelope):
    type: Literal["AcceptSessionSuggestion"] = "AcceptSessionSuggestion"
    payload: AcceptSessionSuggestionPayload


class SkipSessionSuggestionCommand(DocumentCommandEnvelope):
    type: Literal["SkipSessionSuggestion"] = "SkipSessionSuggestion"
    payload: SkipSessionSuggestionPayload


class SelectSessionTakeCommand(DocumentCommandEnvelope):
    type: Literal["SelectSessionTake"] = "SelectSessionTake"
    payload: SelectSessionTakePayload
