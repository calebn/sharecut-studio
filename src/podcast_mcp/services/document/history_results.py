from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, model_serializer


class _HistoryResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class HistoryStatusResult(_HistoryResult):
    cursor: int
    total: int
    can_undo: bool
    can_redo: bool
    current_label: str | None
    head_id: str


class InvalidatedRunNotice(_HistoryResult):
    kind: Literal["pipeline", "render_preview", "export"]
    job_id: str | None = None
    from_step: str | None = None
    only_step: str | None = None
    skip_steps: list[str] = Field(default_factory=list)
    unattended: bool = True
    can_rerun: bool = True
    message: str


class _GuestStepMarked(HistoryStatusResult):
    guest_step: bool = False
    invalidated_run: InvalidatedRunNotice | None = None

    @model_serializer(mode="wrap")
    def _omit_false_guest_step(self, handler: SerializerFunctionWrapHandler) -> Any:
        out = handler(self)
        if not self.guest_step:
            out.pop("guest_step", None)
        if self.invalidated_run is None:
            out.pop("invalidated_run", None)
        return out


class HistoryMoveResult(_GuestStepMarked):
    pass


class HistoryMoveRerenderedResult(_GuestStepMarked):
    preview: dict[str, Any]


class _HistoryStepWriter(_HistoryResult):
    #: The assistant that made the step, on the host's computer or through a link.
    agent: str | None
    #: Who made it through a share link: the name they gave, or "a guest".
    guest: str | None


class HistoryEntryResult(_HistoryStepWriter):
    index: int
    id: str
    label: str
    created_at: str
    operation: str | None
    params: dict[str, Any] | None
    current: bool


class SnapshotHistoryGroup(_HistoryStepWriter):
    kind: Literal["snapshot"] = "snapshot"
    index: int
    id: str
    label: str
    operation: str | None
    params: dict[str, Any] | None
    created_at: str
    title: str


class MutationHistoryGroup(_HistoryStepWriter):
    kind: Literal["mutation"] = "mutation"
    before_index: int
    after_index: int
    before_id: str
    after_id: str
    label: str
    operation: str | None
    params: dict[str, Any] | None
    created_at: str
    title: str


HistoryGroup = Annotated[
    SnapshotHistoryGroup | MutationHistoryGroup,
    Field(discriminator="kind"),
]


class SavedSnapshotResult(_HistoryResult):
    id: str
    name: str
    created_at: str
    author: str | None
    entry_id: str


class HistoryListResult(_HistoryResult):
    cursor: int
    head_id: str
    can_undo: bool
    can_redo: bool
    entries: list[HistoryEntryResult]
    groups: list[HistoryGroup]
    snapshots: list[SavedSnapshotResult]


class HistoryRestoreResult(HistoryStatusResult):
    to_label: str
    cleared_undone: int


class HistoryPreviewResult(_HistoryResult):
    entry_id: str | None
    snapshot_id: str | None
    label: str
    operation: str | None
    params: dict[str, Any]
    created_at: str
    summary: list[str]
    cleared_undone: int
    comments_removed: int
    recordings_removed: int
    #: Camera files that stay where they were synced since then.
    camera_places_kept: int
    already_here: bool
    #: Why nothing would change, in words.
    already_here_reason: str | None


class EmptyHistoryDiffResult(_HistoryResult):
    diff: Annotated[dict[str, Any], Field(max_length=0)]
    summary: Annotated[list[str], Field(max_length=0)]
    from_index: None
    to_index: None


class PopulatedHistoryDiffResult(_HistoryResult):
    from_index: int
    to_index: int
    from_label: str
    to_label: str
    operation: str | None
    params: dict[str, Any] | None
    diff: dict[str, Any]
    summary: list[str]


HistoryDiffResult = EmptyHistoryDiffResult | PopulatedHistoryDiffResult
