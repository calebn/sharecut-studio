"""Clip bleed and automatic audio reduction document-command payloads."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, StrictBool

from podcast_mcp.edits.bleed_restore_targets import BleedRestoreTarget
from podcast_mcp.edits.clip_auto_reduction import ClipAutoReductionBaseline
from podcast_mcp.services.document_sync.proposal_payloads import DocumentCommandEnvelope


class ReconcileTranscriptPayload(BaseModel):
    track_id: str | None = None
    speaker: str | None = None
    start_sec: float | None = Field(default=None, allow_inf_nan=False)
    end_sec: float | None = Field(default=None, allow_inf_nan=False)
    dry_run: Literal[False] | None = Field(
        default=None,
        description=(
            "Omitted, the project's transcript mode decides what is applied. A preview is not "
            "a command: it never journals."
        ),
    )


class RestoreClipBleedPayload(BaseModel):
    model_config = {"extra": "forbid"}

    target: BleedRestoreTarget


class SetClipAutoReductionPayload(BaseModel):
    clip_id: str
    auto_reduction: StrictBool
    expected: ClipAutoReductionBaseline = Field(
        description="The saved auto_reduction flag captured when the edit began. A changed value "
        "returns clip_auto_reduction_changed without changing the clip, history, or the journal. "
        "Read the clip's current state with podcast edit list-clips; a clip row without "
        "auto_reduction is at true."
    )


class RestoreClipBleedCommand(DocumentCommandEnvelope):
    type: Literal["RestoreClipBleed"] = "RestoreClipBleed"
    payload: RestoreClipBleedPayload


class SetClipAutoReductionCommand(DocumentCommandEnvelope):
    type: Literal["SetClipAutoReduction"] = "SetClipAutoReduction"
    payload: SetClipAutoReductionPayload


class ReconcileTranscriptCommand(DocumentCommandEnvelope):
    type: Literal["ReconcileTranscript"] = "ReconcileTranscript"
    payload: ReconcileTranscriptPayload
