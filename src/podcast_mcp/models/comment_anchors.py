"""Source-recording comment anchor models and serialization helpers (#3127)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, model_validator

if TYPE_CHECKING:
    from podcast_mcp.models.editorial import TimelineComment


class CommentSourceAnchor(BaseModel):
    """Source-recording interval anchoring a review comment across timeline edits (#3127)."""

    track_id: str
    source_id: str | None = None
    source_start: float = Field(ge=0, allow_inf_nan=False)
    source_end: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class CommentTimeMention(BaseModel):
    """Source-anchored live timestamp mention inside a comment or reply body (#3127)."""

    model_config = ConfigDict(extra="forbid")

    char_start: int = Field(ge=0)
    char_end: int = Field(gt=0)
    original_text: str = Field(min_length=1)
    reply_id: str | None = None
    timeline_sec: float = Field(ge=0.0, allow_inf_nan=False)
    audio_removed: bool = False
    source_anchors: list[CommentSourceAnchor] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_char_span(self) -> Self:
        if self.char_end <= self.char_start:
            raise ValueError("char_end must be > char_start")
        return self


def omit_anchors(
    comment: TimelineComment, handler: SerializerFunctionWrapHandler
) -> dict[str, Any]:
    """Omit default empty source-anchor metadata so legacy snapshots round-trip cleanly."""
    data: dict[str, Any] = handler(comment)
    if not comment.source_anchors:
        data.pop("source_anchors", None)
    if comment.anchored_revision is None:
        data.pop("anchored_revision", None)
    if not comment.audio_removed:
        data.pop("audio_removed", None)
    if not comment.time_mentions:
        data.pop("time_mentions", None)
    return data


class _HasTimeMentions(Protocol):
    time_mentions: list[CommentTimeMention]


def omit_reply_time_mentions(
    result: _HasTimeMentions, handler: SerializerFunctionWrapHandler
) -> dict[str, Any]:
    """Omit empty ``time_mentions`` from reply results while keeping the full schema."""
    data: dict[str, Any] = handler(result)
    if not result.time_mentions:
        data.pop("time_mentions", None)
    return data
