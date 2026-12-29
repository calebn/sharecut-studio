from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, model_serializer


class _SegmentInsertResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, serialize_by_alias=True)


class ChapterMove(_SegmentInsertResult):
    title: str
    from_sec: float = Field(serialization_alias="from")
    to: float


class CommentMove(_SegmentInsertResult):
    id: str
    from_sec: float = Field(serialization_alias="from")
    to: float


class _SegmentInsertReport(_SegmentInsertResult):
    """The head every insert report starts with; ``model_dump()`` is what the CLI and MCP print."""

    dry_run: bool
    segment_id: str
    segment_version: int
    at: float
    duration_sec: float
    placement: Literal["ripple", "own_lane"] = "ripple"
    chapter_skipped: str | None = None

    @model_serializer(mode="wrap")
    def _omit_defaults(self, handler: SerializerFunctionWrapHandler) -> Any:
        """Leave out ``placement`` when it is ``ripple`` and a preview's ``timeline_revision``
        when it has none, so a default report is unchanged."""
        data = handler(self)
        if data.get("placement") == "ripple":
            del data["placement"]
        if "chapter_skipped" in data and data["chapter_skipped"] is None:
            del data["chapter_skipped"]
        if isinstance(self, SegmentInsertApplied) and data.get("chapter_added") is None:
            data.pop("chapter_added", None)
        if "timeline_revision" in data and data["timeline_revision"] is None:
            del data["timeline_revision"]
        return data


class SegmentInsertPreview(_SegmentInsertReport):
    """What an insert would do. Nothing was written. New clips are counted; their ids are left out."""

    dry_run: Literal[True] = True
    timeline_duration_before_sec: float
    timeline_duration_after_sec: float
    clips_moved: int
    clips_added: int
    clips_from_segment: int
    chapters_moved: list[ChapterMove]
    chapter_added: str | None
    comments_moved: list[CommentMove]
    pending_edits_moved: int
    tracks_added: list[str]
    tracks: dict[str, str]
    timeline_revision: str | None = None
    """The timeline this preview read; an insert given it as ``expected_revision`` is refused
    if the timeline changed since. Left out of a kit entry's preview, which reads a trial copy."""


class SegmentInsertApplied(_SegmentInsertReport):
    """What an insert did."""

    dry_run: Literal[False] = False
    operation: Literal["insert_segment"]
    chapter_added: str | None = None
    affected_tracks: list[str]
    clip_count: int
    timeline_duration_sec: float | None
    tracks: dict[str, str]
    history_head_id: str | None = Field(default=None, exclude=True)
    """The entry this insert left at the head, read under the document lock; not on any wire."""

    def journal(self) -> Mapping[str, Any]:
        """The ``InsertSegment`` result as the journal stores it: the change, then the segment."""
        head = set(_SegmentInsertReport.model_fields)
        change = self.model_dump(exclude=head | {"tracks"})
        segment = self.model_dump(include=head - {"dry_run"})
        return {**change, **segment, "tracks": self.tracks}
