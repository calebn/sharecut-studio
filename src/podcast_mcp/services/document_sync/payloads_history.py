"""History document-command payload models."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from podcast_mcp.project.history.manager import SNAPSHOT_NAME_MAX
from podcast_mcp.services.document_sync.proposal_payloads import DocumentCommandEnvelope

_EXPECTED_HEAD_DESCRIPTION = (
    'The history head the client saw (history.head_id; "root" for a '
    "history with no entry yet). Required: the server refuses with 409 history_stale "
    "unless it is still the head, so a GUI or guest move never reverts an edit the "
    "client had not seen."
)


class _HistoryMovePayload(BaseModel):
    rerender: bool = False
    expected_head_id: str = Field(
        min_length=1, max_length=64, description=_EXPECTED_HEAD_DESCRIPTION
    )


class UndoHistoryPayload(_HistoryMovePayload):
    pass


class RedoHistoryPayload(_HistoryMovePayload):
    pass


class HistoryEntryTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entry_id: str = Field(
        min_length=1,
        max_length=64,
        description="History entry id to go back to: a step's after_id, a single entry's id "
        "(history_list groups), or the first entry for the episode's start.",
    )


class SavedSnapshotTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot_id: str = Field(
        min_length=1, max_length=64, description="Saved snapshot id (history_list snapshots)."
    )


class RestoreHistoryPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: HistoryEntryTarget | SavedSnapshotTarget = Field(
        description="The point to go back to: {entry_id} or {snapshot_id}. Going back adds "
        "one new step, so one Undo returns to the moment before."
    )
    expected_head_id: str = Field(
        min_length=1, max_length=64, description=_EXPECTED_HEAD_DESCRIPTION
    )


class _SnapshotName(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        min_length=1,
        max_length=SNAPSHOT_NAME_MAX,
        description="Snapshot name, unique among the project's snapshots ignoring case.",
    )

    @field_validator("name", mode="before")
    @classmethod
    def _collapse_spaces(cls, value: object) -> object:
        return " ".join(value.split()) if isinstance(value, str) else value


class SaveSnapshotPayload(_SnapshotName):
    entry_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="Save the state at this history entry instead of the current state.",
    )


class _SnapshotId(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot_id: str = Field(min_length=1, max_length=64)


class RenameSnapshotPayload(_SnapshotId, _SnapshotName):
    pass


class DeleteSnapshotPayload(_SnapshotId):
    pass


class UndeleteSnapshotPayload(_SnapshotId):
    pass


class UndoHistoryCommand(DocumentCommandEnvelope):
    type: Literal["UndoHistory"] = "UndoHistory"
    payload: UndoHistoryPayload


class RedoHistoryCommand(DocumentCommandEnvelope):
    type: Literal["RedoHistory"] = "RedoHistory"
    payload: RedoHistoryPayload


class RestoreHistoryCommand(DocumentCommandEnvelope):
    type: Literal["RestoreHistory"] = "RestoreHistory"
    payload: RestoreHistoryPayload


class SaveSnapshotCommand(DocumentCommandEnvelope):
    type: Literal["SaveSnapshot"] = "SaveSnapshot"
    payload: SaveSnapshotPayload


class RenameSnapshotCommand(DocumentCommandEnvelope):
    type: Literal["RenameSnapshot"] = "RenameSnapshot"
    payload: RenameSnapshotPayload


class DeleteSnapshotCommand(DocumentCommandEnvelope):
    type: Literal["DeleteSnapshot"] = "DeleteSnapshot"
    payload: DeleteSnapshotPayload


class UndeleteSnapshotCommand(DocumentCommandEnvelope):
    type: Literal["UndeleteSnapshot"] = "UndeleteSnapshot"
    payload: UndeleteSnapshotPayload


HistoryCommandBody = (
    UndoHistoryCommand
    | RedoHistoryCommand
    | RestoreHistoryCommand
    | SaveSnapshotCommand
    | RenameSnapshotCommand
    | DeleteSnapshotCommand
    | UndeleteSnapshotCommand
)
