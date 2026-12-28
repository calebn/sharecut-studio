"""Optional fields on a decision or an applied-edit record that stay out of the file when unset."""

from __future__ import annotations

from typing import Any

from pydantic import SerializerFunctionWrapHandler

OMITTED_WHEN_NONE = (
    "triage_rationale",
    "triage_source",
    "command_proposal",
    "queued_under",
    "applied_by",
)


def omit_unset(record: object, data: dict[str, Any]) -> None:
    del record
    for name in OMITTED_WHEN_NONE:
        if data.get(name, False) is None:
            data.pop(name, None)


def serialize_social_clip_author(
    clip: object, handler: SerializerFunctionWrapHandler
) -> dict[str, Any]:
    """Omit ``SocialClipCandidate.author`` when unset so pre-2.27 files keep their shape."""
    data: dict[str, Any] = handler(clip)
    if data.get("author", False) is None:
        data.pop("author", None)
    return data
