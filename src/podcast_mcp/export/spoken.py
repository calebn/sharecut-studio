"""What is heard in a part of the show, as text."""

from __future__ import annotations

from collections.abc import Callable

from podcast_mcp.engines.video_caption_text import spaced
from podcast_mcp.export.transcript import TimeWindow, timeline_word_runs, window_words
from podcast_mcp.models import EpisodeProject


def spoken_words(project: EpisodeProject) -> Callable[[str, TimeWindow], str]:
    """What a track is heard to say within a window of the show, as text."""
    runs = timeline_word_runs(project)

    def said(track_id: str, window: TimeWindow) -> str:
        heard = (window_words(words, window) for on, words in runs if on == track_id)
        return spaced([word.text for words in heard for word in words])

    return said
