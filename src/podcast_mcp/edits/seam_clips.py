"""Saved social clips that a cut took or cut into go back when it is restored."""

from __future__ import annotations

from collections.abc import Sequence

from podcast_mcp.edits.seam_items import ItemLeft
from podcast_mcp.models import EpisodeProject


def clips_back_home(project: EpisodeProject, left: Sequence[ItemLeft], at: float) -> None:
    """Put them back where they were, now that their audio is back at ``at``."""
    if not left:
        return
    clips = list(project.social.clip_candidates)
    for row in sorted(left, key=lambda row: row.anchor.index):
        anchor, place = row.anchor, row.home(at)
        if anchor.social_clip is not None:
            if any(clip.id == anchor.id for clip in clips):
                continue  # somebody has it back already
            clips.insert(min(anchor.index, len(clips)), anchor.social_clip.model_copy(update=place))
            continue
        clips = [c.model_copy(update=place) if c.id == anchor.id else c for c in clips]
    # A cut's working copy shares this section with the project, so it is replaced whole.
    project.social = project.social.model_copy(update={"clip_candidates": clips})
