from __future__ import annotations

from podcast_mcp import settings


def video_enabled() -> bool:
    return settings.flag("PODCAST_VIDEO")
