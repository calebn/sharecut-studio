"""Social clip candidate model with optional creator authorship."""

from __future__ import annotations

from pydantic import BaseModel, Field, model_serializer

from podcast_mcp.models.omitted_fields import serialize_social_clip_author

SUGGESTED_TITLE_MAX = 72
"""How much of its words a suggested clip gets as its title."""


class SocialClipCandidate(BaseModel):
    """Proposed or manually created social clip candidate on the timeline clock."""

    id: str
    track_id: str
    start: float
    end: float
    score: float = 0.0
    reasons: list[str] = Field(default_factory=list)
    title_suggestion: str | None = None
    caption_suggestion: str | None = None
    transcript_excerpt: str | None = None
    speaker: str | None = None
    review_required: bool = True
    approved: bool = False
    exported_path: str | None = None
    author: str | None = None
    _omit_unset_author = model_serializer(mode="wrap")(
        lambda self, handler: serialize_social_clip_author(self, handler)
    )
