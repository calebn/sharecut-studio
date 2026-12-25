"""Approved held writes under ``export/``: the file lands, then the item settles."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, TypeVar

from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.history.session import run_pending_epilogue
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.errors import DocumentConflictError

Result = TypeVar("Result")


def write_then_settle(ws: ProjectWorkspace, write: Callable[[EpisodeProject], Result]) -> Result:
    """``write`` must save only through ``ws.save``: ``ws.mutate`` would settle the item first.

    A write that raises leaves the item pending, to be approved again.
    """
    with ws.transaction() as project:
        result = write(project)
        unsettled = project.editorial.model_copy(deep=True)
        try:
            run_pending_epilogue(project)
            ws.save()
        except BaseException:
            # An approval of several items keeps this project in memory and saves it for the next.
            project.editorial = unsettled
            raise
    return result


def write_feed_file(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    from podcast_mcp.feed.inputs import linked_show_id
    from podcast_mcp.feed.writer import FeedWrite, write_feed
    from podcast_mcp.services.document import FeedService

    shows = FeedService(ws).shows

    def write(project: EpisodeProject) -> FeedWrite:
        if linked_show_id(project, shows.shows()) not in (None, p["show_id"]):
            raise DocumentConflictError(
                "The episode now belongs to another show than the one this was asked for. "
                "Reject it and ask again, or do it yourself.",
                code="feed_show_changed",
            )
        return write_feed(project, shows, persist=ws.save)

    result = write_then_settle(ws, write)
    return {"written": [path.name for path in result.written]}
