"""Atomic media batch import document command payloads."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from podcast_mcp.models import TrackRole
from podcast_mcp.services.document_sync.proposal_payloads import DocumentCommandEnvelope
from podcast_mcp.services.media import parse_stage_id, validate_batch_id


class ImportMediaBatchItem(BaseModel):
    """One validated staged file to attach or add as a track inside ``ImportMediaBatch``."""

    model_config = ConfigDict(extra="forbid")

    stage_id: str
    track_id: str | None = None
    replace_existing: bool = False
    label: str | None = None
    role: TrackRole = TrackRole.DIALOGUE
    speaker: str | None = None

    @field_validator("stage_id")
    @classmethod
    def _valid_stage_id(cls, value: str) -> str:
        parse_stage_id(value)
        return value


class ImportMediaBatchPayload(BaseModel):
    """Commit one staged media batch into the episode project in a single atomic history step."""

    model_config = ConfigDict(extra="forbid")

    batch_id: str
    items: list[ImportMediaBatchItem] = Field(min_length=1)

    @field_validator("batch_id")
    @classmethod
    def _valid_batch_id(cls, value: str) -> str:
        return validate_batch_id(value)

    @model_validator(mode="after")
    def _check_items(self) -> ImportMediaBatchPayload:
        seen_replace: set[str] = set()
        for item in self.items:
            parse_stage_id(item.stage_id, expected_batch_id=self.batch_id)
            if item.replace_existing:
                if not (item.track_id and item.track_id.strip()):
                    raise ValueError("replace_existing item requires track_id")
                tid = item.track_id.strip()
                if tid in seen_replace:
                    raise ValueError(f"duplicate replace_existing track_id: {tid}")
                seen_replace.add(tid)
        return self


class ImportMediaBatchCommand(DocumentCommandEnvelope):
    type: Literal["ImportMediaBatch"]
    payload: ImportMediaBatchPayload
