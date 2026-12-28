"""The tags of an exported audio file, which players show for a file played on its own."""

from __future__ import annotations

import logging

from podcast_mcp.feed.model import ShowProfile, ShowSource
from podcast_mcp.feed.notes import clean_text
from podcast_mcp.feed.show_store import ShowStore, default_directory
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.feed import Pin

log = logging.getLogger(__name__)


def audio_tags(project: EpisodeProject, shows: ShowSource | None = None) -> dict[str, str]:
    """The episode's title and, as the album, its show, both as the listing has them.

    The name of the project stands in for either. An episode that has no show of its own yet names
    none, and a show that can't be read never fails an export.
    """
    show = _linked_show(project, shows or ShowStore(default_directory()))
    return {
        "title": _text(project.feed.pins.get("item.title")) or project.name,
        "album": _text(show.pins.get("channel.title") if show else None) or project.name,
    }


def _linked_show(project: EpisodeProject, shows: ShowSource) -> ShowProfile | None:
    try:
        return shows.profile(project.feed.show_id) if project.feed.show_id else None
    except Exception:
        log.warning("the show can't be read, so the file is tagged without it", exc_info=True)
        return None


def _text(pin: Pin | None) -> str:
    return (
        " ".join(clean_text(pin.value).split())
        if pin is not None and isinstance(pin.value, str)
        else ""
    )
