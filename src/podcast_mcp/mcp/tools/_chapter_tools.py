from __future__ import annotations

from typing import Any

from podcast_mcp.edits.chapter_rules import chapter_update_payload
from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.app import ProjectWorkspace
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
    Refuses a blank title (chapter_title_required) and a time in a printed second another
    chapter starts in (chapter_time_taken).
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


def update_chapter_tool(
    project_path: str,
    title: str,
    at_time: float | None = None,
    new_title: str | None = None,
    new_time: float | None = None,
) -> str:
    """Rename or retime one chapter (timeline seconds). Finds it by title, and by at_time when
    titles repeat. Refuses chapter_title_required (blank new title), chapter_time_taken (another
    chapter starts in that printed second; moving inside its own second is allowed),
    chapter_not_found, chapter_ambiguous. One history step; undo with history_undo."""
    chapters = ProjectWorkspace.open(project_path).project.chapters
    payload = chapter_update_payload(chapters, title, at_time, new_title, new_time)
    return to_json(submit_host_command_result(project_path, "UpdateChapter", payload))
