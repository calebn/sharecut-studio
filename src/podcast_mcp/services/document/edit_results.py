from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, SerializerFunctionWrapHandler, model_serializer

from podcast_mcp.edits.suggested_actions import SuggestedActionsResult


class SuggestedActionsApplied(BaseModel):
    """What one Apply suggested actions did; ``model_dump()`` is what the CLI and MCP print."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    operation: Literal["apply_suggested_actions"] = "apply_suggested_actions"
    applied: dict[str, int]
    applied_count: int
    cut_over_speaker: int
    held: list[str]
    held_unsure: list[str]
    lowered_to_leave: int
    summary: str
    dropped_chapter_titles: list[str] | None = None

    @model_serializer(mode="wrap")
    def _omit_empty_dropped_chapters(self, handler: SerializerFunctionWrapHandler) -> Any:
        data: dict[str, Any] = handler(self)
        if not data.get("dropped_chapter_titles"):
            data.pop("dropped_chapter_titles", None)
        return data

    @classmethod
    def from_result(cls, result: SuggestedActionsResult) -> SuggestedActionsApplied:
        return cls(**result.to_payload())
