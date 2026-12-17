"""Source-recording comment anchor models and serialization helpers (#3127)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, SerializerFunctionWrapHandler

if TYPE_CHECKING:
    from podcast_mcp.models.episode import TimelineComment


class CommentSourceAnchor(BaseModel):
    """Source-recording interval anchoring a review comment across timeline edits (#3127)."""

    track_id: str
    source_id: str | None = None
    source_start: float = Field(ge=0, allow_inf_nan=False)
    source_end: float | None = Field(default=None, ge=0, allow_inf_nan=False)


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
    return data
