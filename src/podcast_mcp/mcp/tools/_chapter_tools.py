from __future__ import annotations

from typing import Any

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.document import chapter_update_for
from podcast_mcp.services.document_sync import submit_host_command_result


def add_chapter_tool(
    project_path: str,
    at_time: float,
    title: str,
    end: float | None = None,
    image_url: str | None = None,
) -> str:
    """Propose a chapter marker at a timeline time; the host approves it unless the host let
    assistants apply directly (check ``status``).

    Submits ``ProposeChapter`` to queue a reviewable pending proposal without mutating
    ``project.chapters``; it waits in Studio's Review Queue unless the host let assistants apply
    directly. ``image_url`` is the address of a picture to show during the chapter, never a link:
    put links in the show notes.
    Refuses a blank title (chapter_title_required) and a time in a printed second another
    chapter starts in (chapter_time_taken).
    """
    payload: dict[str, Any] = {"time": at_time, "title": title}
    if end is not None:
        payload["end"] = end
    if image_url is not None:
        payload["url"] = image_url
    return to_json(submit_host_command_result(project_path, "ProposeChapter", payload))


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
    chapter_not_found, chapter_ambiguous. One history step; the host undoes it."""
    payload = chapter_update_for(project_path, title, at_time, new_title, new_time)
    return to_json(submit_host_command_result(project_path, "UpdateChapter", payload.model_dump()))
