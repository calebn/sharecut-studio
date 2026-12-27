"""The episode as it was at another step of History, for reading its timeline and words only."""

from __future__ import annotations

import logging
from functools import cached_property
from typing import Any

from podcast_mcp.edits.comment_versions import seen_episode
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.history import HISTORY_ROOT_ID, ProjectStateSnapshot, baseline_entry_id
from podcast_mcp.models.timeline import TimelineSection
from podcast_mcp.models.transcript import TranscriptsSection
from podcast_mcp.project.history.manager import HistoryManager
from podcast_mcp.project.object_store import MemoryObjects
from podcast_mcp.project.transcript_objects import hydrate_section, pack_section

log = logging.getLogger(__name__)


class Past:
    """What *project* was at the earlier steps of its History. It reads the same words once."""

    def __init__(self, manager: HistoryManager, project: EpisodeProject) -> None:
        self.project = project
        self._manager = manager
        self._words: list[tuple[dict[str, Any], TranscriptsSection]] = []

    def episode(self, step: str, *, words: bool = False) -> EpisodeProject | None:
        """*project* with the clips it had at *step*, and the *words* it had if they are asked for.

        It is *project* itself when they are the same, and None when they are unknown.
        """
        project, history = self.project, self.project.history
        if step == history.head_id():
            return project
        entry = baseline_entry_id(history.entries) if step == HISTORY_ROOT_ID else step
        try:
            saved = self._manager.target(project, entry_id=entry, snapshot_id=None).snapshot
            timeline = TimelineSection.model_validate(saved.timeline)
            said = self._said(saved) if words else project.transcript_data
        except ValueError:  # gone from History, or its file can't be read
            log.info("an earlier step can't be read", exc_info=True)
            return None
        then = project if timeline.clips == project.clips else seen_episode(project, timeline)
        if said is project.transcript_data:
            return then
        return then.model_copy(update={"transcript_data": said})

    @cached_property
    def _stored_now(self) -> dict[str, Any]:
        return pack_section(self.project.transcript_data).stored

    def _said(self, saved: ProjectStateSnapshot) -> TranscriptsSection:
        """The transcripts of *saved*: those of the project when they hold the same words."""
        if saved.transcripts == self._stored_now:
            return self.project.transcript_data
        for stored, section in self._words:
            if stored == saved.transcripts:
                return section
        section = hydrate_section(saved.transcripts, saved.object_reader() or MemoryObjects())
        self._words.append((saved.transcripts, section))
        return section
