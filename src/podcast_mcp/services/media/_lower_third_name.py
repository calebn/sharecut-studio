"""The name a lower third shows, the same in the export, the app and the hand-off files (#6045)."""

from __future__ import annotations

import re

from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.video import Overlay

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def lower_third_name(project: EpisodeProject, overlay: Overlay) -> str:
    """The name a lower third shows: its own, else that of the track or speaker it points at."""
    names = [
        (trk, _CTRL_RE.sub("", trk.speaker or trk.label or "").strip())
        for trk in project.timeline.tracks
    ]
    return (
        overlay.name
        or next((name for trk, name in names if name and trk.id == overlay.ref), None)
        or next((name for trk, name in names if name and trk.speaker == overlay.ref), None)
        or overlay.ref
    )
