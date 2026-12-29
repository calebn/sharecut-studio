"""Gather what a listing is resolved from: the project, its show and the files on disk."""

from __future__ import annotations

import wave
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import quote

from podcast_mcp.engines.timeline_render import heard_duration_sec
from podcast_mcp.export.chapters import chapters_in_show, render_chapters_json
from podcast_mcp.export.names import name_key, sanitize_export_stem
from podcast_mcp.export.render_record import edit_head_matches_record, read_export_render
from podcast_mcp.feed.artwork import artwork_problem, cover_file_name, is_copied
from podcast_mcp.feed.grounded_copy_store import read_accepted_show_note_entries
from podcast_mcp.feed.model import (
    TRANSCRIPT_FORMAT_BY_EXTENSION,
    ExportFile,
    ExportFiles,
    FeedInputs,
    ShowId,
    ShowProfile,
    ShowSource,
    ShowSummary,
)
from podcast_mcp.feed.urls import is_local_art
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.wav import open_wav

FEED_AUDIO_EXTENSIONS = ("mp3", "m4a")
ART_KEY = "channel.image"


def _file(path: Path) -> ExportFile | None:
    try:
        return ExportFile(name=path.name, bytes=path.stat().st_size) if path.is_file() else None
    except OSError:
        return None


def _wav_seconds(path: Path) -> float | None:
    try:
        with open_wav(path) as reader:
            return reader.getnframes() / reader.getframerate()
    except (wave.Error, EOFError, OSError, ZeroDivisionError):
        return None


def feed_path(project: EpisodeProject) -> Path:
    """Where this episode's feed file lives: ``<export>/<stem>.feed.xml``."""
    return project.export_dir() / f"{sanitize_export_stem(project.name)}.feed.xml"


def cover_copies(project: EpisodeProject) -> tuple[Path, ...]:
    """The names a cover picture can have beside the feed file."""
    stem = sanitize_export_stem(project.name)
    return tuple(project.export_dir() / f"{stem}.cover{ending}" for ending in (".jpg", ".png"))


def feed_cover(project: EpisodeProject) -> Path | None:
    """The cover picture beside the feed file that the feed names, so both are uploaded."""
    found = [path for path in cover_copies(project) if path.is_file()]
    if not found:
        return None
    try:
        feed = feed_path(project).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return next((path for path in found if quote(path.name, safe="._-") in feed), None)


def export_files(project: EpisodeProject) -> ExportFiles:
    """What the export directory holds for this episode, found by the export's own file names.

    The audio is what the last export wrote, before a file that an earlier one left. A WAV that
    export didn't write says nothing about how long the audio is.
    """
    directory = project.export_dir()
    stem = sanitize_export_stem(project.name)

    def named(extension: str) -> ExportFile | None:
        return _file(directory / f"{stem}.{extension}")

    record = read_export_render(project)
    written = {name_key(name) for name in record["files"]} if record else set()
    found = [f for ext in FEED_AUDIO_EXTENSIONS if (f := named(ext))]
    audio = next((f for f in found if name_key(f.name) in written), found[0] if found else None)
    wav = named("wav")
    if wav is not None:
        older = audio and name_key(audio.name) in written and name_key(wav.name) not in written
        seconds = None if older else _wav_seconds(directory / wav.name)
        wav = ExportFile(name=wav.name, bytes=wav.bytes, seconds=seconds)
    feed = feed_path(project)
    try:
        feed_xml = feed.read_text(encoding="utf-8", errors="replace") if feed.is_file() else None
    except OSError:
        feed_xml = ""
    return ExportFiles(
        audio=audio,
        wav=wav,
        transcripts=tuple(
            file
            for extension in TRANSCRIPT_FORMAT_BY_EXTENSION
            if (file := named(extension)) is not None and file.bytes > 0
        ),
        feed_xml=feed_xml,
        chapters_current=not (chapters := chapters_in_show(project))
        or _holds(directory / f"{stem}.chapters.json", render_chapters_json(chapters)),
    )


def _holds(path: Path, text: str) -> bool:
    try:
        return path.read_text(encoding="utf-8") == text
    except (OSError, ValueError):
        return False


def edited_seconds(project: EpisodeProject) -> float | None:
    """How long the show is now, None unless it was edited since the audio was exported."""
    record = read_export_render(project)
    if record is None or edit_head_matches_record(project, record["edit_head_id"]):
        return None
    return heard_duration_sec(project)


def show_art_source(show: ShowProfile | None) -> Path | None:
    """The artwork file on this machine that the show names, or None for an address or no art."""
    pin = show.pins.get(ART_KEY) if show else None
    if pin is None or not isinstance(pin.value, str) or not is_local_art(pin.value):
        return None
    return Path(pin.value)


def art_copy(project: EpisodeProject, source: Path) -> Path:
    """Where the export set holds its copy of the show's artwork file."""
    return project.export_dir() / cover_file_name(project.name, str(source))


def linked_show_id(project: EpisodeProject, summaries: Sequence[ShowSummary]) -> ShowId | None:
    """The episode's show: the one it is linked to, else the only show on the machine."""
    return project.feed.show_id or (summaries[0].id if len(summaries) == 1 else None)


def gather_inputs(
    project: EpisodeProject,
    shows: ShowSource,
    *,
    include_grounded_notes: bool = True,
) -> FeedInputs:
    summaries = tuple(shows.shows())
    problems = list(shows.problems())
    show_id = linked_show_id(project, summaries)
    profile = None
    unreadable = None
    if show_id:
        try:
            profile = shows.profile(show_id)
        except CodedValueError as exc:
            if exc.code != "feed_show_unreadable":
                raise
            unreadable = str(exc)
            problems.append(unreadable)
    art = show_art_source(profile)
    art_file = _file(art) if art else None
    return FeedInputs(
        project=project,
        show=profile,
        shows=summaries,
        files=export_files(project),
        show_art=art_file,
        show_art_problem=artwork_problem(art) if art and art_file else None,
        show_art_copied=art is None or is_copied(art, art_copy(project, art)),
        show_problems=tuple(dict.fromkeys(problems)),
        show_unreadable=unreadable,
        show_note_bullets=(
            read_accepted_show_note_entries(project) if include_grounded_notes else ()
        ),
        edited_seconds=edited_seconds(project),
    )
