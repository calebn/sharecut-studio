from __future__ import annotations

from pathlib import Path

from podcast_mcp.edits.chapter_rules import chapter_update_payload
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.chapter_results import ChapterUpdate


def chapter_update_for(
    project: str | Path,
    title: str,
    at_time: float | None,
    new_title: str | None,
    new_time: float | None,
) -> ChapterUpdate:
    chapters = ProjectWorkspace.open(project).project.chapters
    return ChapterUpdate(**chapter_update_payload(chapters, title, at_time, new_title, new_time))
