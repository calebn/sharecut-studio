"""Approved held writes under ``export/``: the file lands, then the item settles."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypeVar

from podcast_mcp.export.names import ExportFilesExistError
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


@contextmanager
def _asked_names_only() -> Iterator[None]:
    """Say a refused replacement the way the card does."""
    from podcast_mcp.export.held_exports import NAMES_CHANGED

    try:
        yield
    except ExportFilesExistError as exc:
        raise DocumentConflictError(NAMES_CHANGED, code="export_names_changed") from exc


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


def export_transcript_files(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    from podcast_mcp.services.document import TranscriptService

    with _asked_names_only():
        result = write_then_settle(
            ws, lambda _: TranscriptService(ws).export(p["formats"], replaceable=p["files"])
        )
    return {"written": [file.name for file in result.files]}


def export_clip_files(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    from podcast_mcp.clips import export_social_clips
    from podcast_mcp.export.held_exports import CLIP_GONE, missing_clips
    from podcast_mcp.services.document import GroundedCopyService
    from podcast_mcp.services.document_sync.held_runs import owns_a_run
    from podcast_mcp.services.pipeline import master_under_lock, run_defaults_for

    def write(project: EpisodeProject) -> list[dict[str, str]]:
        if missing_clips(project, p["ids"]):
            raise DocumentConflictError(CLIP_GONE, code="social_clip_not_found")
        if owns_a_run():
            return []
        mastered = master_under_lock(project, dict(run_defaults_for(ws.path)))
        return export_social_clips(
            project,
            ws.effective_config(),
            mastered,
            ids=p["ids"],
            replaceable=p["files"],
            accepted_copy=GroundedCopyService(ws).accepted_clip_copy(),
        )

    with _asked_names_only():
        written = write_then_settle(ws, write)
    return {"written": [Path(row[kind]).name for row in written for kind in ("wav", "json")]}
