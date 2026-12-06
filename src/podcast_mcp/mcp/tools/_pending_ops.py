"""Pending-proposal MCP tool helpers extracted to keep timeline.py within its line cap."""

from __future__ import annotations

from typing import Any

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.document_sync import submit_host_command_result


def add_chapter_tool(
    project_path: str,
    at_time: float,
    title: str,
    end: float | None = None,
    url: str | None = None,
    review_required: bool = True,
) -> str:
    """Propose (default) or add a chapter marker at a timeline time.

    When ``review_required`` is true (default), submits ``ProposeChapter`` to queue a
    reviewable pending proposal without mutating ``project.chapters``; approve it via
    ``approve_edits_tool`` or Studio Review. Pass ``review_required=False`` to apply
    ``AddChapter`` directly (``end`` and ``url`` are proposal-only fields).
    """
    if review_required:
        payload: dict[str, Any] = {"time": at_time, "title": title}
        if end is not None:
            payload["end"] = end
        if url is not None:
            payload["url"] = url
        return to_json(submit_host_command_result(project_path, "ProposeChapter", payload))
    return to_json(
        submit_host_command_result(project_path, "AddChapter", {"time": at_time, "title": title})
    )
