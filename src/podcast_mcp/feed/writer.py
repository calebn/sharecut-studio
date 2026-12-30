"""Write the feed file: the one place a listing leaves the project and lands in ``export/``.

``write_feed`` refuses while a blocker stands, gives the episode its guid and first export
time once, takes the episode's number from the show's ledger once, then publishes
``<stem>.feed.xml`` and a copy of the show's artwork file together. Writing again with
nothing changed touches no file.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from podcast_mcp.feed.field_resolvers import has_number
from podcast_mcp.feed.inputs import (
    art_copy,
    cover_copies,
    feed_path,
    gather_inputs,
    show_art_source,
)
from podcast_mcp.feed.model import EpisodeFacts, FeedInputs, FeedView, Pinned, ShowSource
from podcast_mcp.feed.render import render
from podcast_mcp.feed.resolve import resolve
from podcast_mcp.feed.show_store import ShowStore, default_directory
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.actor import must_ask
from podcast_mcp.models.irreversible import Effect
from podcast_mcp.util.atomic_json import copy_file_atomic, write_text_atomic
from podcast_mcp.util.atomic_render import render_atomic_all
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import render_lock

log = logging.getLogger(__name__)

FEED_NOT_WRITTEN = "Feed not written. Call feed_write."


@dataclass(frozen=True)
class FeedWrite:
    path: Path
    # The files published by this call; empty when the feed and artwork were already current.
    written: tuple[Path, ...]


def blockers(view: FeedView) -> list[str]:
    return [f.message for f in view.findings if f.severity == "blocker"]


def refuse_while_blocked(view: FeedView) -> None:
    if found := blockers(view):
        raise CodedValueError(
            "The feed cannot be written yet: " + " ".join(found), code="feed_blocked"
        )


@dataclass(frozen=True)
class _Publication:
    xml: str
    destination: Path
    art_from: Path | None
    art_to: Path | None
    current: bool


def _publication(project: EpisodeProject, inputs: FeedInputs, view: FeedView) -> _Publication:
    xml = render(view)
    destination = feed_path(project)
    art_from = show_art_source(inputs.show) if inputs.show_art is not None else None
    art_to = art_copy(project, art_from) if art_from is not None else None
    current = inputs.files.feed_xml == xml and (art_to is None or inputs.show_art_copied)
    return _Publication(xml, destination, art_from, art_to, current)


@dataclass(frozen=True)
class WritePlan:
    path: Path
    # None when ``write_feed`` would change neither a file nor the episode.
    request: dict[str, str] | None


def plan_write(project: EpisodeProject, shows: ShowSource) -> WritePlan:
    """Raises ``CodedValueError`` (``feed_blocked``) while a blocker stands."""
    inputs = gather_inputs(project, shows)
    view = resolve(inputs, project.feed.pins)
    refuse_while_blocked(view)
    assert inputs.show is not None, "a listing without a show is blocked"
    publication = _publication(project, inputs, view)
    feed = project.feed
    minted = None not in (feed.guid, feed.first_exported_at, feed.show_id)
    if minted and publication.current:
        return WritePlan(publication.destination, None)
    show_id = inputs.show.id
    return WritePlan(
        publication.destination,
        {
            "show_id": show_id,
            "show_title": next((s.title for s in inputs.shows if s.id == show_id), show_id),
        },
    )


def write_details(project: EpisodeProject) -> list[str]:
    """Worked out when the card is shown, so it names the file approval writes after a rename."""
    return [
        f"Writes {feed_path(project).name}, replacing the one there if there is one.",
        "Copies the show's artwork file beside it if the show has one, replacing the earlier copy.",
        "Gives the episode its permanent ID and number if it has none.",
        "Uploads nothing.",
    ]


def write_feed(
    project: EpisodeProject,
    shows: ShowSource,
    *,
    now: datetime | None = None,
    persist: Callable[[], object] | None = None,
) -> FeedWrite:
    """Write the episode's feed file, minting its identity and number first when they are new.

    Under the project's render lock: the identity and the show link are made, ``persist``
    saves the project, the number is taken from the show's ledger, then the view that is
    rendered is checked once more for blockers before the artwork and the feed file are
    published. Nothing is published unless the identity is durable. If ``persist`` raises,
    ``project.feed`` is put back as it was. Raises ``CodedValueError`` (``feed_blocked``)
    while a blocker stands.
    """
    with render_lock(project):
        return _write_locked(project, shows, now, persist)


def _facts(project: EpisodeProject, inputs: FeedInputs, view: FeedView) -> EpisodeFacts:
    pins, audio = project.feed.pins, inputs.files.audio
    number, kind = pins.get("item.episode"), pins.get("item.episodeType")
    # A row that isn't known, such as the season of a show without seasons, isn't in the view.
    season, made = view.item.get("item.season"), view.channel.get("channel.podcastGuid")
    # An address of its own can't be taken by another episode of the show, nor take one.
    shares = "item.enclosure.url" not in pins
    return EpisodeFacts(
        numbered=kind is None or has_number(kind.value),
        season=season.value if season and isinstance(season.value, int) else None,
        pinned=number.value if number is not None and isinstance(number.value, int) else None,
        audio=audio.name if shares and audio is not None else None,
        # The show keeps the one that was made for it, also under one that a person set.
        podcast_guid=str(made.value)
        if made and made.value and not isinstance(made.source, Pinned)
        else None,
    )


def _write_locked(
    project: EpisodeProject,
    shows: ShowSource,
    now: datetime | None,
    persist: Callable[[], object] | None,
) -> FeedWrite:
    first = gather_inputs(project, shows)
    view = resolve(first, project.feed.pins)
    refuse_while_blocked(view)
    before = project.feed.model_copy()
    project_changed = project.feed.mint_identity(now)
    if project.feed.show_id is None and first.show is not None:
        # The implicit single-show link would move if a second show were made.
        project.feed.show_id = first.show.id
        project_changed = True
    if project_changed and persist is not None:
        try:
            persist()
        except BaseException:
            project.feed.guid = before.guid
            project.feed.first_exported_at = before.first_exported_at
            project.feed.show_id = before.show_id
            raise
    if first.show is not None and project.feed.guid:
        shows.record_episode(first.show.id, project.feed.guid, _facts(project, first, view))
    inputs = gather_inputs(project, shows)
    view = resolve(inputs, project.feed.pins)
    refuse_while_blocked(view)
    publication = _publication(project, inputs, view)
    destination, art_from, art_to = (
        publication.destination,
        publication.art_from,
        publication.art_to,
    )
    if publication.current:
        return FeedWrite(destination, ())

    # Artwork first: a crash between the two never leaves a feed pointing at missing art.
    paths = ([art_to] if art_to is not None else []) + [destination]

    def render_all(temps: list[Path]) -> None:
        write_text_atomic(temps[-1], publication.xml)
        if art_from is not None:
            copy_file_atomic(art_from, temps[0])

    try:
        written = render_atomic_all(paths, render_all)
    except OSError as exc:
        raise CodedValueError(
            f"The feed file could not be written to {destination.parent}: {exc.strerror or exc}",
            code="feed_write_failed",
        ) from exc
    if art_to is not None:
        for old in cover_copies(project):
            # The picture before was of the other type, or the show's own picture is kept here.
            with contextlib.suppress(OSError):
                if old != art_to and not (art_from is not None and old.samefile(art_from)):
                    old.unlink()
    return FeedWrite(destination, tuple(written))


def write_after_export(
    project: EpisodeProject,
    shows: ShowSource | None = None,
    *,
    persist: Callable[[], object] | None = None,
) -> FeedWrite | None:
    """Refresh the feed file once the audio has published; never let it fail the export.

    An assistant writes no feed file and takes no episode number here: it
    asks with ``feed_write``, which waits for the host.

    A blocker (no show yet, no hosting address) is the usual reason nothing is written. A
    file another program holds open, an unreadable show file or any other failure is logged
    and leaves the previous feed file, which then reads as stale until the next write.
    ``persist`` saves the project's new identity before the feed file is published.
    """
    if must_ask(Effect.FEED):
        log.warning(FEED_NOT_WRITTEN)
        return None
    try:
        return write_feed(project, shows or ShowStore(default_directory()), persist=persist)
    except CodedValueError as exc:
        log.info("feed file not written after export: %s", exc)
    except Exception:
        log.warning("feed file not written after export", exc_info=True)
    return None
