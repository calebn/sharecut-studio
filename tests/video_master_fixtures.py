"""Video tests that write their own ``mastered.wav`` instead of mixing the episode."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from podcast_mcp.engines.play_audit import mastered_path
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import _video_master, video_export
from podcast_mcp.services.pipeline import NoAudibleTrackError


def trust_planted_master(monkeypatch: pytest.MonkeyPatch) -> None:
    """Take the ``mastered.wav`` on disk as the current mix; without one, there is no audio."""

    def audible(ws: ProjectWorkspace) -> bool:
        return mastered_path(ws.project).is_file()

    def refresh(
        ws: ProjectWorkspace,
        take: Callable[[Path], Path],
        *,
        required: bool,
        cancel_check: object = None,
    ) -> Path | None:
        if audible(ws):
            return take(mastered_path(ws.project))
        if required:
            raise NoAudibleTrackError("The episode has no audible track to mix.")
        return None

    monkeypatch.setattr(_video_master, "has_audible_track", audible)
    monkeypatch.setattr(video_export, "has_audible_track", audible)
    monkeypatch.setattr(_video_master, "_refreshed", refresh)
