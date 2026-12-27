"""The episode as it was at another step of History, for reading its timeline only."""

from __future__ import annotations

import logging

from podcast_mcp.edits.comment_versions import seen_episode
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.history import HISTORY_ROOT_ID, baseline_entry_id
from podcast_mcp.models.timeline import TimelineSection
from podcast_mcp.project.history.manager import HistoryManager

log = logging.getLogger(__name__)


def episode_at(
    manager: HistoryManager, project: EpisodeProject, step: str
) -> EpisodeProject | None:
    """*project* with the clips it had at *step*: itself when they are the same, None when unknown."""
    history = project.history
    if step == history.head_id():
        return project
    entry = baseline_entry_id(history.entries) if step == HISTORY_ROOT_ID else step
    try:
        saved = manager.target(project, entry_id=entry, snapshot_id=None)
        timeline = TimelineSection.model_validate(saved.snapshot.timeline)
    except ValueError:  # gone from History, or its file can't be read
        log.info("the timeline of an earlier step can't be read", exc_info=True)
        return None
    return project if timeline.clips == project.clips else seen_episode(project, timeline)
