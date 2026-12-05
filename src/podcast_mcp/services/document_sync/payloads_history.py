"""History document-command payload models."""

from __future__ import annotations

from pydantic import BaseModel, Field, StrictInt


class _HistoryMovePayload(BaseModel):
    rerender: bool = False
    expected_head_id: str = Field(
        min_length=1,
        max_length=64,
        description='The history head the client saw (history.head_id; "root" for a '
        "history with no entry yet). Required: the server refuses with 409 history_stale "
        "unless it is still the head, so a GUI or guest move never reverts an edit the "
        "client had not seen.",
    )


class UndoHistoryPayload(_HistoryMovePayload):
    pass


class RedoHistoryPayload(_HistoryMovePayload):
    pass


class GotoHistoryPayload(BaseModel):
    index: StrictInt = Field(
        ge=0,
        description="0-based history snapshot index to jump to (from history_list or podcast history list).",
    )
    rerender: bool = False


class RecordHistoryPayload(BaseModel):
    label: str = Field(
        default="manual",
        min_length=1,
        max_length=200,
        description="Label for the recorded history checkpoint.",
    )
